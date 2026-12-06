"""Cover frame: the sharpest, well-lit frame at the payoff of a finished Short."""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

WINDOW_S = (-0.4, 1.0)  # around the payoff, on the finished video's timeline
PICKS = 8
DRIFT = 0.15  # score lost per second away from the payoff
DARK, BRIGHT = 50.0, 225.0  # mean gray level outside which a frame is unusable
PICTURE = (0.1, 0.65)  # rows judged: captions and bars sit lower and would count as detail


def candidate_times(payoff_s: float, duration_s: float) -> list[float]:
    lo, hi = payoff_s + WINDOW_S[0], payoff_s + WINDOW_S[1]
    ts = np.linspace(max(0.0, lo), min(duration_s - 0.1, hi), PICKS)
    return [round(float(t), 3) for t in ts]


def sharpness(gray: npt.NDArray[np.uint8]) -> float:
    """Variance of the Laplacian: blur and motion smear score low."""
    g = gray.astype(np.float32)
    lap = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return float(lap.var())


def pick(frames: npt.NDArray[np.uint8], times: list[float], payoff_s: float) -> int:
    """Index of the best frame; frames and times line up."""
    h = frames.shape[1]
    scene = frames[:, int(PICTURE[0] * h) : int(PICTURE[1] * h)]
    sharp = np.array([sharpness(f) for f in scene])
    top = float(sharp.max()) or 1.0
    score = sharp / top - DRIFT * np.abs(np.array(times) - payoff_s)
    for i, f in enumerate(scene):
        if not DARK <= float(f.mean()) <= BRIGHT:
            score[i] -= 1.0
    return int(np.argmax(score))
