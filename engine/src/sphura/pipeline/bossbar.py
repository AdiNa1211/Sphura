"""How much health a boss has left, read from the health bar of any game.

The bar is learned from the fights themselves: a strip that always starts at the same place,
is bright from there on, and gets shorter as fights go on. No game-specific template."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

LEFT, JUMP = 0.8, 0.5  # how often the bar's start is lit; how much less the picture before it is
MIN_LEN = 0.25  # of the picture's width
RISE, EMPTY = 0.12, 0.2  # the lit share only falls along the bar, down to this at its far end
CLOSE = 0.72  # a pixel still belongs to the bar at this share of its start's brightness

Gray = npt.NDArray[np.float32]


@dataclass(frozen=True, slots=True)
class Bar:
    y0: int
    y1: int
    x0: int
    x1: int
    h: int  # of the frames it was learned on
    w: int

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("y0", "y1", "x0", "x1", "h", "w")}


def light(rgb: npt.NDArray[np.uint8]) -> Gray:
    """Brightest channel: a red or a gold bar is as bright as a white one."""
    return rgb.max(axis=3).astype(np.float32)


def learn(rgb: npt.NDArray[np.uint8]) -> Bar | None:
    """The health bar in frames of fights (n, h, w, 3); None when no strip behaves like one:
    always lit where it starts, and lit less and less often towards its far end."""
    g = light(rgb)
    n, h, w = g.shape
    if n < 12:
        return None
    lit = (g > 150).mean(axis=0)
    found: list[tuple[int, int, int]] = []  # row, start, end
    for y in range(int(h * 0.01), h):
        row = lit[y]
        for x in range(max(3, int(w * 0.02)), int(w * 0.7)):
            here = float(row[x : x + 4].min())
            if here < LEFT or here - float(row[max(0, x - 3) : x].min()) < JUMP:
                continue
            tail = row[x:]
            gone = np.flatnonzero(tail < 0.004)
            end = int(gone[0]) if len(gone) else len(tail)
            low = np.minimum.accumulate(tail[:end])
            up = np.flatnonzero(tail[:end] - low > RISE)
            end = int(up[0]) if len(up) else end
            if end >= w * MIN_LEN and float(tail[max(0, end - 4) : end].min()) <= EMPTY:
                found.append((y, x, x + end))
                break
    best: list[tuple[int, int, int]] = []
    for f in found:  # the bar is a few rows thick, all with the same start
        same = [q for q in found if abs(q[1] - f[1]) <= 1 and 0 <= q[0] - f[0] <= h // 40 + 2]
        if sum(q[2] - q[1] for q in same) > sum(q[2] - q[1] for q in best):
            best = same
    if not best:
        return None
    x1 = int(np.median([q[2] for q in best]))
    return Bar(best[0][0], best[-1][0] + 1, best[0][1], x1, h, w)


def _runs(g: Gray, y0: int, y1: int, x0: int, x1: int) -> npt.NDArray[np.int64]:
    """Length of the lit run from the bar's start, per frame; two dark pixels end it."""
    strip = np.median(g[:, y0:y1, x0:x1], axis=1)
    ref = np.maximum(np.median(strip[:, :5], axis=1, keepdims=True), 1.0)
    dark = (strip < CLOSE * ref) | (strip < 110)
    both = dark[:, :-1] & dark[:, 1:]
    return np.where(both.any(axis=1), both.argmax(axis=1), strip.shape[1])


def read(rgb: npt.NDArray[np.uint8], bar: Bar) -> Gray:
    """Health left per frame, 0-1; NaN where the bar isn't on screen."""
    g = light(rgb)
    if g.shape[0] == 0:
        return np.zeros(0, np.float32)
    runs = _runs(g, bar.y0, bar.y1, bar.x0, bar.x1).astype(np.float32)
    lead = g[:, bar.y0 : bar.y1, bar.x0 : bar.x0 + 4].mean(axis=(1, 2))
    before = g[:, bar.y0 : bar.y1, max(0, bar.x0 - 3) : bar.x0].min(axis=2).mean(axis=1)
    there = (lead > 140) & (lead - before > 18)
    share = np.minimum(runs / max(bar.x1 - bar.x0, 1), 1.0)
    return np.where(there, share, np.nan).astype(np.float32)


def settle(hp: Gray) -> Gray:
    """Health over one attempt without the flashes that hide or fake it: it only goes down."""
    out = hp.copy()
    low = 1.0
    for i in range(len(out)):
        near = out[i : i + 5]
        near = near[~np.isnan(near)]
        if len(near) >= 3:
            low = min(low, float(np.median(near)))
        out[i] = low
    return out
