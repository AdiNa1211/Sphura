"""Footage quality: is the picture live gameplay, or a black, frozen or menu stretch?

Pure numpy, so one definition serves both ends: `live_mask` reads the analysis signals of the
recording (before any edit exists) and `analyse` reads the gray frames of a rendered draft.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt

LIVE_BRIGHT, LIVE_MOTION, LIVE_STILL = 0.035, 0.003, 0.5  # signal thresholds of live play
BLACK_MEAN, BLACK_PEAK = 8.0, 30.0  # gray levels: a black frame has no bright pixel either
STILL_LEVELS = 0.5  # mean gray-level change between frames under which the picture is still
STILL_MIN_S = 1.25  # shorter holds are our own freeze frames
EDGE_FADE_S = 0.75  # a black run this short at either end is a fade, not dead footage

Mask = npt.NDArray[np.bool_]


def live_mask(
    still: npt.NDArray[Any], brightness: npt.NDArray[Any], motion: npt.NDArray[Any]
) -> Mask:
    """Per signal step: real gameplay on screen (not a menu, a black screen or a held frame)."""
    return np.asarray((still < LIVE_STILL) & (brightness > LIVE_BRIGHT) & (motion > LIVE_MOTION))


def _runs(mask: Mask) -> list[tuple[int, int]]:
    if not mask.any():
        return []
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False].astype(np.int8)))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def analyse(frames: npt.NDArray[np.uint8], fps: float, game_frac: float = 1.0) -> dict[str, Any]:
    """Dead stretches of a rendered draft. `game_frac` is the top share of the frame that
    shows the game (a facecam strip below would hide a frozen game). Stretches are
    [start_s, end_s, "black" | "frozen"]."""
    n = len(frames)
    out: dict[str, Any] = {"unusable_share": 0.0, "unusable_run_s": 0.0, "dead_spans": []}
    if n < 2:
        return out
    rows = max(int(frames.shape[1] * min(max(game_frac, 0.2), 1.0)), 1)
    g = frames[:, :rows].astype(np.float32)
    flat = g.reshape(n, -1)
    black = (flat.mean(axis=1) < BLACK_MEAN) & (np.percentile(flat, 99, axis=1) < BLACK_PEAK)
    diff = np.r_[999.0, np.abs(np.diff(g, axis=0)).mean(axis=(1, 2))]
    dead = np.zeros(n, bool)
    spans: list[list[Any]] = []
    for a, b in _runs(black):
        if (a == 0 or b == n) and (b - a) / fps <= EDGE_FADE_S:
            continue
        dead[a:b] = True
        spans.append([round(a / fps, 2), round(b / fps, 2), "black"])
    for a, b in _runs(diff < STILL_LEVELS):
        if (b - a) / fps >= STILL_MIN_S:
            dead[a:b] = True
            spans.append([round(a / fps, 2), round(b / fps, 2), "frozen"])
    out["unusable_share"] = round(float(dead.mean()), 3)
    out["unusable_run_s"] = round(max((s[1] - s[0] for s in spans), default=0.0), 2)
    out["dead_spans"] = sorted(spans)
    return out
