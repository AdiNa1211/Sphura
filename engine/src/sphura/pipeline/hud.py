"""HUD mask: the parts of a game's picture that stay put while everything else moves
(health bars, ability icons, minimap). Found once per video from a few grayscale frames
spread across it, cached, and used to keep captions off them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

BANDS, COLS = 20, 16  # the frame as a grid: slices top to bottom, columns left to right
EDGE = 30.0  # gray-level change per pixel that makes an outline
STAY_SHARE = 0.35  # HUD shows in gameplay only (not cutscenes or menus): an outline in the
#                    same place in this share of the frames belongs to the HUD
CELL_SHARE = 0.12  # a grid cell counts when this share of its pixels is HUD
MIN_FRAMES = 8
CAPTION_Y = (0.755, 0.70, 0.62, 0.80, 0.5)  # default first; the others when the HUD is in the way
CAPTION_HALF = 0.06  # a caption is about this tall (share of the frame, each way)
CLEAR_SHARE = 0.5  # a caption row is free when no HUD cell under it is set


@dataclass(frozen=True, slots=True)
class Hud:
    grid: tuple[tuple[float, ...], ...]  # BANDS rows x COLS columns: HUD share of each cell

    def to_dict(self) -> dict[str, Any]:
        return {"grid": [[round(c, 2) for c in row] for row in self.grid]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Hud:
        return cls(tuple(tuple(float(c) for c in row) for row in d["grid"]))

    def covered(
        self, y: float, x0: float = 0.0, x1: float = 1.0, half: float = CAPTION_HALF
    ) -> float:
        """Share of the HUD under a caption centred at y, across x0..x1 of the frame
        (0 top/left .. 1 bottom/right): the most-covered row of its height."""
        a = min(BANDS - 1, max(0, int((y - half) * BANDS)))
        b = min(BANDS, max(a + 1, int(np.ceil((y + half) * BANDS))))
        c0 = min(COLS - 1, max(0, int(x0 * COLS)))
        c1 = min(COLS, max(c0 + 1, int(np.ceil(x1 * COLS))))
        return float(max(max(row[c0:c1]) for row in self.grid[a:b]))


def detect(frames: npt.NDArray[np.uint8]) -> Hud | None:
    """frames: (n, h, w) grayscale. None when there are too few to tell HUD from scenery."""
    if frames.ndim != 3 or frames.shape[0] < MIN_FRAMES:
        return None
    f = frames.astype(np.float32)
    gy, gx = np.gradient(f, axis=(1, 2))
    edges = np.hypot(gx, gy) >= EDGE  # outlines: a HUD draws the same ones frame after frame
    hud = edges.mean(axis=0) >= STAY_SHARE
    rows = [np.array_split(r, COLS, axis=1) for r in np.array_split(hud, BANDS, axis=0)]
    return Hud(tuple(tuple(float(c.mean()) >= CELL_SHARE for c in row) for row in rows))


def caption_y(hud: Hud | None, x0: float = 0.0, x1: float = 1.0) -> float:
    """Where dialogue captions go: the usual spot unless the HUD sits under it, looking
    only at the part of the frame (x0..x1) the finished Short shows."""
    if hud is None:
        return CAPTION_Y[0]
    for y in CAPTION_Y:
        if hud.covered(y, x0, x1) < CLEAR_SHARE:
            return y
    return min(CAPTION_Y, key=lambda y: hud.covered(y, x0, x1))
