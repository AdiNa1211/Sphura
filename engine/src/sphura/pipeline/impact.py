"""The instants that hit: where a blow lands, read from the picture at the speed of the action.

A blow is a burst: many pixels change at once and light jumps. The analysis signals see twice a
second, which is far too coarse to cut on, so a few seconds are read again closely."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

FPS = 15.0
SIZE = (108, 116)  # width, height the game area is read at
APART_S = 0.45  # two hits closer than this are one

Curve = npt.NDArray[np.float32]


@dataclass(frozen=True, slots=True)
class Hit:
    t_s: float
    power: float  # against the stretch's usual movement: 1 = ordinary, 4 = a big blow


@dataclass(slots=True)
class Look:
    """One stretch read closely."""

    t0: float
    motion: Curve  # share of the picture that changed, per frame
    light: Curve  # mean brightness, 0-1
    cut: npt.NDArray[np.bool_]  # the picture jumped: a camera change, not a blow
    sig: npt.NDArray[np.float32]  # coarse colours per frame, to tell pictures apart

    def at(self, t: float) -> int:
        return min(max(round((t - self.t0) * FPS), 0), len(self.motion) - 1)


def look(t0: float, rgb: npt.NDArray[np.uint8]) -> Look | None:
    if len(rgb) < 6:
        return None
    f = rgb.astype(np.float32) / 255
    g = f @ np.array([0.299, 0.587, 0.114], np.float32)
    d = np.abs(np.diff(g, axis=0))
    motion = np.r_[0.0, d.mean(axis=(1, 2))].astype(np.float32)
    light = g.mean(axis=(1, 2))
    n, h, w = g.shape
    cells = f[:, : h - h % 4, : w - w % 4].reshape(n, 4, h // 4, 4, w // 4, 3).mean(axis=(2, 4))
    sig = cells.reshape(n, -1)
    jump = np.r_[0.0, np.abs(np.diff(sig, axis=0)).mean(axis=1)]
    usual = float(np.median(jump)) + 1e-4
    near = np.minimum(np.r_[jump[0], jump[:-1]], np.r_[jump[1:], jump[-1]])
    back = np.r_[np.abs(sig[2:] - sig[:-2]).mean(axis=1), 0.0, 0.0]  # a flash comes back, a cut not
    cut = (jump > 0.06) & (jump > 4 * usual) & (jump > 2.2 * near) & (np.r_[0.0, back[:-1]] > 0.055)
    return Look(t0, motion, light.astype(np.float32), cut, sig.astype(np.float32))


def hits(k: Look, a: float | None = None, b: float | None = None) -> list[Hit]:
    """The blows between a and b, strongest first."""
    m = k.motion.copy()
    m[k.cut] = 0
    up = np.r_[0.0, np.maximum(np.diff(k.light), 0)]
    s = m / (float(np.median(m)) + 1e-4) + 40 * up
    s = np.convolve(s, [0.25, 0.5, 0.25], "same")
    i0 = k.at(a) if a is not None else 0
    i1 = k.at(b) + 1 if b is not None else len(s)
    out: list[Hit] = []
    for i in sorted(range(i0, i1), key=lambda i: -s[i]):
        t = k.t0 + i / FPS
        if s[i] < 1.4:
            break
        if all(abs(t - h.t_s) >= APART_S for h in out):
            out.append(Hit(round(t, 3), round(float(s[i]), 2)))
    return out


def blacks_out(k: Look, t: float) -> bool:
    """The picture goes black around t: a cut between scenes, which looks like a blow."""
    near = k.light[k.at(t - 0.6) : k.at(t + 0.7) + 1]
    return bool(near.min() < max(0.012, 0.15 * float(np.median(k.light))))


def alike(x: npt.NDArray[np.float32], y: npt.NDArray[np.float32]) -> float:
    """How alike two pictures are, 0-1."""
    return float(max(0.0, 1.0 - 4.0 * np.abs(x - y).mean()))
