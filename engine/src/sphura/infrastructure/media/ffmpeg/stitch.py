"""Join stretches of several recordings into one video (Lore Shorts with scenes from more
than one video). Each stretch is its own fast-seek input, scaled and padded to one size."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

from sphura.domain.errors import ToolchainError
from sphura.infrastructure.media.ffmpeg.process import run

log = logging.getLogger(__name__)
_GPU = {"failed": False}  # NVENC/CUDA failed once: later stitches go straight to libx264
_NVENC = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "17",
          "-b:v", "0"]  # fmt: skip
_X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17"]


def stitch(ffmpeg: str, parts: Sequence[tuple[str, float, float, int | None]], out: Path,
           width: int, height: int, fps: float, fine: bool = False) -> Path:  # fmt: skip
    """parts: (source file, start s, end s, audio stream index or None). Re-encoded once at
    high quality; the Short is rendered from this file like from any recording."""
    # fine: close to the recording's own quality, for footage that is cut and encoded again
    if not parts:
        raise ValueError("nothing to stitch")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")
    if not _GPU["failed"]:
        try:  # NVIDIA: decode on the GPU and encode with NVENC
            run(_command(ffmpeg, parts, tmp, width, height, fps, True, fine), timeout_s=1800)
            tmp.replace(out)
            return out
        except ToolchainError as e:
            _GPU["failed"] = True
            log.info("GPU stitch unavailable, using libx264: %s", e)
    run(_command(ffmpeg, parts, tmp, width, height, fps, False, fine), timeout_s=1800)
    tmp.replace(out)
    return out


def _command(ffmpeg: str, parts: Sequence[tuple[str, float, float, int | None]], tmp: Path,
             width: int, height: int, fps: float, gpu: bool,
             fine: bool = False) -> list[str]:  # fmt: skip
    cmd = [ffmpeg, "-hide_banner", "-y"]
    hw = ["-hwaccel", "cuda"] if gpu else []
    chains, pads = [], []
    for k, (src, a, b, audio) in enumerate(parts):
        cmd += [*hw, "-ss", f"{a:.3f}", "-t", f"{max(0.1, b - a):.3f}", "-i", src]
        fit = f"scale={width}:{height}:force_original_aspect_ratio=decrease"
        chains.append(
            f"[{k}:v:0]setpts=PTS-STARTPTS,{fit},pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
            f"setsar=1,fps={fps:.3f},format=yuv420p[v{k}]"
        )
        if audio is None:  # a silent recording: keep the timeline with silence
            chains.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{b - a:.3f}[a{k}]")
        else:
            chains.append(
                f"[{k}:{audio}]asetpts=PTS-STARTPTS,aresample=48000,"
                f"aformat=channel_layouts=stereo,apad,atrim=0:{b - a:.3f}[a{k}]"
            )
        pads.append(f"[v{k}][a{k}]")
    chains.append(f"{''.join(pads)}concat=n={len(parts)}:v=1:a=1[v][a]")
    return [*cmd, "-filter_complex", ";".join(chains), "-map", "[v]", "-map", "[a]",
            *(("14" if fine and x == "17" else x) for x in (_NVENC if gpu else _X264)), "-c:a", "aac", "-b:a", "192k",  # noqa: E501
            "-movflags", "+faststart", str(tmp)]  # fmt: skip
