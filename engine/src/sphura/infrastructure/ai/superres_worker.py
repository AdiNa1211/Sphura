"""AI super-resolution worker, run with a Python that has torch (SPHURA's own doesn't).

One job per process, so all GPU memory is free again when it ends. Reads a JSON job file:
  {ffmpeg, weights: [general, wdn], denoise, strength, reduce, src, fps, width, height, out_w,
   out_h, box: [x, y, w, h] (pixels the Short shows), encoder: [...],
   parts: [{start_s, dur_s, out, before?}]}
Prints one JSON object per line: {"info"}, {"done", "total"}, {"part"} when a file is finished,
then {"ok"} or {"error"}.

Frame by frame: Real-ESRGAN's compact general model (BSD-3) rebuilds the picture, then what it
added is steadied along the motion, so details don't shimmer from one frame to the next.
"""

from __future__ import annotations

import contextlib
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F
from torch import Tensor, nn

PAD = 40  # tiles overlap by more than the model can see, so their joins don't show
STEADY = 0.6  # how much of the added detail carries over from the previous frame
SAME = 0.035  # colour difference at which a pixel counts as "not the same thing any more"
SMOOTH = 8  # px around a flat spot whose motion it takes over
CUT = 0.12  # mean difference after following the motion: a new scene


def say(**kw: Any) -> None:
    print(json.dumps(kw), flush=True)


class Compact(nn.Module):
    """SRVGGNetCompact, built from the weights' own shapes."""

    def __init__(self, sd: dict[str, Tensor]) -> None:
        super().__init__()
        last = max(int(k.split(".")[1]) for k in sd)
        self.scale = round((sd[f"body.{last}.weight"].shape[0] / 3) ** 0.5)
        layers: list[nn.Module] = []
        for i in range(last + 1):
            w = sd[f"body.{i}.weight"]
            if w.dim() == 4:
                layers.append(nn.Conv2d(w.shape[1], w.shape[0], 3, 1, 1))
            else:
                layers.append(nn.PReLU(w.shape[0]))
        self.body = nn.Sequential(*layers)
        self.load_state_dict(sd)

    def forward(self, x: Tensor) -> Tensor:
        base = F.interpolate(x, scale_factor=self.scale, mode="nearest")
        return F.pixel_shuffle(self.body(x), self.scale) + base


def load(paths: list[str], denoise: float) -> Compact:
    """The two official weights mixed: 1.0 cleans up most, 0.0 keeps the source's grain."""

    def read(p: str) -> dict[str, Tensor]:
        d = torch.load(p, map_location="cpu", weights_only=True)
        return {k: v.float() for k, v in d.get("params_ema", d.get("params", d)).items()}

    a, b = read(paths[0]), read(paths[1])
    return Compact({k: a[k] * denoise + b[k] * (1 - denoise) for k in a}).eval()


