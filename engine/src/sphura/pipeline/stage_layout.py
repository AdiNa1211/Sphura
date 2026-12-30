"""Where a stream shows the game and where it shows the streamer.

Every layout is read from the picture itself, so a new overlay needs no new code: a border
between two areas stays put while the game moves, the game fills the largest moving area and
the camera is the other area in which something moves."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

Rect = tuple[float, float, float, float]  # x, y, width, height as shares of the frame
MOVES, STEP = 12.0, 8.0  # gray levels: a pixel that changes over time; a standing border
BORDER = 0.55  # share of the frame's width a border runs through
MIN_AREA, MIN_CAM = 0.1, 0.06  # an area's smallest side; how much of a camera area moves
SAMPLES = 40
SIZE = (180, 320)  # what `find` expects of a vertical stream
# The layout SPHURA's fight, death and banner readers were tuned on
USUAL: Rect = (0.0, 0.062, 1.0, 0.643)

WIDE_X, WIDE_W = 0.26, 0.48


@dataclass(frozen=True, slots=True)
class StageLayout:
    game: Rect
    cam: Rect | None = None  # the camera's whole area
    face: Rect | None = None  # the part of it in which the streamer moves

    @property
    def usual(self) -> bool:
        """The game sits where the detectors expect it."""
        return self.game[1] < 0.16 and abs(self.game[1] + self.game[3] - USUAL[1] - USUAL[3]) < 0.09

    @property
    def beside(self) -> Rect | None:
        """Free room beside the streamer, when the camera only takes one side."""
        c, f = self.cam, self.face
        if c is None or f is None:
            return None
        right, left = c[0] + c[2] - f[0] - f[2], f[0] - c[0]
        if right > 0.35 and left < 0.12:
            return (f[0] + f[2], c[1], right, c[3])
        return (c[0], c[1], left, c[3]) if left > 0.35 and right < 0.12 else None

    def to_dict(self) -> dict[str, Any]:
        return {"game": list(self.game), "cam": list(self.cam) if self.cam else None,
                "face": list(self.face) if self.face else None}  # fmt: skip

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageLayout:
        def rect(v: Any) -> Rect | None:
            return (float(v[0]), float(v[1]), float(v[2]), float(v[3])) if v else None

        return cls(rect(d["game"]) or (0.0, 0.0, 1.0, 1.0), rect(d.get("cam")), rect(d.get("face")))


def in_wide(crop: Rect) -> Rect:
    """Where a crop (width, height, x, y) of the usual layout lies in a horizontal stream, whose
    middle is what a vertical one shows of the game."""
    w, h, x, y = crop
    return (w * WIDE_W, h / USUAL[3], WIDE_X + x * WIDE_W, (y - USUAL[1]) / USUAL[3])


FULL = StageLayout((0.0, 0.0, 1.0, 1.0))


def _borders(
    f: npt.NDArray[np.float32], axis: int, through: float = BORDER
) -> list[tuple[int, float]]:
    """Places along `axis` (1: rows, 2: columns) where a standing border crosses the picture,
    with the share of the crossing it runs through."""
    d = np.median(np.abs(np.diff(f, axis=axis)).max(axis=3), axis=0) > STEP
    share = d.mean(axis=2 - axis)
    out: list[tuple[int, float]] = []
    for i in np.flatnonzero(share >= through):
        if out and i + 1 - out[-1][0] <= 4:
            if share[i] > out[-1][1]:
                out[-1] = (int(i) + 1, float(share[i]))
            continue
        out.append((int(i) + 1, float(share[i])))
    return out


def _areas(cuts: list[tuple[int, float]], n: int, live: npt.NDArray[np.float64]) -> list[list[int]]:
    """The areas between borders. A line inside one area (a goal bar, a boss's health) has the
    same life on both sides of it, or doesn't run all the way through."""
    edges = [(0, 1.0), *cuts, (n, 1.0)]
    out: list[list[int]] = []
    for (a, solid), (b, _) in itertools.pairwise(edges):
        if b <= a:
            continue
        if out:
            p = out[-1]
            x, y = float(live[p[0] : p[1]].mean()), float(live[a:b].mean())
            small = min(p[1] - p[0], b - a) / n < 0.13
            if (
                (small
                and abs(x - y) < 0.35 * max(x, y, 0.1))
                or (small and solid < 0.8 and min(x, y) > 0.4 * max(x, y))
            ):
                p[1] = b
                continue
        out.append([a, b])
    return out


def find(frames: npt.NDArray[np.uint8]) -> StageLayout:
    """The layout of a vertical stream from frames spread over it, (n, height, width, 3)."""
    n, h, w = frames.shape[:3]
    if n < 8 or w >= h:
        return FULL
    f = frames.astype(np.float32)
    g = f @ np.array([0.299, 0.587, 0.114], np.float32)
    lit = g.reshape(n, -1).mean(axis=1) > 14.0  # menus and loading screens tell little
    if lit.sum() >= 8:
        f, g = f[lit], g[lit]
    moves = (g.std(axis=0) > MOVES).astype(np.float64)
    rows = _areas(_borders(f, 1), h, moves.mean(axis=1))
    if len(rows) < 2:
        return FULL
    game = max(rows, key=lambda r: (r[1] - r[0]) * float(moves[r[0] : r[1]].mean()))
    cam: Rect | None = None
    best = 0.0
    for a, b in rows:
        if [a, b] == game or (b - a) / h < MIN_AREA:
            continue
        for x0, x1 in _areas(_borders(f[:, a:b], 2, 0.9), w, moves[a:b].mean(axis=0)):
            part = moves[a:b, x0:x1]
            share = float(part.mean())
            if (x1 - x0) / w < 0.25 or share < MIN_CAM or share * part.size <= best:
                continue
            best = share * part.size
            cam = (x0 / w, a / h, (x1 - x0) / w, (b - a) / h)
    face = _face(moves, cam) if cam else None
    return StageLayout((0.0, game[0] / h, 1.0, (game[1] - game[0]) / h), cam, face)


def _face(moves: npt.NDArray[np.float64], cam: Rect) -> Rect:
    """The columns of the camera area that hold nearly all of its movement, not too narrow."""
    h, w = moves.shape
    a, b = round(cam[1] * h), round((cam[1] + cam[3]) * h)
    x0, x1 = round(cam[0] * w), round((cam[0] + cam[2]) * w)
    life = moves[a:b, x0:x1].sum(axis=0)
    if len(life):  # a goal counter that ticks up moves a little; the streamer moves a lot
        life = np.where(life < 0.3 * np.percentile(life, 95), 0.0, life)
    mass = np.cumsum(life)
    if len(mass) < 4 or mass[-1] <= 0:
        return cam
    lo = float(np.searchsorted(mass, 0.03 * mass[-1])) - 0.02 * w
    hi = float(np.searchsorted(mass, 0.95 * mass[-1])) + 0.02 * w
    least = 1.05 * (b - a)  # as wide as it is tall, so a raised hand stays in
    if hi - lo < least:
        mid = (lo + hi) / 2
        lo, hi = mid - least / 2, mid + least / 2
    lo, hi = max(lo, 0.0), min(hi, float(len(mass)))
    return ((x0 + lo) / w, cam[1], (hi - lo) / w, cam[3])


def canvas(k: StageLayout) -> dict[str, Any]:
    """The clip-wide re-layout for a stream that isn't laid out the usual way: the game at its
    own size and the camera filling the rest, on the side it already is."""
    gx, gy, gw, gh = k.game
    if k.cam is None:
        return {"on": True, "layers": [{"src": list(k.game), "dst": [0.0, 0.0, 1.0, 1.0]}]}
    above = k.cam[1] < gy
    game = {"src": [gx, gy, gw, gh], "dst": [0.0, 1.0 - gh if above else 0.0, 1.0, gh]}
    side = k.face if k.beside is not None and k.face is not None else k.cam
    cam = {"src": list(side), "dst": [0.0, 0.0 if above else gh, 1.0, 1.0 - gh]}
    return {"on": True, "layers": [game, cam]}
