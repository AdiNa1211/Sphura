"""Game events read from the picture: the player's death and a boss kill.

A death screen is the same sort of thing in most games: the picture holds a strong red
tint for a few seconds, then goes black on a retry menu, then the fight comes back. Works on
numbers per frame, taken from the part of the picture that shows the game. A kill is read
from the boss health bar (a gold strip near the top of the game picture, vertical streams
only): it drains, then goes away with no death screen.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

FPS = 8.0  # frames per second the detector looks at (a parry's sparks last a fraction of a second)
# The part of the frame that is the game: a vertical stream has a header above it and the
# camera below it (same split the cover banner uses); a landscape video is all game.
GAME_ROWS_VERTICAL = (0.14, 0.62)
RED_MIN = 0.02  # red share of the picture that counts as the death tint
RED_FRAC = 0.8  # ... while the picture is darker than usual
DARK_MAX = 0.05  # black screen: mean luma
DARK_FRAC = 0.35  # ... and well under the usual brightness
MIN_RED_S, MIN_DARK_S = 1.5, 1.5
BAR_ROWS = (0.125, 0.14)  # where the boss bar sits, as a share of a vertical frame's height
BAR_ON = 0.02  # gold share of that strip that means a boss bar is showing
BAR_MIN_S = 6.0  # a bar shorter than this is a flicker
BAR_GAP_S = 1.5  # the bar may blink off this long mid-fight
KILL_DRAIN = 0.6  # the bar's level at the end is under this share of its fullest
BAR_EMPTY = 0.004  # a sliver of health still reads above this: the bar is at zero below it
EMPTY_HOLD_S, EMPTY_SEEK_S = 0.75, 20.0  # zero this long means gone; looked for this far on
BAR_LEFT_TOL = 0.025  # a bar frame's gold starts this close to the bar's left end
BAR_DENSE = 0.5  # share of a bar run's frames that show it: a cutscene's gold flickers less
PHASE_GAP_S = 45.0  # a bar back this soon after it went, with no death, is the boss's next phase
DEATH_NEAR_S = (8.0, 15.0)  # a death this long before / after the bar goes means a loss
PARRY_MIN = 0.009  # sparks + red burst share at the peak; an interrupted blow reads lower
PARRY_ROWS = (0.1, 0.8)  # landscape: where in the frame the fight is
PARRY_MERGE_S = 0.8  # one parry shows two bursts a moment apart
LINK_S = 4.0  # the black screen starts within this long after the red one ends

Curve = npt.NDArray[np.float32]


@dataclass(frozen=True, slots=True)
class Death:
    start_s: float  # when the death effect begins: the last second of the fight is just before
    end_s: float  # when the picture is back from the black screen
    screen_s: float  # how long the red and black screens lasted
    source: str = "screen"  # screen: red then black | dark: black only | reset: any dim and back

    def to_dict(self) -> dict[str, Any]:
        return {"start_s": round(self.start_s, 2), "end_s": round(self.end_s, 2),
                "screen_s": round(self.screen_s, 2), "source": self.source}  # fmt: skip

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Death:
        return cls(float(d["start_s"]), float(d["end_s"]), float(d["screen_s"]),
                   str(d.get("source", "screen")))  # fmt: skip


@dataclass(frozen=True, slots=True)
class Parry:
    t_s: float  # the sparks of the parry

    def to_dict(self) -> dict[str, Any]:
        return {"t_s": round(self.t_s, 2)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Parry:
        return cls(float(d["t_s"]))


@dataclass(frozen=True, slots=True)
class Kill:
    start_s: float  # the boss bar first showed
    end_s: float  # the bar went away with no death: the boss fell here

    def to_dict(self) -> dict[str, Any]:
        return {"start_s": round(self.start_s, 2), "end_s": round(self.end_s, 2)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Kill:
        return cls(float(d["start_s"]), float(d["end_s"]))


def _bar_mask(strip: npt.NDArray[np.int16], colour: str) -> npt.NDArray[np.bool_]:
    """Pixels of the boss bar's colour. Games draw it gold, red, white or green; the scan
    tries the others only where the AI judge saw a boss and no gold bar explains it."""
    r, g, b = strip[..., 0], strip[..., 1], strip[..., 2]
    if colour == "red":
        return (r > 150) & (g < 70) & (b < 70)
    if colour == "white":
        return (r > 200) & (g > 200) & (b > 200) & (np.abs(r - b) < 35)
    if colour == "green":
        return (g > 150) & (r < 110) & (b < 110)
    return (r > 150) & (g > 100) & (b < 90)


def bar_level(rgb: npt.NDArray[np.uint8], vertical: bool, colour: str = "gold") -> Curve:
    """Share of the boss-bar strip in the bar's colour per frame; zeros when the layout has
    no known strip."""
    n = rgb.shape[0]
    if not vertical:
        return np.zeros(n, np.float32)
    h = rgb.shape[1]
    strip = rgb[:, int(BAR_ROWS[0] * h) : int(BAR_ROWS[1] * h) + 1].astype(np.int16)
    return _bar_mask(strip, colour).mean(axis=(1, 2)).astype(np.float32)


def bar_left(rgb: npt.NDArray[np.uint8], vertical: bool, colour: str = "gold") -> Curve:
    """Left end of the gold in the boss-bar strip per frame, as a share of the width (-1: no
    gold). A real health bar always fills from the same left end; a cutscene's gold doesn't."""
    n = rgb.shape[0]
    if not vertical:
        return np.full(n, -1.0, np.float32)
    h, w = rgb.shape[1], rgb.shape[2]
    strip = rgb[:, int(BAR_ROWS[0] * h) : int(BAR_ROWS[1] * h) + 1].astype(np.int16)
    gold = _bar_mask(strip, colour).any(axis=1)
    first = np.argmax(gold, axis=1).astype(np.float32) / w
    return np.where(gold.any(axis=1), first, -1.0).astype(np.float32)


def anchored(bar: Curve, left: Curve | None) -> Curve:
    """The bar curve with frames whose gold doesn't start at the bar's left end set to 0. The
    left end is the most common one among the frames showing gold."""
    if left is None or len(left) != len(bar):
        return bar
    seen = left[(bar >= BAR_ON) & (left >= 0)]
    if seen.size == 0:
        return bar
    vals, counts = np.unique(np.round(seen, 2), return_counts=True)
    anchor = float(vals[int(np.argmax(counts))])
    return np.where(np.abs(left - anchor) <= BAR_LEFT_TOL, bar, 0.0).astype(np.float32)


# Landscape boss bars (Phantom Blade Zero): the white health bar is too thin for the small
# decode, so a strip around it is decoded on its own. Fractions of the frame, then the size.
STRIP_CROP = (0.34, 0.05, 0.33, 0.065)  # width, height, x, y
STRIP_SIZE = (272, 40)
STRIP_ROWS, STRIP_X0, STRIP_FULL = (12, 16), 22, 232  # the bar's rows, left end, full length
STRIP_MIN_PEAK = 0.3  # a boss bar starts (nearly) full


def strip_level(rgb: npt.NDArray[np.uint8]) -> Curve:
    """Health left on a landscape boss bar per frame: the white run from the bar's fixed left
    end, as a share of a full bar."""
    f = rgb[:, STRIP_ROWS[0] : STRIP_ROWS[1]].astype(np.int16)
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    white = ((r > 165) & (g > 165) & (b > 165) & (np.abs(r - b) < 45)).mean(axis=1) > 0.5
    run = np.cumprod(white[:, STRIP_X0:].astype(np.uint8), axis=1).sum(axis=1)
    return np.minimum(run / STRIP_FULL, 1.0).astype(np.float32)


def frame_stats(rgb: npt.NDArray[np.uint8], vertical: bool) -> tuple[Curve, Curve]:
    """(mean luma, red share) per frame, 0..1, over the game part of the picture."""
    h = rgb.shape[1]
    if vertical:
        rgb = rgb[:, int(GAME_ROWS_VERTICAL[0] * h) : int(GAME_ROWS_VERTICAL[1] * h)]
    f = rgb.astype(np.float32)
    luma = (f @ np.array([0.299, 0.587, 0.114], np.float32)).mean(axis=(1, 2)) / 255
    red = np.clip(f[..., 0] - (f[..., 1] + f[..., 2]) / 2, 0, None).mean(axis=(1, 2)) / 255
    return luma.astype(np.float32), red.astype(np.float32)


SIG_GRID = 4  # brightness grid per frame: tells "the same place again" from "elsewhere"


def frame_sig(rgb: npt.NDArray[np.uint8], vertical: bool) -> npt.NDArray[np.float32]:
    """Coarse brightness grid per frame over the game part of the picture, (n, 16)."""
    n, h, w = rgb.shape[:3]
    if vertical:
        rgb = rgb[:, int(GAME_ROWS_VERTICAL[0] * h) : int(GAME_ROWS_VERTICAL[1] * h)]
        h = rgb.shape[1]
    g = SIG_GRID
    luma = (rgb[:, : h - h % g, : w - w % g].astype(np.float32) @ [0.299, 0.587, 0.114]) / 255
    cells = luma.reshape(n, g, luma.shape[1] // g, g, luma.shape[2] // g).mean(axis=(2, 4))
    return cells.reshape(n, g * g).astype(np.float32)


def _episodes(mask: npt.NDArray[np.bool_], min_s: float) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    i, n = 0, len(mask)
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        if (j - i) / FPS >= min_s:
            out.append((i, j))
        i = j
    return out


def detect_deaths(t0: float, luma: Curve, red: Curve, dark_only: bool = False) -> list[Death]:
    """Deaths in one stretch of footage starting at t0 seconds. A death is a red tint
    followed by a black screen. With dark_only, a long black screen alone also counts (for
    games whose death screen isn't red); the caller says when that is safe."""
    if len(luma) < 4:
        return []
    base = float(np.median(luma))
    if base < 0.04:  # the stretch is mostly dark: nothing to compare against
        return []
    red_eps = _episodes((red >= RED_MIN) & (luma <= RED_FRAC * base), MIN_RED_S)
    dark_eps = _episodes(luma <= min(DARK_MAX, DARK_FRAC * base), MIN_DARK_S)
    found: list[Death] = []
    used: set[int] = set()
    for a, b in red_eps:
        for k, (c, d) in enumerate(dark_eps):
            if k not in used and b - 1 <= c <= b + LINK_S * FPS:
                used.add(k)
                found.append(Death(t0 + a / FPS, t0 + d / FPS, (d - a) / FPS))
                break
    if dark_only:
        for k, (c, d) in enumerate(dark_eps):
            if k not in used and (d - c) / FPS >= 3.0:
                found.append(Death(t0 + c / FPS, t0 + d / FPS, (d - c) / FPS, "dark"))
    return sorted(found, key=lambda x: x.start_s)


RESET_DIM = 0.3  # a dimmed screen: under this share of the brightness just before
RESET_S = (1.5, 10.0)  # how long it lasts: a blink is shorter, a loading screen longer
RESET_SAME = 0.7  # the picture after matches the one before this well: the fight again
RESET_LOOK_S = 2.0  # compared over this long before the dim and after it


def detect_resets(t0: float, luma: Curve, sig: npt.NDArray[np.float32], dies: bool) -> list[Death]:
    """A death or retry in a game whose death screen isn't red and black: the picture dims
    for a few seconds and comes back. In a stretch where the judge saw the player die any
    such dim counts; otherwise only one that returns to the same place (a retry), which a
    cutscene fade or a loading screen does not."""
    n, look = len(luma), int(RESET_LOOK_S * FPS)
    if n < 2 * look + 4 or sig.shape[0] != n:
        return []
    out: list[Death] = []
    i = look
    while i < n - look:
        base = float(np.median(luma[i - look : i]))
        if base < 0.06 or luma[i] > RESET_DIM * base:
            i += 1
            continue
        j = i
        while j < n and luma[j] <= max(RESET_DIM * base, 0.02) * 1.5:
            j += 1
        span_s = (j - i) / FPS
        if RESET_S[0] <= span_s <= RESET_S[1] and j + look <= n:
            before, after = sig[i - look : i].mean(axis=0), sig[j : j + look].mean(axis=0)
            a, b = before - before.mean(), after - after.mean()
            denom = float(np.linalg.norm(a) * np.linalg.norm(b))
            same = float(a @ b) / denom if denom > 1e-6 else 0.0
            if float(np.median(luma[j : j + look])) >= 0.6 * base and (dies or same >= RESET_SAME):
                out.append(Death(t0 + i / FPS, t0 + j / FPS, span_s, "reset"))
        i = max(j, i + 1)
    return out


def merge(deaths: list[Death], gap_s: float = 3.0) -> list[Death]:
    """The same death seen in two overlapping stretches: keep one."""
    out: list[Death] = []
    for d in sorted(deaths, key=lambda x: x.start_s):
        if out and d.start_s - out[-1].start_s < gap_s:
            if d.screen_s > out[-1].screen_s:
                out[-1] = d
            continue
        out.append(d)
    return out


def detect_kills(
    t0: float, bar: Curve, deaths: list[Death], min_peak: float = 0.0, left: Curve | None = None
) -> list[Kill]:
    """Boss kills in one stretch: the bar showed for a while, had drained by the time it went
    away, and no death came near. Bars cut off by either end of the stretch are skipped.
    `left` (bar_left) drops gold that isn't the bar, such as a cutscene's."""
    bar = anchored(bar, left)
    on = bar >= BAR_ON
    gap = int(BAR_GAP_S * FPS)
    i, n = 0, len(on)
    runs: list[tuple[int, int]] = []
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = last = i
        while j < n and (on[j] or j - last <= gap):
            if on[j]:
                last = j
            j += 1
        runs.append((i, last + 1))
        i = j
    # Flicker (gold in a cutscene, a menu) is short or patchy: never a phase of the fight
    runs = [(a, b) for a, b in runs
            if (b - a) / FPS >= BAR_MIN_S and float(np.mean(on[a:b])) >= BAR_DENSE]  # fmt: skip
    # A boss with phases: the bar goes (cutscene, transformation) and returns full. One fight,
    # so the kill is the end of the last phase.
    merged: list[tuple[int, int]] = []
    for a, b in runs:
        if merged:
            pa, pb = merged[-1]
            lo, hi = t0 + pb / FPS, t0 + a / FPS
            if hi - lo <= PHASE_GAP_S and not any(lo <= d.start_s <= hi for d in deaths):
                merged[-1] = (pa, b)
                continue
        merged.append((a, b))
    out: list[Kill] = []
    for a, b in merged:
        if b >= n - 2 * int(FPS) or (b - a) / FPS < BAR_MIN_S:
            continue
        tail = float(np.mean(bar[max(a, b - int(10 * FPS)) : b]))  # the last phase's end
        peak = float(np.max(bar[a:b]))
        if peak < min_peak or tail > KILL_DRAIN * peak:
            continue
        end = t0 + _empty_at(bar, b) / FPS
        if any(end - DEATH_NEAR_S[0] <= d.start_s <= end + DEATH_NEAR_S[1] for d in deaths):
            continue
        out.append(Kill(t0 + a / FPS, end))
    return out


def _empty_at(bar: Curve, b: int) -> int:
    """Frame the bar really hits zero, from where it stopped reading as a bar: a boss on its
    last sliver of health still has a few gold pixels, so the fight goes on until those go."""
    hold, last = int(EMPTY_HOLD_S * FPS), b
    for j in range(b, min(len(bar), b + int(EMPTY_SEEK_S * FPS))):
        if bar[j] > BAR_EMPTY:
            last = j + 1
        elif j - last >= hold:
            break
    return last


def merge_kills(kills: list[Kill], deaths: list[Death]) -> list[Kill]:
    """One fight across scan stretches: a "kill" whose bar comes back within PHASE_GAP_S with
    no death between was a phase change (transformation, cutscene), so the fight ends with
    the next one. Overlapping finds of the same kill count once."""
    out: list[Kill] = []
    for k in sorted(kills, key=lambda x: x.start_s):
        if out:
            prev = out[-1]
            between = any(prev.end_s - DEATH_NEAR_S[0] <= d.start_s <= k.start_s for d in deaths)
            if k.start_s <= prev.end_s or (k.start_s - prev.end_s <= PHASE_GAP_S and not between):
                out[-1] = Kill(prev.start_s, max(prev.end_s, k.end_s))
                continue
        out.append(k)
    return out


def burst_level(rgb: npt.NDArray[np.uint8], vertical: bool) -> Curve:
    """Share of orange-spark and saturated-red pixels per frame, over the fight."""
    h = rgb.shape[1]
    lo, hi = GAME_ROWS_VERTICAL if vertical else PARRY_ROWS
    f = rgb[:, int(lo * h) : int(hi * h)].astype(np.int16)
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    spark = (r > 200) & (g > 90) & (g < 200) & (b < 110)
    red = (r > 170) & (g < 70) & (b < 70)
    return (spark.mean(axis=(1, 2)) + red.mean(axis=(1, 2))).astype(np.float32)


def detect_parries(t0: float, burst: Curve) -> list[Parry]:
    """Parries in one stretch: a spark burst strong enough to be one (a plain block or an
    interrupted blow sparks too, but less). Bursts under 0.8 s apart count once."""
    out: list[Parry] = []
    for i in np.flatnonzero(burst >= PARRY_MIN):
        t = t0 + float(i) / FPS
        if out and t - out[-1].t_s < PARRY_MERGE_S:
            continue
        out.append(Parry(t))
    return out