class Upscaler:
    def __init__(self, model: Compact, device: torch.device) -> None:
        self.half = device.type == "cuda"
        self.device = device
        self.model = model.to(device, torch.float16 if self.half else torch.float32)
        if self.half:
            self.model = self.model.to(memory_format=torch.channels_last)
        self.tile = self._first_tile()

    def _first_tile(self) -> int:
        if self.device.type != "cuda":
            return 512
        free = torch.cuda.mem_get_info()[0] / 2**30
        return 4096 if free > 7 else 1024 if free > 4 else 640 if free > 2.5 else 384

    def __call__(self, x: Tensor, w: int, h: int) -> Tensor:
        """x (1,3,H,W) in 0..1 -> (1,3,h,w), in tiles that fit the free GPU memory."""
        while True:
            try:
                return self._run(x, w, h)
            except torch.OutOfMemoryError:
                if self.tile <= 192:
                    raise
                # Another program took memory: smaller tiles, same picture
                self.tile = max(192, min(self.tile, max(x.shape[-2:])) // 2)
                torch.cuda.empty_cache()
                say(info=f"low GPU memory: working in {self.tile} px tiles")

    def _run(self, x: Tensor, w: int, h: int) -> Tensor:
        _, _, ih, iw = x.shape
        s = self.model.scale
        if max(ih, iw) <= self.tile:
            return self._fit(self._net(x), w, h)
        out = torch.empty((1, 3, ih * s, iw * s), device=self.device, dtype=x.dtype)
        for y in range(0, ih, self.tile):
            for c in range(0, iw, self.tile):
                y0, x0 = max(0, y - PAD), max(0, c - PAD)
                y1, x1 = min(ih, y + self.tile), min(iw, c + self.tile)
                got = self._net(x[:, :, y0 : min(ih, y1 + PAD), x0 : min(iw, x1 + PAD)])
                out[:, :, y * s : y1 * s, c * s : x1 * s] = got[
                    :, :, (y - y0) * s : (y1 - y0) * s, (c - x0) * s : (x1 - x0) * s
                ]
        return self._fit(out, w, h)

    def _net(self, x: Tensor) -> Tensor:
        if self.half:
            x = x.half().contiguous(memory_format=torch.channels_last)
        return self.model(x).float()  # type: ignore[no-any-return]

    @staticmethod
    def _fit(x: Tensor, w: int, h: int) -> Tensor:
        if x.shape[-2:] == (h, w):
            return x
        return F.interpolate(x, (h, w), mode="bicubic", antialias=True, align_corners=False)


def _box(x: Tensor, r: int) -> Tensor:
    return F.avg_pool2d(x, 2 * r + 1, 1, r, count_include_pad=False)


def _warp(x: Tensor, flow: Tensor, mode: str = "bilinear") -> Tensor:
    """x moved along flow (pixels of x), sampled at its new place."""
    _, _, h, w = x.shape
    ys = torch.arange(h, device=x.device, dtype=x.dtype).view(1, h, 1)
    xs = torch.arange(w, device=x.device, dtype=x.dtype).view(1, 1, w)
    gx = (xs + flow[:, 0]) * 2 / max(w - 1, 1) - 1
    gy = (ys + flow[:, 1]) * 2 / max(h - 1, 1) - 1
    grid = torch.stack((gx, gy), -1)
    return F.grid_sample(x, grid, mode=mode, padding_mode="border", align_corners=True)


def motion(cur: Tensor, prev: Tensor, levels: int = 6, steps: int = 4) -> Tensor:
    """Where each pixel of `cur` was in `prev` (dense Lucas-Kanade, coarse to fine)."""
    pyr = [(cur, prev)]
    while len(pyr) < levels and min(pyr[-1][0].shape[-2:]) >= 32:
        pyr.append((F.avg_pool2d(pyr[-1][0], 2), F.avg_pool2d(pyr[-1][1], 2)))
    flow = torch.zeros_like(pyr[-1][0]).repeat(1, 2, 1, 1)
    for a, b in reversed(pyr):
        if flow.shape[-2:] != a.shape[-2:]:
            up = F.interpolate(flow, a.shape[-2:], mode="bilinear", align_corners=False)
            flow = up * 2
        gx = (F.pad(a, (1, 1, 0, 0), "replicate")[..., 2:]
              - F.pad(a, (1, 1, 0, 0), "replicate")[..., :-2]) / 2  # fmt: skip
        gy = (F.pad(a, (0, 0, 1, 1), "replicate")[..., 2:, :]
              - F.pad(a, (0, 0, 1, 1), "replicate")[..., :-2, :]) / 2  # fmt: skip
        xx, yy, xy = _box(gx * gx, 4) + 2e-5, _box(gy * gy, 4) + 2e-5, _box(gx * gy, 4)
        det = xx * yy - xy * xy
        for _ in range(steps):
            d = _warp(b, flow) - a
            tx, ty = _box(gx * d, 4), _box(gy * d, 4)
            step = torch.cat((-(yy * tx - xy * ty) / det, -(xx * ty - xy * tx) / det), 1)
            flow = flow + step.clamp(-2, 2)
        # Flat areas can't tell where they went: they take the motion of the detail around them
        sure = det / (xx + yy)
        flow = _box(flow * sure, SMOOTH) / _box(sure, SMOOTH)
    return flow


class Steady:
    """Keeps what the model added stable over time. Only the added detail is smoothed, along
    the motion and only where the source itself shows the same thing, so nothing smears."""

    def __init__(self, strength: float) -> None:
        self.strength = strength
        self.lr: Tensor | None = None
        self.added: Tensor | None = None

    def __call__(self, lr: Tensor, base: Tensor, out: Tensor) -> Tensor:
        added = out - base
        if self.lr is not None and self.added is not None:
            flow = motion(lr.mean(1, keepdim=True), self.lr.mean(1, keepdim=True))
            diff = _box((_warp(self.lr, flow) - lr).abs().amax(1, keepdim=True), 1)
            if float(diff.mean()) < CUT:
                h, w = out.shape[-2:]
                keep = STEADY * torch.exp(-((diff / SAME) ** 2))
                keep = F.interpolate(keep, (h, w), mode="bilinear", align_corners=False)
                big = F.interpolate(flow, (h, w), mode="bilinear", align_corners=False)
                big = big * (w / lr.shape[-1])
                added = torch.lerp(added, _warp(self.added, big, "bicubic"), keep)
        self.lr, self.added = lr, added
        return base + added * self.strength


def _pipe_reader(p: subprocess.Popen[bytes], size: int, q: queue.Queue[bytes | None]) -> None:
    assert p.stdout is not None
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            q.put(None)
            return
        q.put(buf)


def run(job: dict[str, Any]) -> None:
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if dev.type == "cpu" and not job.get("allow_cpu"):
        raise RuntimeError("no NVIDIA GPU that PyTorch can use was found")
    torch.backends.cudnn.benchmark = True
    up = Upscaler(load(job["weights"], float(job["denoise"])), dev)
    name = torch.cuda.get_device_name(0) if dev.type == "cuda" else "CPU"
    say(info=f"{name}, tiles {up.tile}")
    counts = [max(1, round(p["dur_s"] * job["fps_f"])) for p in job["parts"]]
    clock = Clock(sum(counts))
    with open(job["log"], "ab") as errs, torch.inference_mode():
        for i, p in enumerate(job["parts"]):
            one_part(job, p, counts[i], up, clock, errs)
            say(part=i)
            clock.base = sum(counts[: i + 1])
    say(ok=True, frames=clock.timed, seconds=round(clock.seconds, 1), tile=up.tile)


class Clock:
    """Progress over all parts, and the pace without start-up time."""

    def __init__(self, total: int) -> None:
        self.total, self.base, self.timed, self.seconds, self.last = total, 0, 0, 0.0, 0.0
        self.at: float | None = None

    def tick(self, done: int) -> None:
        now = time.monotonic()
        if self.at is not None and done > 1:
            self.timed += 1
            self.seconds += now - self.at
        self.at = now
        if now - self.last >= 0.5:
            self.last = now
            say(done=min(self.base + done, self.total), total=self.total)


def one_part(job: dict[str, Any], part: dict[str, Any], total: int, up: Upscaler,
             clock: Clock, errs: Any) -> None:  # fmt: skip
    dev = up.device
    w, h, ow, oh, fps = job["width"], job["height"], job["out_w"], job["out_h"], job["fps"]
    bx, by, bw, bh = job["box"]
    k, less = ow / w, float(job.get("reduce", 1.0))
    iw, ih = (max(16, round(n * less / 2) * 2) for n in (bw, bh))
    ox, oy = round(bx * k), round(by * k)
    obw, obh = min(round(bw * k), ow - ox), min(round(bh * k), oh - oy)
    dec = [job["ffmpeg"], "-hide_banner", "-v", "error", "-nostdin", *job.get("hwaccel", []),
           "-ss", f"{part['start_s']:.3f}", "-t", f"{part['dur_s']:.3f}", "-i", job["src"],
           "-map", "0:v:0", "-an", "-sn", "-dn", "-fps_mode", "cfr", "-r", fps,
           "-vf", f"scale={w}:{h}:flags=accurate_rnd+full_chroma_int:in_color_matrix=bt709",
           "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]  # fmt: skip

    def writer(path: str, cw: int, ch: int) -> subprocess.Popen[bytes]:
        cmd = [job["ffmpeg"], "-hide_banner", "-v", "error", "-y", "-f", "rawvideo",
               "-pix_fmt", "rgb24", "-s", f"{cw}x{ch}", "-r", fps, "-i", "pipe:0", "-vf",
               "scale=flags=accurate_rnd+full_chroma_int:out_color_matrix=bt709:out_range=tv,"
               "format=yuv420p", *job["encoder"], "-colorspace", "bt709", "-color_primaries",
               "bt709", "-color_trc", "bt709", "-color_range", "tv", path]  # fmt: skip
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errs)

    src = subprocess.Popen(dec, stdout=subprocess.PIPE, stderr=errs)
    only_box = bool(part.get("before"))  # a comparison shows just the area that is upscaled
    vw, vh = (obw // 2 * 2, obh // 2 * 2) if only_box else (ow, oh)
    dst = writer(part["out"], vw, vh)
    ref = writer(part["before"], vw, vh) if only_box else None
    frames: queue.Queue[bytes | None] = queue.Queue(maxsize=4)
    threading.Thread(target=_pipe_reader, args=(src, w * h * 3, frames), daemon=True).start()
    outq: queue.Queue[Any] = queue.Queue(maxsize=4)
    broken: list[BaseException] = []

    def write() -> None:
        while (item := outq.get()) is not None:
            if broken:
                continue
            try:
                for p, a in item:
                    assert p.stdin is not None
                    p.stdin.write(a)
            except OSError as e:
                broken.append(e)

    wt = threading.Thread(target=write, daemon=True)
    wt.start()

    def to_bytes(x: Tensor) -> Any:
        img = (x[0].clamp(0, 1) * 255).round().to(torch.uint8).permute(1, 2, 0)
        return img.contiguous().cpu().numpy().data

    def big(x: Tensor, cw: int, ch: int) -> Tensor:
        return F.interpolate(x, (ch, cw), mode="bicubic", align_corners=False)

    steady, done, prev, sent = Steady(float(job["strength"])), 0, None, None
    while (buf := frames.get()) is not None:
        if broken:
            src.kill()
            break
        if buf != prev:  # a stream often repeats frames: those cost nothing
            a = torch.from_numpy(np.frombuffer(buf, np.uint8).copy()).to(dev)
            full = a.view(1, h, w, 3).permute(0, 3, 1, 2).float() / 255
            seen = full[:, :, by : by + bh, bx : bx + bw]
            base = big(seen, obw, obh)
            # A starved stream holds less detail than its size: shown to the model at its
            # true size, blocks and jagged edges are gone before anything is rebuilt
            look = seen if less == 1 else Upscaler._fit(seen, iw, ih)
            pic = steady(seen, base, up(look, obw, obh)).clamp(0, 1)
            if ref is not None:
                pair = (pic[..., :vh, :vw], base[..., :vh, :vw])
                sent = [(dst, to_bytes(pair[0])), (ref, to_bytes(pair[1]))]
            else:
                if (bw, bh) != (w, h):  # the rest is never seen: plain scaling is enough
                    whole = big(full, ow, oh)
                    whole[:, :, oy : oy + obh, ox : ox + obw] = pic
                    pic = whole
                sent = [(dst, to_bytes(pic))]
            prev = buf
        outq.put(sent)
        done += 1
        clock.tick(done)
    outq.put(None)
    wt.join()
    for p in (dst, ref):
        if p is not None and p.stdin is not None:
            with contextlib.suppress(OSError):
                p.stdin.close()
            if p.wait() != 0:
                raise RuntimeError("the video encoder stopped (disk full or unsupported size?)")
    if done == 0 or (src.wait() != 0 and done < total * 0.9):
        raise RuntimeError("the recording couldn't be read for this part")


if __name__ == "__main__":
    try:
        run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except torch.OutOfMemoryError:
        say(error="the GPU ran out of memory: close games or other AI tools and try again")
        sys.exit(2)
    except Exception as e:
        say(error=str(e) or type(e).__name__)
        sys.exit(1)
