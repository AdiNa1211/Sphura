"""Finds the boss-defeated banner ("D E F E A T E D" over the boss's name, as Black Myth:
Wukong shows it) in a vertical stream, so a boss Short can end on the final blow and the banner.

The banner sits in the same place every time, so a template of its letters is matched there
on a high-passed picture, which ignores whatever scene is behind it."""

from __future__ import annotations

import base64
import zlib
from typing import Any, cast

import numpy as np
import numpy.typing as npt

Gray = npt.NDArray[np.float32]

FPS = 4.0
CROP = (1.0, 0.5625, 0.0, 0.0)  # width, height, x, y of the game square in a 9:16 stream
SIZE = 270  # the square is read at this many pixels a side
ROWS, COLS = (171, 185), (70, 200)  # where the word DEFEATED sits in that square
SHIFT = (5, 8)  # how far from there it may be found (rows, columns)
MIN_SCORE = 0.5
MIN_STD = 3.0  # a flat (black or washed out) picture is not a match
MIN_RUN_S = 0.5  # the banner stays up for a few seconds; a flicker is not it
BLUR = 5

_TEMPLATE = (
    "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"
)


def _box(g: Gray, k: int) -> Gray:
    """Mean over a k x k window (edges repeated)."""
    p = k // 2
    x = np.pad(g, [(0, 0)] * (g.ndim - 2) + [(p, p), (p, p)], mode="edge")
    c = np.cumsum(np.cumsum(x, axis=-2, dtype=np.float64), axis=-1, dtype=np.float64)
    c = np.pad(c, [(0, 0)] * (g.ndim - 2) + [(1, 0), (1, 0)])
    s = c[..., k:, k:] - c[..., :-k, k:] - c[..., k:, :-k] + c[..., :-k, :-k]
    return cast(Gray, (s / (k * k)).astype(np.float32))


def _bright(g: Gray) -> Gray:
    """Thin bright strokes (letters) over any background."""
    return cast(Gray, np.maximum(g - _box(g, BLUR), 0.0))


def _template() -> Gray:
    r0, r1 = ROWS
    c0, c1 = COLS
    raw = np.frombuffer(zlib.decompress(base64.b64decode(_TEMPLATE)), np.uint8)
    return raw.reshape(r1 - r0, c1 - c0).astype(np.float32)


_TPL: Gray | None = None


def scores(gray: npt.NDArray[Any]) -> npt.NDArray[np.float32]:
    """Per frame, how well the banner's letters match (-1..1); gray is (n, SIZE, SIZE)."""
    global _TPL
    if _TPL is None:
        t = _bright(_template())
        _TPL = (t - t.mean()) / (t.std() + 1e-6)
    tpl = _TPL
    th, tw = tpl.shape
    r0, c0 = ROWS[0], COLS[0]
    dy, dx = SHIFT
    out = np.zeros(len(gray), np.float32)
    for i, frame in enumerate(gray.astype(np.float32)):
        area = _bright(frame)[r0 - dy : r0 + th + dy, c0 - dx : c0 + tw + dx]
        win = np.lib.stride_tricks.sliding_window_view(area, (th, tw)).reshape(-1, th * tw)
        sd = win.std(axis=1)
        z = (win - win.mean(axis=1, keepdims=True)) / np.maximum(sd, 1e-6)[:, None]
        r = z @ tpl.reshape(-1) / (th * tw)
        r[sd < MIN_STD * 0.25] = 0.0
        out[i] = float(r.max())
    return out


def runs(t0: float, s: npt.NDArray[np.float32], fps: float = FPS) -> list[tuple[float, float]]:
    """(first, last) time of each stretch where the banner shows."""
    hit = s >= MIN_SCORE
    out: list[tuple[float, float]] = []
    i = 0
    while i < len(hit):
        if not hit[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(hit) and hit[j + 1]:
            j += 1
        if (j - i + 1) / fps >= MIN_RUN_S:
            out.append((t0 + i / fps, t0 + j / fps))
        i = j + 1
    return out
