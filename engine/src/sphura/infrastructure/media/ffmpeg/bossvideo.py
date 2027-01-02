"""Pictures and files for a boss ranking video: reading key frames with their real times, cutting
every shot on its own (a changed shot is the only one made again) and joining them."""

from __future__ import annotations

import collections
import hashlib
import json
import re
import subprocess
import threading
import wave
import zlib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from struct import pack
from typing import Any

import numpy as np
import numpy.typing as npt

from sphura.domain.errors import ToolchainError
from sphura.infrastructure.media.ffmpeg.process import POPEN_FLAGS, run, run_bytes
from sphura.infrastructure.media.ffmpeg.render import _BT709, _copy_fonts, _encoder_args
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain
from sphura.pipeline import bosslook
from sphura.pipeline.bosssound import RATE
from sphura.pipeline.stage_layout import Rect

W, H, FPS = bosslook.W, bosslook.H, 60
CAM, GAME_W = bosslook.CAM, bosslook.GAME_W
VERSION = 1  # bump when shots look different, so kept ones are made again
WORKERS = 3
SPARSE_S = 7.0  # key frames further apart than this can't show a fight
Gray = npt.NDArray[np.uint8]


class BossVideoFiles:
    def __init__(self, toolchain: FFmpegToolchain) -> None:
        self._tc = toolchain

    # ---- reading

    def key_frames(
        self, uri: str, area: Rect, width: int, height: int, batch: int = 64
    ) -> Iterator[tuple[list[float], Gray]]:
        """Every key frame of an area, brightest channel, with its real time."""
        x, y, w, h = area
        vf = (f"crop=iw*{w:.5f}:ih*{h:.5f}:iw*{x:.5f}:ih*{y:.5f},"
              f"scale={width}:{height}:flags=area,format=rgb24,showinfo")  # fmt: skip
        cmd = [self._tc.ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-discard", "nokey",
               "-i", uri, "-map", "0:v:0", "-an", "-sn", "-vf", vf, "-fps_mode", "passthrough",
               "-f", "rawvideo", "pipe:1"]  # fmt: skip
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             stdin=subprocess.DEVNULL, **POPEN_FLAGS)  # fmt: skip
        times: list[float] = []
        tail: collections.deque[bytes] = collections.deque(maxlen=8)

        def listen() -> None:
            for line in p.stderr or ():
                m = re.search(rb"pts_time:\s*([\d.]+)", line)
                if m:
                    times.append(float(m[1]))
                else:
                    tail.append(line)

        ear = threading.Thread(target=listen, daemon=True)
        ear.start()
        size, done, held = width * height * 3, 0, b""
        assert p.stdout is not None
        try:
            while True:
                buf = p.stdout.read(size * batch)
                buf = held + buf
                n = len(buf) // size
                last = len(buf) < size * batch
                if last:
                    p.wait()
                    ear.join(timeout=10)
                n = min(n, len(times) - done)  # its time is told just before the picture comes
                if n > 0:
                    rgb = np.frombuffer(buf[: n * size], np.uint8).reshape(n, height, width, 3)
                    yield times[done : done + n], rgb.max(axis=3)
                    done += n
                held = buf[n * size :]
                if last:
                    break
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        if not done:
            raise ToolchainError("the recording couldn't be read: "
                                 + b" ".join(tail).decode("utf-8", "replace")[-300:])  # fmt: skip

    def spacing(self, uri: str) -> float:
        """Seconds between key frames, from the first ten minutes."""
        probe = run([self._tc.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                     "packet=pts_time,flags", "-read_intervals", "%+600", "-of", "csv=p=0", uri],
                    timeout_s=300)  # fmt: skip
        at = [float(x.split(",")[0]) for x in probe.stdout.splitlines()
              if ",K" in x and x.split(",")[0] not in ("", "N/A")]  # fmt: skip
        return float(np.median(np.diff(at))) if len(at) > 2 else 1e9

    def frames(
        self, uri: str, a: float, d: float, fps: float, area: Rect, width: int, height: int
    ) -> tuple[list[float], Gray]:
        """Every frame of a stretch at `fps`, brightest channel."""
        x, y, w, h = area
        a = max(a, 0.0)
        vf = (f"fps={fps},crop=iw*{w:.5f}:ih*{h:.5f}:iw*{x:.5f}:ih*{y:.5f},"
              f"scale={width}:{height}:flags=area,format=rgb24")  # fmt: skip
        raw = run_bytes([self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin",
                         "-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", uri, "-map", "0:v:0", "-an",
                         "-sn", "-vf", vf, "-f", "rawvideo", "pipe:1"], timeout_s=300)  # fmt: skip
        n = len(raw) // (width * height * 3)
        rgb = np.frombuffer(raw[: n * width * height * 3], np.uint8)
        return [a + i / fps for i in range(n)], rgb.reshape(n, height, width, 3).max(axis=3)

    def sound(self, uri: str, a: float, d: float, rate: int = RATE,
              channels: int = 2) -> npt.NDArray[np.float32]:  # fmt: skip
        raw = run_bytes([self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin",
                         "-ss", f"{max(a, 0):.3f}", "-t", f"{d:.3f}", "-i", uri, "-map", "0:a:0?",
                         "-vn", "-ac", str(channels), "-ar", str(rate), "-f", "s16le", "pipe:1"],
                        timeout_s=120)  # fmt: skip
        x = np.frombuffer(raw[: len(raw) // (2 * channels) * 2 * channels], np.int16)
        return np.asarray(x.reshape(-1, channels) / 32768, np.float32)

    def still(self, uri: str, t: float, area: Rect, size: tuple[int, int], out: Path) -> None:
        """One frame as a PNG, cut to fill `size`."""
        x, y, w, h = area
        a, b = size
        run([self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin", "-ss",
             f"{max(t, 0):.3f}", "-i", uri, "-map", "0:v:0", "-frames:v", "1", "-vf",
             f"crop=iw*{w:.5f}:ih*{h:.5f}:iw*{x:.5f}:ih*{y:.5f},"
             f"scale={a}:{b}:force_original_aspect_ratio=increase,crop={a}:{b}:(iw-{a})/2:"
             f"(ih-{b})*0.3,eq=brightness=0.04:contrast=1.08:saturation=1.15", str(out)])

    def picture(self, g: Gray, out: Path) -> bytes:
        """A gray picture as a JPEG twice its size, to be read by the AI."""
        body = b"".join(b"\0" + row.tobytes() for row in g)

        def part(kind: bytes, data: bytes) -> bytes:
            return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data))

        png = (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", pack(">IIBBBBB", g.shape[1], g.shape[0], 8, 0,
               0, 0, 0)) + part(b"IDAT", zlib.compress(body)) + part(b"IEND", b""))  # fmt: skip
        out.write_bytes(png)
        return run_bytes([self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-i",
                          str(out), "-vf", "scale=iw*2:ih*2:flags=lanczos", "-f", "image2pipe",
                          "-c:v", "mjpeg", "-q:v", "2", "pipe:1"])  # fmt: skip

    # ---- making

    def render(
        self,
        edit: dict[str, Any],
        bosses: list[dict[str, Any]],
        streams: dict[str, dict[str, Any]],
        pictures: dict[int, Path],
        folder: Path,
        step: Callable[[float], None],
    ) -> list[Path]:
        """Every shot as its own piece. streams: id -> uri, game, cam, aspect (width / height)."""
        folder.mkdir(parents=True, exist_ok=True)
        _copy_fonts(folder)
        encoders = list(self._tc.profile().h264_encoders) or ["libx264"]
        done = 0
        lock = threading.Lock()

        def one(i: int) -> Path:
            nonlocal done
            out = self._shot(i, edit, bosses, streams, pictures, folder, encoders)
            with lock:
                done += 1
                step(done / len(edit["shots"]))
            return out

        with ThreadPoolExecutor(WORKERS) as pool:
            return list(pool.map(one, range(len(edit["shots"]))))

    def _shot(self, i: int, edit: dict[str, Any], bosses: list[dict[str, Any]],
              streams: dict[str, dict[str, Any]], pictures: dict[int, Path], folder: Path,
              encoders: list[str]) -> Path:  # fmt: skip
        s = edit["shots"][i]
        end = s["at"] + s["d"]
        texts = [t for t in edit["texts"] if t["a"] < end and t["b"] > s["at"]]
        ass = bosslook.shot(s, texts, bosses).file()
        src = streams[s["src"]]
        key = hashlib.sha1(json.dumps([VERSION, {**s, "at": 0}, ass, src,
                                       [str(p) for p in pictures.values()] if s["mode"] == "list"
                                       else 0], sort_keys=True).encode()).hexdigest()  # fmt: skip
        out = folder / f"{key[:20]}.ts"
        if out.is_file() and out.stat().st_size > 1000:
            return out
        name = f"{key[:20]}.ass"
        (folder / name).write_text(ass, encoding="utf-8")
        frames = round(s["d"] * FPS)
        inputs, graph = self._graph(s, src, pictures, bosses, edit, name)
        last: ToolchainError | None = None
        for enc in encoders:
            part = folder / f"{key[:20]}.part.ts"
            cmd = [self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin", *inputs,
                   "-filter_complex", graph, "-map", "[v]", "-an", "-frames:v", str(frames),
                   "-r", str(FPS), "-c:v", enc, *_encoder_args(enc, False, 1.0), "-g", str(FPS),
                   *_BT709, "-f", "mpegts", part.name]  # fmt: skip
            try:
                _run_in(cmd, folder)
                part.replace(out)
                return out
            except ToolchainError as e:
                last = e
        raise last or ToolchainError("no working H.264 encoder")

    def _graph(self, s: dict[str, Any], src: dict[str, Any], pictures: dict[int, Path],
               bosses: list[dict[str, Any]], edit: dict[str, Any],
               ass: str) -> tuple[list[str], str]:  # fmt: skip
        d, hold = s["d"], s.get("freeze") or 0.0
        live, punch, mode = d - hold, s.get("punch"), s["mode"]
        inputs = ["-ss", f"{s['t']:.3f}", "-t", f"{live + 0.3:.3f}", "-i", src["uri"]]
        base = f"fps={FPS},trim=duration={live:.4f},setpts=PTS-STARTPTS"
        if hold:  # the last moment stands still and loses its colour
            base += (f",tpad=stop_mode=clone:stop_duration={hold + 0.2:.3f},"
                     f"hue=s=0.12:enable='gte(t,{live:.3f})'")  # fmt: skip
        else:
            base += ",tpad=stop_mode=clone:stop_duration=0.5"
        words = f"ass={ass}:fontsdir=fonts"

        def zoom(a: int, b: int) -> str:
            if punch is None:
                return f"scale={a}:{b}"
            k = f"(1+0.1*exp(-6*max(t-{punch:.3f},0))*gte(t,{punch:.3f}))"
            return (f"scale=w='2*trunc({a}*{k}/2)':h='2*trunc({b}*{k}/2)':eval=frame,"
                    f"crop={a}:{b}")  # fmt: skip

        if mode == "list":
            return self._list(s, pictures, bosses, edit, words)
        if mode == "split":
            g = _cover(src["game"], src["aspect"], GAME_W / H, 0.75)
            c = _cover(src["cam"], src["aspect"], CAM[2] / CAM[3], 0.5, src.get("who", 0.5))
            graph = (
                f"color=0x15131A:s={W}x{H}:r={FPS}:d={d:.4f}[bg];[0:v]{base},split[a][b];"
                f"[a]{g},{zoom(GAME_W, H)}[g];[b]{c},scale={CAM[2]}:{CAM[3]}[c];"
                f"[bg][g]overlay=0:0[x];[x][c]overlay={CAM[0]}:{CAM[1]},{words}"
            )
        elif mode == "face":
            c = _cover(src["cam"], src["aspect"], W / H, 0.3, s.get("x", 0.5))
            graph = (f"[0:v]{base},{c},scale=w='2*trunc({W}*(1+0.035*t)/2)':"
                     f"h='2*trunc({H}*(1+0.035*t)/2)':eval=frame,crop={W}:{H},"
                     f"unsharp=5:5:0.5,{words}")  # fmt: skip
        else:
            g = _cover(src["game"], src["aspect"], W / H, 0.62)
            look = {"hide": "boxblur=26:2,eq=brightness=-0.16:contrast=1.1",
                    "blur": "boxblur=22:2,eq=brightness=-0.22",
                    "black": "eq=brightness=-1"}.get(mode, "unsharp=5:5:0.6")  # fmt: skip
            if s.get("bright"):
                look += ",eq=contrast=1.05:saturation=1.12:brightness=0.02"
            if s.get("dark"):
                look += f",eq=brightness=-{s['dark'] * 0.35:.2f}"
            graph = f"[0:v]{base},{g},{zoom(W, H)},{look},{words}"
        return inputs, f"{graph},trim=duration={d:.4f},format=yuv420p,setsar=1[v]"

    def _list(self, s: dict[str, Any], pictures: dict[int, Path], bosses: list[dict[str, Any]],
              edit: dict[str, Any], words: str) -> tuple[list[str], str]:  # fmt: skip
        """The tier list: rows, then the pictures, each from the moment its row is stamped."""
        t = next(x for x in edit["texts"] if x["kind"] == "list" and x["a"] >= s["at"] - 0.01)
        d, when, first = s["d"], dict(t["rows"]), float(t["first"])
        rows = bosslook.rows_of([b["tier"] for b in bosses])
        f = [f"color=0x0A0A0D:s={W}x{H}:r={FPS}:d={d:.4f}"]
        for k, (y, h) in rows.items():
            on = f"enable='gte(t,{when.get(k, 0):.3f})'"
            f.append(f"drawbox=x=20:y={y}:w={W - 40}:h={h}:color=0x141419:t=fill:{on}")
            f.append(f"drawbox=x=20:y={y}:w=170:h={h}:color=0x{bosslook.RGB[k]}:t=fill:{on}")
        inputs: list[str] = []
        chain = [",".join(f) + "[p0]"]
        n = 0
        top: tuple[int, int, int, int] | None = None
        for i, x, y, w, h in bosslook.tiles(bosses):
            if i not in pictures:
                continue
            at = when.get(bosses[i]["tier"], 0.0)
            c = bosslook.RGB[bosses[i]["tier"]]
            if i == 0:
                top = (x, y, w, h)
                at = first + 2.5
                c = bosslook.GOLD
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.3f}", "-i",
                       str(pictures[i])]  # fmt: skip
            chain.append(
                f"[{n}:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"drawbox=x=0:y=0:w=iw:h=ih:color=0x{c}:t={6 if i == 0 else 3}[i{n}]"
            )
            chain.append(f"[p{n}][i{n}]overlay={x}:{y}:enable='gte(t,{at:.3f})'[p{n + 1}]")
            n += 1
        out = f"p{n}"
        if top is not None and 0 in pictures:  # who it was, large, before he takes his place
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.3f}", "-i",
                       str(pictures[0])]  # fmt: skip
            on = f"between(t,{first:.3f},{first + 2.5:.3f})"
            chain.append(f"[{out}]drawbox=x=0:y=0:w=iw:h=ih:color=black@0.62:t=fill:"
                         f"enable='{on}'[q0]")  # fmt: skip
            chain.append(f"[{n}:v]scale=620:620,drawbox=x=0:y=0:w=iw:h=ih:color=0x{bosslook.GOLD}"
                         "@1:t=12[big]")  # fmt: skip
            chain.append(f"[q0][big]overlay={(W - 620) // 2}:130:enable='{on}'[q1]")
            out = "q1"
        chain.append(f"[{out}]{words},trim=duration={d:.4f},format=yuv420p,setsar=1[v]")
        return inputs, ";".join(chain)

    def join(self, pieces: list[Path], sound: npt.NDArray[np.float32], folder: Path,
             out: Path) -> None:  # fmt: skip
        """The pieces one after another without another encode, with the finished sound."""
        out.parent.mkdir(parents=True, exist_ok=True)
        wav, leveled = folder / "mix.wav", folder / "sound.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())
        run([self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin", "-i", str(wav),
             "-af", "loudnorm=I=-14:TP=-1.2:LRA=11", "-ar", str(RATE), str(leveled)],
            timeout_s=900)  # fmt: skip
        listing = pieces[0].parent / "pieces.txt"  # names in it are read from where it lies
        listing.write_text("".join(f"file '{p.name}'\n" for p in pieces), encoding="utf-8")
        part = out.with_suffix(".part.mp4")
        run([self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin", "-f", "concat",
             "-safe", "0", "-i", str(listing), "-i", str(leveled), "-map", "0:v", "-map", "1:a",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags", "+faststart",
             str(part)], timeout_s=1800)  # fmt: skip
        part.replace(out)
        for p in (wav, leveled):
            p.unlink(missing_ok=True)


def _cover(area: Rect, aspect: float, want: float, down: float, across: float = 0.5) -> str:
    """Crop: the largest window of that shape inside an area. down: 0 its top, 1 its bottom.
    across: what to keep in the middle, 0 to 1 over the area."""
    x, y, w, h = area
    shape = w * aspect / h  # of the area, in pixels
    cw, ch = (w, h * shape / want) if shape < want else (w * want / shape, h)
    cx = x + min(max(w * across - cw / 2, 0.0), w - cw)
    cy = y + (h - ch) * down
    return f"crop=iw*{cw:.5f}:ih*{ch:.5f}:iw*{cx:.5f}:ih*{cy:.5f}"


def _run_in(cmd: list[str], folder: Path) -> None:
    p = subprocess.run(cmd, capture_output=True, cwd=folder, stdin=subprocess.DEVNULL,
                       timeout=600, check=False, **POPEN_FLAGS)  # fmt: skip
    if p.returncode:
        raise ToolchainError(p.stderr.decode("utf-8", "replace").strip()[-500:])
