"""Filmstrip tiles for the editor timeline: one ffmpeg pass per stretch of the recording
instead of one process (and one seek into a 1440p file) per tile."""

from __future__ import annotations

import math

from sphura.infrastructure.media.ffmpeg.process import run_bytes

SOI, EOI = b"\xff\xd8", b"\xff\xd9"


def strip_frames(
    ffmpeg: str, uri: str, start_s: float, end_s: float, width: int = 160, fps: float = 2.0
) -> list[tuple[float, bytes]]:
    """(time, jpeg) on a fixed 1/fps grid from start_s up to end_s."""
    a = math.floor(max(0.0, start_s) * fps) / fps
    if end_s <= a:
        return []
    out = run_bytes(
        [
            ffmpeg, "-hide_banner", "-v", "error", "-nostdin",
            "-ss", f"{a:.3f}", "-t", f"{end_s - a:.3f}", "-i", uri,
            "-map", "0:v:0", "-an", "-sn",
            "-vf", f"fps={fps:g},scale={width}:-2:flags=bicubic",
            "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
        ],
        timeout_s=max(60.0, (end_s - a) * 2),
    )  # fmt: skip
    return [(round(a + i / fps, 3), j) for i, j in enumerate(split_jpegs(out))]


def split_jpegs(data: bytes) -> list[bytes]:
    """Separate a stream of concatenated JPEGs (ffmpeg writes no embedded thumbnails)."""
    out, pos = [], 0
    while True:
        s = data.find(SOI, pos)
        if s < 0:
            break
        e = data.find(EOI + SOI, s + 2)
        end = len(data) if e < 0 else e + 2
        out.append(data[s:end])
        pos = end
    return out
