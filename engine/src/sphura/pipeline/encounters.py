"""Fights read from the picture, for any game: a fight is where the fight HUD (a boss bar,
a lock-on marker) is on screen. The HUD is learned from the stream itself: outlines that stay
put through the clearest combat (parry chains) and are absent from cutscenes. A cutscene, a
menu, a loading screen or a black fade has none of it, so none of them can be a fight."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from sphura.pipeline.events import GAME_ROWS_VERTICAL

FPS = 4.0  # frames per second the fight scan looks at
EDGE = 30.0  # gray-level step that makes an outline
GOOD_SHARE, BAD_SHARE = 0.35, 0.15  # outline persistence in combat / in cutscenes
STAYS, SHARED = 0.6, 0.3  # an outline through one moment; how much of it another shows too
MIN_PIXELS = 40  # fewer than this and no HUD was found
ON_FRAC = 0.5  # the HUD counts as on at this share of its usual strength
KEEP_FRAC = 0.25  # and stays on down to this share once a fight has begun
GAP_S = 3.0  # the HUD may blink off this long mid-fight
MIN_FIGHT_S = 8.0  # a shorter run is a flicker
PAD_S = 150.0  # decoded this far around a parry chain: fights are long

Curve = npt.NDArray[np.float32]
Edges = npt.NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class Fight:
    start_s: float  # the fight HUD appears
    end_s: float  # it goes: the boss fell, the player died or the fight was left
    cut: bool = False  # the scan window ended before the HUD did

    def to_dict(self) -> dict[str, Any]:
        return {"start_s": round(self.start_s, 2), "end_s": round(self.end_s, 2), "cut": self.cut}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Fight:
        return cls(float(d["start_s"]), float(d["end_s"]), bool(d.get("cut", False)))


def edge_maps(rgb: npt.NDArray[np.uint8], vertical: bool) -> Edges:
    """Outline mask per frame over the game part of the picture, (n, h, w)."""
    h = rgb.shape[1]
    if vertical:
        rgb = rgb[:, int(GAME_ROWS_VERTICAL[0] * h) : int(GAME_ROWS_VERTICAL[1] * h)]
    g = rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    gy = np.abs(np.diff(g, axis=1))[:, :, :-1]
    gx = np.abs(np.diff(g, axis=2))[:, :-1, :]
    return np.asarray(np.hypot(gx, gy) >= EDGE)


def learn(combat: Edges, cutscene: Edges | None) -> npt.NDArray[np.bool_] | None:
    """The fight HUD: outlines in most combat frames and in few cutscene frames."""
    if len(combat) < 8:
        return None
    mask = combat.mean(axis=0) >= GOOD_SHARE
    if cutscene is not None and len(cutscene) >= 8:
        mask &= cutscene.mean(axis=0) < BAD_SHARE
    return mask if int(mask.sum()) >= MIN_PIXELS else None


def together(moments: list[Edges], cutscene: Edges | None) -> Edges | None:
    """The frames of the moments that show one and the same HUD. Sparks in cutscenes pass for
    parries; when there are many, no outline stays put through all the "combat" any more."""
    calm = cutscene.mean(axis=0) if cutscene is not None and len(cutscene) >= 8 else None
    best: list[Edges] = []
    for m in moments:
        still = m.mean(axis=0) >= STAYS
        if calm is not None:
            still &= calm < BAD_SHARE
        if int(still.sum()) < MIN_PIXELS:
            continue
        same = [q for q in moments if float(presence(q, still).mean()) >= SHARED]
        if len(same) > len(best):
            best = same
    return np.concatenate(best) if len(best) >= 3 else None


def presence(edges: Edges, mask: npt.NDArray[np.bool_]) -> Curve:
    """Share of the HUD's outlines showing, per frame."""
    return np.asarray(edges[:, mask].mean(axis=1), np.float32)


def find(t0: float, score: Curve, base: float) -> list[Fight]:
    """Fights in one stretch starting at t0: runs where the HUD is on, blinks bridged."""
    strong = score >= ON_FRAC * base
    on = score >= KEEP_FRAC * base  # the HUD thins out as the boss weakens
    on = np.convolve(on, np.ones(3), "same") >= 2  # a one-frame blip is noise
    gap, n = int(GAP_S * FPS), len(on)
    out: list[Fight] = []
    i = 0
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = last = i
        while j < n and (on[j] or j - last <= gap):
            if on[j]:
                last = j
            j += 1
        if (last + 1 - i) / FPS >= MIN_FIGHT_S and strong[i : last + 1].any():
            out.append(Fight(t0 + i / FPS, t0 + (last + 1) / FPS, i == 0 or last + 1 >= n))
        i = j
    return out


def runs_on(score: Curve, base: float) -> tuple[float, float] | None:
    """First and last time (s) the HUD is on in a short stretch."""
    on = np.convolve(score >= KEEP_FRAC * base, np.ones(3), "same") >= 2
    at = np.flatnonzero(on)
    return (float(at[0]) / FPS, float(at[-1] + 1) / FPS) if len(at) else None


def chains(times: list[float], gap_s: float = 8.0, min_n: int = 3) -> list[list[float]]:
    """Runs of parries (or any hits) no further apart than gap_s, at least min_n long."""
    out: list[list[float]] = []
    run: list[float] = []
    for t in [*sorted(times), None]:
        if t is not None and (not run or t - run[-1] <= gap_s):
            run.append(t)
            continue
        if len(run) >= min_n:
            out.append(run)
        run = [t] if t is not None else []
    return out


def merge(fights: list[Fight]) -> list[Fight]:
    """The same fight seen in two overlapping stretches counts once."""
    out: list[Fight] = []
    for f in sorted(fights, key=lambda x: x.start_s):
        if out and f.start_s <= out[-1].end_s + GAP_S:
            p = out[-1]
            cut = p.cut if p.end_s >= f.end_s else f.cut
            out[-1] = Fight(min(p.start_s, f.start_s), max(p.end_s, f.end_s), cut)
            continue
        out.append(f)
    return out
