"""Join stretches of several recordings into one video (Lore Shorts with scenes from more
than one video). Each stretch is its own fast-seek input, scaled and padded to one size."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from sphura.infrastructure.media.ffmpeg.process import run


def stitch(ffmpeg: str, parts: Sequence[tuple[str, float, float, int | None]], out: Path,
           width: int, height: int, fps: float) -> Path:  # fmt: skip
    """parts: (source file, start s, end s, audio stream index or None). Re-encoded once at
    high quality; the Short is rendered from this file like from any recording."""
    if not parts:
        raise ValueError("nothing to stitch")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-hide_banner", "-y"]
    chains, pads = [], []
    for k, (src, a, b, audio) in enumerate(parts):
        cmd += ["-ss", f"{a:.3f}", "-t", f"{max(0.1, b - a):.3f}", "-i", src]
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
    tmp = out.with_suffix(".part.mp4")
    cmd += ["-filter_complex", ";".join(chains), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", str(tmp)]  # fmt: skip
    run(cmd, timeout_s=1800)
    tmp.replace(out)
    return out
