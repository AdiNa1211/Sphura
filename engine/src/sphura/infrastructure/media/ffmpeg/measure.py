"""Reads a finished video back for measuring: audio as numbers, small gray frames,
integrated loudness and peak."""

from __future__ import annotations

import re

import numpy as np
import numpy.typing as npt

from sphura.infrastructure.media.ffmpeg.process import run, run_bytes
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain

AUDIO_SR = 16000
FRAME_FPS, FRAME_W, FRAME_H = 4, 192, 108


class VideoMeter:
    def __init__(self, toolchain: FFmpegToolchain) -> None:
        self._tc = toolchain

    def audio(self, path: str) -> npt.NDArray[np.float32]:
        raw = run_bytes(
            [self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-i", path, "-vn",
             "-ac", "1", "-ar", str(AUDIO_SR), "-f", "f32le", "pipe:1"],
            timeout_s=120,
        )  # fmt: skip
        return np.frombuffer(raw[: len(raw) // 4 * 4], np.float32)

    def frames(self, path: str) -> npt.NDArray[np.uint8]:
        """(n, h, w) gray frames, FRAME_FPS per second."""
        raw = run_bytes(
            [self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-i", path, "-an",
             "-vf", f"fps={FRAME_FPS},scale={FRAME_W}:{FRAME_H}:flags=area,format=gray",
             "-f", "rawvideo", "pipe:1"],
            timeout_s=180,
        )  # fmt: skip
        size = FRAME_W * FRAME_H
        n = len(raw) // size
        return np.frombuffer(raw[: n * size], np.uint8).reshape(n, FRAME_H, FRAME_W)

    def loudness(self, path: str) -> tuple[float | None, float | None]:
        """(integrated LUFS, true peak dBFS), None when the file has no audio."""
        proc = run(
            [self._tc.ffmpeg, "-hide_banner", "-nostdin", "-i", path, "-vn", "-af",
             "ebur128=peak=true:framelog=quiet", "-f", "null", "-"],
            timeout_s=120,
        )  # fmt: skip
        tail = proc.stderr.split("Summary:")[-1]
        lufs = re.search(r"\bI:\s+(-?[\d.]+) LUFS", tail)
        peak = re.search(r"\bPeak:\s+(-?[\d.]+) dBFS", tail)
        return (float(lufs.group(1)) if lufs else None, float(peak.group(1)) if peak else None)
