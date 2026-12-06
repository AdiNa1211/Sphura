from __future__ import annotations

import numpy as np
import numpy.typing as npt

from sphura.infrastructure.media.ffmpeg.process import run_bytes
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain


class GrayFrameSampler:
    """Small grayscale frames as numpy arrays (for measuring, not for showing)."""

    def __init__(self, toolchain: FFmpegToolchain) -> None:
        self._tc = toolchain

    def frames(
        self, uri: str, times_s: list[float], width: int, height: int
    ) -> npt.NDArray[np.uint8]:
        out = np.zeros((len(times_s), height, width), np.uint8)
        for i, t in enumerate(times_s):
            raw = run_bytes(
                [
                    self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin",
                    "-ss", f"{max(t, 0):.3f}", "-i", uri, "-frames:v", "1",
                    "-vf", f"scale={width}:{height}:flags=area,format=gray",
                    "-f", "rawvideo", "pipe:1",
                ],
                timeout_s=60,
            )  # fmt: skip
            if len(raw) == width * height:
                out[i] = np.frombuffer(raw, np.uint8).reshape(height, width)
        return out
