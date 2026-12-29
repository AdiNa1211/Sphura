"""AI super-resolution for Shorts: which pixels and parts need it, at what size, the cache of
upscaled parts, and the before/after preview. The renderer then draws captions, banner and
effects over the upscaled footage, so text stays sharp and a caption edit costs no new upscale."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sphura.domain.errors import InvalidMediaError, NotFoundError
from sphura.domain.models import AspectRatio, Clip, CropKeyframe, MediaAsset, VideoStream
from sphura.infrastructure.ai.superres import VERSION, SuperResEngine, SuperResError
from sphura.infrastructure.media.ffmpeg.render import SuperSource, canvas_of, cover_of
from sphura.pipeline.reframe import framed, framing_spans
from sphura.pipeline.styles import geometry
from sphura.pipeline.transitions import render_plan
from sphura.ports.repositories import ClipRepository, MediaAssetRepository
from sphura.ports.storage import StorageProvider

log = logging.getLogger(__name__)

TARGETS = {1080: "1080p", 1440: "QHD", 2160: "4K"}
# look -> (clean-up, strength). Measured on real gameplay against the true picture: at these
# strengths the detail matches the original; the model's full strength oversharpens
LOOKS = {"natural": (0.35, 0.65), "crisp": (0.5, 0.9), "clean": (1.0, 0.75)}
STARVED_BPP = 0.02  # H.264 bits per pixel below which a recording is mostly blocks and smear
THIN_BPP = 0.05  # below this (a 1080p60 stream under 6 Mbps) a picture has no true 1080p detail
REDUCE, REDUCE_GAIN = 2 / 3, 1.15  # what the model is shown then, and the strength to match
MAX_SCALE, MAX_SIDE = 4.0, 8192  # the model's own scale; the largest HEVC picture
CACHE_GB = 12.0
PREVIEW_S = 1.2


def clean(c: dict[str, Any] | None) -> dict[str, Any]:
    """The stored setting: on, target (short side in px), look, skip (recording ranges of the
    parts left as they are). Empty when never used, so older exports stay current."""
    c = c or {}
    if not c.get("on") and not c.get("skip") and "target" not in c:
        return {}
    skip = []
    for r in (c.get("skip") or [])[:200]:
        with contextlib.suppress(TypeError, ValueError, IndexError):
            a, b = round(float(r[0]), 3), round(float(r[1]), 3)
            if b > a:
                skip.append([a, b])
    try:
        target = int(c.get("target") or 1440)
    except (TypeError, ValueError):
        target = 1440
    look = str(c.get("look") or "auto")
    return {"on": bool(c.get("on")), "target": target if target in TARGETS else 1440,
            "look": look if look in LOOKS else "auto", "skip": skip}  # fmt: skip


def _bpp(v: VideoStream) -> float | None:
    if not v.bit_rate:
        return None
    better = 1.0 if v.codec == "h264" else 1.7  # newer codecs do more with fewer bits
    return v.bit_rate * better / max(1.0, v.display_width * v.display_height * v.fps)


def look_of(cfg: dict[str, Any], v: VideoStream) -> str:
    if cfg["look"] in LOOKS:
        return str(cfg["look"])
    bpp = _bpp(v)
    return "clean" if bpp is not None and bpp < STARVED_BPP else "natural"


def recipe(cfg: dict[str, Any], v: VideoStream) -> tuple[float, float, float]:
    """(clean-up, strength, size shown to the model) for this look and recording."""
    dn, strength = LOOKS[look_of(cfg, v)]
    bpp = _bpp(v)
    if min(v.display_width, v.display_height) >= 1000 and bpp is not None and bpp < THIN_BPP:
        return dn, round(strength * REDUCE_GAIN, 3), REDUCE
    return dn, strength, 1.0


def _skipped(cfg: dict[str, Any], a: float, b: float) -> bool:
    mid = (a + b) / 2
    return any(x <= mid <= y for x, y in cfg["skip"])


def frame_need(clip: Clip, v: VideoStream, target: int) -> tuple[int, int, list[int]]:
    """(width, height) the whole frame is brought to, and the box [x, y, w, h] in recording
    pixels that the Short really shows: only that box goes through the model."""
    w, h = v.display_width, v.display_height
    x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0
    if clip.aspect == AspectRatio.LANDSCAPE:
        k = target / min(w, h)
    else:
        g = geometry(clip, w, h)
        out_w, out_h = g.out_w * target / 1080, g.video_h * target / 1080
        cv = cover_of(clip)
        seen = float(cv["top"]) if cv else 1.0  # below this the banner covers the footage
        layers = [ly for ly in canvas_of(clip) if float(ly["dst"][1]) < seen]
        if layers:
            k = max(max(ly["dst"][2] * out_w / (ly["src"][2] * w),
                        ly["dst"][3] * out_h / (ly["src"][3] * h)) for ly in layers)  # fmt: skip
            x0, y0 = (min(ly["src"][i] for ly in layers) for i in (0, 1))
            x1, y1 = (max(ly["src"][i] + ly["src"][i + 2] for ly in layers) for i in (0, 1))
        elif clip.layout == "fit":
            k = out_w / w
        else:
            k = out_h / h
            half = min(1.0, h * out_w / out_h / w) / 2
            keys = framed(clip.crop_path, framing_spans(clip)) or [CropKeyframe(0.0, 0.5, 0.5)]
            cx = [min(max(q.cx, half), 1 - half) for q in keys]
            x0, x1, y1 = min(cx) - half, max(cx) + half, seen
    k = min(max(k, 1.0), MAX_SCALE, MAX_SIDE / max(w, h))
    oh = round(h * k) // 2 * 2
    ow = round(oh * w / h) // 2 * 2
    m = 16  # a little more than is shown, so its edge never is
    bx, by = max(0, int(x0 * w) - m) // 2 * 2, max(0, int(y0 * h) - m) // 2 * 2
    bw, bh = min(w - bx, int(x1 * w) + m - bx), min(h - by, int(y1 * h) + m - by)
    return ow, oh, [bx, by, bw, bh]


class SuperResService:
    def __init__(
        self, clips: ClipRepository, assets: MediaAssetRepository, storage: StorageProvider,
        engine: SuperResEngine, data_dir: Path,
    ) -> None:  # fmt: skip
        self._clips, self._assets, self._storage, self.engine = clips, assets, storage, engine
        self._pace_file = data_dir / "superres.json"
        self._previews: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # --- speed of this PC -----------------------------------------------------------------

    def _pace(self) -> float:
        """Million recording pixels upscaled per second, as last measured; 0 when unknown."""
        try:
            return float(json.loads(self._pace_file.read_text(encoding="utf-8"))["mpix_s"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0

    def _learn(self, frames: int, job: dict[str, Any], seconds: float) -> None:
        if frames > 20 and seconds > 1:
            pixels = job["box"][2] * job["box"][3] * job["reduce"] ** 2
            pace = round(frames * pixels / 1e6 / seconds, 2)
            with contextlib.suppress(OSError):
                self._pace_file.write_text(json.dumps({"mpix_s": pace}), encoding="utf-8")

    # --- what the editor shows ------------------------------------------------------------

    def _load(self, clip_id: str) -> tuple[Clip, MediaAsset, VideoStream]:
        clip = self._clips.get(clip_id)
        if clip is None:
            raise NotFoundError("clip not found")
        asset = self._assets.get(clip.asset_id)
        if asset is None or asset.media_info is None or not asset.media_info.primary_video:
            raise InvalidMediaError("the recording's details are missing")
        return clip, asset, asset.media_info.primary_video

    def info(self, clip_id: str) -> dict[str, Any]:
        """Hardware, sizes that make sense for this Short, and how long they would take."""
        clip, asset, v = self._load(clip_id)
        cfg = clean({**(clip.publish.get("super_res") or {}), "on": True})
        fps = min(v.fps, 60.0)
        secs = sum(b - a for a, b in self._ranges(clip, asset, cfg))
        pace = self._pace()
        sizes: list[dict[str, Any]] = []
        gpu, less = self.engine.gpu(), recipe(cfg, v)[2] ** 2
        for t, name in TARGETS.items():
            _, oh, box = frame_need(clip, v, t)
            left = self._missing(clip, asset, {**cfg, "target": t})
            sizes.append({
                "target": t, "name": name, "scale": round(oh / v.display_height, 2),
                "gains": oh / v.display_height > 1.05,
                "seconds": round(left * fps * box[2] * box[3] / 1e6 * less / pace)
                if pace else None,
                "heavy": t == 2160 and bool(gpu and gpu[1] < 8),
            })  # fmt: skip
        hd: int = next((s["target"] for s in sizes if s["gains"]), 2160)
        best = max(hd, 1440) if gpu and gpu[1] >= 6 else hd
        return {
            **self.engine.status(), "sizes": sizes, "suggested": best,
            "source": f"{v.display_width}x{v.display_height}", "hdr": v.hdr,
            "auto_look": look_of({"look": "auto"}, v), "footage_s": round(secs, 1),
        }  # fmt: skip

    # --- parts and their cache ------------------------------------------------------------

    def _ranges(self, clip: Clip, asset: MediaAsset, cfg: dict[str, Any]) -> list[list[float]]:
        """The recording stretches to upscale; overlapping ones (a teaser) are done once."""
        assert asset.media_info is not None
        plan = render_plan(clip, asset.media_info.duration_s)
        out: list[list[float]] = []
        for a, b in sorted((s.start_s, s.end_s) for s in plan.segments):
            if _skipped(cfg, a, b):
                continue
            if out and a <= out[-1][1] + 1e-3:
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b])
        return out

    def _folder(self, clip: Clip) -> Path:
        return self._storage.artifact_path(clip.project_id, "superres", "x").parent

    def _look_key(self, clip: Clip, asset: MediaAsset, cfg: dict[str, Any]) -> str:
        assert asset.media_info is not None and asset.media_info.primary_video
        v = asset.media_info.primary_video
        ow, oh, box = frame_need(clip, v, cfg["target"])
        with contextlib.suppress(OSError):
            size = os.path.getsize(asset.source_uri)
            return hashlib.sha1(json.dumps(
                [VERSION, asset.source_uri, size, ow, oh, box, recipe(cfg, v)]
            ).encode()).hexdigest()[:12]  # fmt: skip
        raise InvalidMediaError("the recording this Short was cut from can't be opened")

    def _cached(self, clip: Clip, key: str) -> list[tuple[float, float, Path]]:
        """Upscaled files that match: named <key>_<start ms>_<end ms>.mp4."""
        out = []
        for f in self._folder(clip).glob(f"{key}_*.mp4"):
            with contextlib.suppress(ValueError):
                a, b = f.stem.split("_")[1:3]
                out.append((int(a) / 1000, int(b) / 1000, f))
        return out

    def _missing(self, clip: Clip, asset: MediaAsset, cfg: dict[str, Any]) -> float:
        try:
            have = self._cached(clip, self._look_key(clip, asset, cfg))
        except InvalidMediaError:
            have = []
        return sum(b - a for a, b in self._ranges(clip, asset, cfg)
                   if not _covering(have, a, b))  # fmt: skip

    def prepare(
        self, clip: Clip, asset: MediaAsset, report: Callable[[float], None]
    ) -> SuperSource | None:
        """Upscales what this Short needs and hands it to the renderer; None when it's off."""
        cfg = clean(clip.publish.get("super_res"))
        if not cfg.get("on"):
            return None
        assert asset.media_info is not None and asset.media_info.primary_video
        v = asset.media_info.primary_video
        st = self.engine.status()
        if not st["supported"]:
            raise SuperResError(st["why"] + " Turn Super Resolution off to export.")
        if v.hdr:
            raise SuperResError("Super Resolution doesn't support HDR recordings yet. "
                                "Turn it off to export.")  # fmt: skip
        key, folder = self._look_key(clip, asset, cfg), self._folder(clip)
        ranges = self._ranges(clip, asset, cfg)
        if not ranges:
            return None
        ow, oh, _ = frame_need(clip, v, cfg["target"])
        have = self._cached(clip, key)
        todo = [(a, b) for a, b in ranges if not _covering(have, a, b)]
        total = sum(b - a for a, b in todo)
        report(0.0)
        if todo:
            self._make_room(folder, total * ow * oh * min(v.fps, 60) * 0.12 / 8)
            with self.engine.turn(lambda _s, _m: report(0.0)):
                names = [f"{key}_{round(a * 1000)}_{round(b * 1000)}" for a, b in todo]
                job = self._job(asset, clip, v, cfg)
                job["parts"] = [
                    {"start_s": a, "dur_s": b - a, "out": str(folder / f"{n}.part.mp4")}
                    for (a, b), n in zip(todo, names, strict=True)
                ]

                def finished(i: int) -> None:  # kept even when a later part is cancelled
                    (folder / f"{names[i]}.part.mp4").replace(folder / f"{names[i]}.mp4")

                r = self.engine.run(job, lambda s, _: report(s or 0.0), finished)
                self._learn(r["frames"], job, r["seconds"])
        have = self._cached(clip, key)
        files = []
        for a, b in ranges:
            hit = _covering(have, a, b)
            if hit is None:
                raise SuperResError("an upscaled part went missing; export again")
            with contextlib.suppress(OSError):
                os.utime(hit[2])  # used now: the last to be cleaned up
            files.append(hit)
        return SuperSource(files, oh, cfg["target"] / 1080)

    def _job(
        self, asset: MediaAsset, clip: Clip, v: VideoStream, cfg: dict[str, Any]
    ) -> dict[str, Any]:
        ow, oh, box = frame_need(clip, v, cfg["target"])
        dn, strength, reduce = recipe(cfg, v)
        fps = min(v.fps, 60.0)
        return {
            "src": asset.source_uri,
            "width": v.display_width, "height": v.display_height, "out_w": ow, "out_h": oh,
            "fps": f"{round(fps * 1000)}/1000", "fps_f": fps, "box": box,
            "denoise": dn, "strength": strength, "reduce": reduce,
        }  # fmt: skip

    def _make_room(self, folder: Path, need: float) -> None:
        """Drops the parts not used for longest, then checks the disk can take the new ones."""
        folder.mkdir(parents=True, exist_ok=True)
        for f in folder.glob("*.part.mp4"):
            with contextlib.suppress(OSError):
                if time.time() - f.stat().st_mtime > 3600:
                    f.unlink()
        files = sorted((f for f in folder.parent.parent.glob("*/superres/*.mp4")),
                       key=lambda f: f.stat().st_mtime)  # fmt: skip
        size = sum(f.stat().st_size for f in files)
        while files and size + need > CACHE_GB * 1e9:
            f = files.pop(0)
            size -= f.stat().st_size
            with contextlib.suppress(OSError):
                f.unlink()
        free = shutil.disk_usage(folder).free
        if free < need + 2e9:
            raise SuperResError(f"not enough disk space to upscale: about {need / 1e9 + 2:.0f} GB "
                                f"is needed and {free / 1e9:.0f} GB is free")  # fmt: skip

    # --- before / after -------------------------------------------------------------------

    def preview(self, clip_id: str, src_s: float, cfg: dict[str, Any]) -> dict[str, Any]:
        """Starts a short before/after of the footage at this moment of the recording."""
        clip, asset, v = self._load(clip_id)
        cfg = clean({**cfg, "on": True, "skip": []})
        st = self.engine.status()
        if not st["ready"]:
            raise SuperResError(st["why"] or "Super Resolution isn't set up yet")
        if v.hdr:
            raise SuperResError("Super Resolution doesn't support HDR recordings yet")
        with self._lock:
            old = self._previews.get(clip_id)
            if old and old["busy"]:
                old["cancel"] = True
            state: dict[str, Any] = {"busy": True, "progress": 0.0, "step": "Starting the GPU",
                                     "error": "", "cancel": False, "token": 0}  # fmt: skip
            self._previews[clip_id] = state
        end = (asset.media_info.duration_s if asset.media_info else None) or src_s + PREVIEW_S
        a = round(max(0.0, min(src_s, end - PREVIEW_S - 0.1)), 3)
        threading.Thread(target=self._preview, daemon=True, name="superres-preview",
                         args=(clip, asset, v, cfg, a, state)).start()  # fmt: skip
        return self.preview_state(clip_id)

    def _preview(self, clip: Clip, asset: MediaAsset, v: VideoStream, cfg: dict[str, Any],
                 a: float, state: dict[str, Any]) -> None:  # fmt: skip
        class Stopped(Exception):
            pass

        def poll(s: float | None, m: str) -> None:
            if state["cancel"]:
                raise Stopped
            if s is not None:
                state.update(progress=s, step="Upscaling")
            elif m:
                state["step"] = m[0].upper() + m[1:]

        token = time.time_ns() // 1_000_000
        after, before = (self.preview_file(clip, k, token) for k in ("after", "before"))
        try:
            with self.engine.turn(poll):
                job = self._job(asset, clip, v, cfg)
                job["parts"] = [{"start_s": a, "dur_s": PREVIEW_S, "out": str(after),
                                 "before": str(before)}]  # fmt: skip
                r = self.engine.run(job, poll)
                self._learn(r["frames"], job, r["seconds"])
            state["token"] = token
            for f in after.parent.glob(f"preview-{clip.id}-*.mp4"):
                if str(token) not in f.name:
                    with contextlib.suppress(OSError):
                        f.unlink()
        except Stopped:
            pass
        except Exception as e:
            log.warning("super resolution preview failed: %s", e)
            state["error"] = str(e) or type(e).__name__
        finally:
            state["busy"] = False

    def preview_file(self, clip: Clip, which: str, token: int) -> Path:
        return self._folder(clip) / f"preview-{clip.id}-{token}-{which}.mp4"

    def preview_state(self, clip_id: str) -> dict[str, Any]:
        st = self._previews.get(clip_id)
        if st is None:
            return {"busy": False, "progress": 0, "step": "", "error": "", "token": 0}
        return {k: v for k, v in st.items() if k != "cancel"}

    def preview_cancel(self, clip_id: str) -> None:
        if st := self._previews.get(clip_id):
            st["cancel"] = True

    def preview_path(self, clip_id: str, which: str) -> Path:
        clip, _, _ = self._load(clip_id)
        f = self.preview_file(clip, "before" if which == "before" else "after",
                              int(self.preview_state(clip_id)["token"]))  # fmt: skip
        if not f.is_file():
            raise NotFoundError("no comparison has been made yet")
        return f


def _covering(
    have: list[tuple[float, float, Path]], a: float, b: float
) -> tuple[float, float, Path] | None:
    return next((x for x in have if x[0] <= a + 0.002 and x[1] >= b - 0.002), None)
