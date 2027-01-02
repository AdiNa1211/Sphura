"""Every try at every boss in a recording, for any game with a boss health bar.

The bar is found from the picture alone: a lit strip that always starts at the same place, sits in
the middle of the screen, comes and goes, and gets shorter. The name written beside it tells
which boss it is: tries that show the same letters belong together, before anyone reads them."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

import numpy as np
import numpy.typing as npt

Gray = npt.NDArray[np.uint8]
Curve = npt.NDArray[np.float32]
Band = tuple[int, int, int, int]  # rows and columns of a bar in the strip

FIND_W = 480  # the frames the bar is looked for in are this wide
READ_W = 720  # the strip around it is read at this width
STEP, REACH, LIT = 30, 10, 140  # a bar against what is above or below it; how far; how bright
SHORTEST = 0.2  # of the width: shorter runs are not counted while looking for the bar
CENTRED, DRAINS, ALWAYS = 0.045, 0.1, 0.75  # off centre at most; length it loses; on screen at most
SEEN = 12  # frames that must show it
MARGIN = 0.075  # of the game's height, read above and below the bar for the name
BLINK_S, HIDDEN_S, HEALED = 13.0, 60.0, 0.04  # the bar may go for this long within one try
PHASE_S, EMPTIED = 240.0, 0.2  # a next phase starts this soon after the bar was this low
FEW = 0.25  # of the frames that show the bar: fewer certain ones ask for the softer test
NAME_S = 20.0  # a name seen for less, right beside another one's, is a misreading
SHORT_S = 4.0  # a bar seen for less is not a try
SURE = 2  # frames of a try that show the bar beyond doubt
DIM = 115  # the darkest a bar's fill gets
FLAT = 28.0  # gray levels the bar's fill varies by at most
TOGETHER_S = 8.0  # frames this close vote on the name
WIGGLE = 12  # columns its left end may be off
SAME_NAME = 0.62  # how alike two names' letters are when they are one name
ALIKE = 0.85  # looks at one name that are nearly the same picture
SHOWN, SAME_MARK = 0.42, 0.55  # a frame shows a name; two names are one


@dataclass(frozen=True, slots=True)
class Place:
    """Where a boss bar sits, as shares of the game area."""

    y: float
    x0: float
    x1: float
    frames: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"y": self.y, "x0": self.x0, "x1": self.x1, "frames": self.frames}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Place:
        return cls(float(d["y"]), float(d["x0"]), float(d["x1"]), int(d.get("frames", 0)))


@dataclass(slots=True)
class Try:
    """One fight, from the bar's first frame to its last."""

    start_s: float
    end_s: float
    low: float  # the least health the boss had
    last: float  # its health when the bar went
    group: int = -1  # tries with the same number show the same name
    name: str = ""
    frames: list[int] = field(default_factory=list)  # of the strip, for reading the name
    look: Gray | None = None  # the strip with the name, averaged over this try

    def to_dict(self) -> dict[str, Any]:
        return {"start_s": round(self.start_s, 2), "end_s": round(self.end_s, 2),
                "low": round(self.low, 3), "last": round(self.last, 3),
                "group": self.group, "name": self.name}  # fmt: skip

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Try:
        return cls(float(d["start_s"]), float(d["end_s"]), float(d["low"]), float(d["last"]),
                   int(d["group"]), str(d.get("name") or ""))  # fmt: skip


def _runs(g: Gray) -> npt.NDArray[np.int64]:
    """(frame, row, first column, length) of every lit run with a hard left end."""
    x = g.astype(np.int16)
    w, need = x.shape[2], int(x.shape[2] * SHORTEST)
    beside = np.minimum(np.roll(x, REACH, 1), np.roll(x, -REACH, 1))
    lit = (x > LIT) & (x - beside > STEP)
    lit[:, :4] = lit[:, -4:] = False
    total = np.cumsum(lit, axis=2, dtype=np.int16)
    start = np.zeros_like(lit)
    start[:, :, : w - need] = total[:, :, need:] - total[:, :, : w - need] >= need * 0.97
    start &= lit
    for k in (1, 2, 3):
        start[:, :, k:] &= ~lit[:, :, : w - k]
    out = []
    for f, y, a in zip(*np.nonzero(start), strict=True):
        row = lit[f, y, a:]
        gone = np.flatnonzero(~(row[:-1] | row[1:]))
        out.append((f, y, a, int(gone[0]) if len(gone) else len(row)))
    return np.array(out, np.int64).reshape(-1, 4)


class Finder:
    """Looks for the boss bar in frames fed one batch after another."""

    def __init__(self) -> None:
        self._n, self._h = 0, 0
        self._found: list[npt.NDArray[np.int64]] = []

    def feed(self, frames: Gray) -> None:
        r = _runs(frames)
        r[:, 0] += self._n
        self._found.append(r)
        self._n += len(frames)
        self._h = frames.shape[1]

    def places(self) -> list[Place]:
        """The bar, and a smaller second one when lesser bosses have their own."""
        r = np.concatenate(self._found) if self._found else np.zeros((0, 4), np.int64)
        if not len(r):
            return []
        votes = np.zeros((self._h, FIND_W))
        once = np.unique(r[:, 0] * 10**7 + r[:, 1] // 2 * 10**4 + r[:, 2] // 3)
        np.add.at(votes, (once % 10**7 // 10**4 * 2, once % 10**4 * 3), 1)
        votes[:, :-3] += votes[:, 3:].copy()
        votes[:-2] += votes[2:].copy()
        votes[:, :9] = 0
        good: list[Place] = []
        for _ in range(16):
            y, x = np.unravel_index(int(votes.argmax()), votes.shape)
            if votes[y, x] < SEEN:
                break
            votes[max(0, y - 8) : y + 9, max(0, x - 12) : x + 13] = 0
            near = (abs(r[:, 1] - y) <= 3) & (abs(r[:, 2] - x) <= 5)
            shown = np.unique(r[near, 0])
            if len(shown) < SEEN or len(shown) > ALWAYS * self._n:
                continue
            few, full = np.percentile(r[near, 3], [10, 96]) / FIND_W
            a = float(np.median(r[near, 2])) / FIND_W
            if abs(a + full / 2 - 0.5) > CENTRED or full - few < DRAINS:
                continue
            row = float(np.median(r[near, 1])) / self._h
            good.append(Place(round(row, 4), round(a, 4), round(a + float(full), 4), len(shown)))
        if not good:
            return []
        first = max(good, key=lambda p: p.frames * (p.x1 - p.x0))
        # A lesser boss's bar sits in the same row, only shorter
        less = [
            p for p in good
            if p is not first and abs(p.y - first.y) < 0.03 and p.x0 > first.x0 + 0.03
        ]  # fmt: skip
        return [first, *less[:1]]


def window(places: list[Place]) -> tuple[float, float]:
    """The rows to read around the bar: top and height, as shares of the game area."""
    top = max(0.0, min(p.y for p in places) - MARGIN)
    return top, min(1.0, max(p.y for p in places) + MARGIN) - top


def _band(strip: Gray, p: Place, top: float, height: float) -> tuple[int, int, int, int]:
    """The bar's own rows and columns in the strip. Of two bars on top of each other (health and
    stamina) the thicker one is the health, or the upper one."""
    n, h, w = strip.shape
    mid, a, b = round((p.y - top) / height * h), round(p.x0 * w), round(p.x1 * w)
    g = strip[:: max(1, n // 2500), :, max(0, a - 12) : a + (b - a) // 4].astype(np.int16)
    off = a - max(0, a - 12)
    lit = np.median(g[:, :, off + 4 :], axis=2)
    before = np.median(g[:, :, : max(off - 3, 1)], axis=2)
    on = ((lit > LIT) & (lit - before > STEP)).sum(axis=0)
    rows = range(max(0, mid - 12), min(h, mid + 13))
    need = 0.6 * max(int(on[r]) for r in rows)
    bands: list[list[int]] = []
    for r in rows:
        if on[r] < max(need, 1):
            continue
        if bands and bands[-1][-1] == r - 1:
            bands[-1].append(r)
        else:
            bands.append([r])
    best = max(bands, key=lambda x: len(x) + 0.5 * (x is bands[0]), default=[mid])
    return best[0], best[-1] + 1, a, b


def health(strip: Gray, band: Band, soft: bool = False) -> tuple[Curve, npt.NDArray[np.bool_]]:
    """Health left per frame, 0-1, NaN where this bar isn't on screen; and where it is beyond
    doubt: a flat strip with a straight edge above and below, which scenery never shows.
    soft: for games that draw it dimmer, with a glow over one of its edges."""
    n, h, w = strip.shape
    y0, y1, a, b = band
    left, right = max(0, a - WIGGLE - 6), min(w, b + WIGGLE)
    out = np.full(n, np.nan, np.float32)
    sure = np.zeros(n, bool)
    cols = np.arange(right - left)[None]
    for k in range(0, n, 512):
        g = strip[k : k + 512, :, left:right].astype(np.float32)
        bar = np.median(g[:, y0:y1], axis=1)
        rise = bar[:, 5 : 2 * WIGGLE + 10] - bar[:, : 2 * WIGGLE + 5]
        x0 = rise.argmax(axis=1) + 3  # its left end; some games make it wider for some bosses
        full = b - a + 2 * (a - left - x0)
        at = np.minimum(x0[:, None] + np.arange(2, 11), bar.shape[1] - 1)
        lead = np.median(np.take_along_axis(bar, at, axis=1), axis=1)
        dark = (bar < np.maximum(lead * 0.7, 85 if soft else 105)[:, None]) & (
            cols > (x0 + 3)[:, None]
        )
        both = dark[:, :-1] & dark[:, 1:]
        end = np.where(both.any(axis=1), both.argmax(axis=1), bar.shape[1])
        long = np.minimum(end - x0, full)
        inside = (cols >= (x0 + 2)[:, None]) & (cols < np.maximum(x0 + long - 2, x0 + 8)[:, None])
        size = np.maximum(inside.sum(axis=1), 1)
        mean = (bar * inside).sum(axis=1) / size
        flat = np.sqrt((((bar - mean[:, None]) ** 2) * inside).sum(axis=1) / size) < (
            FLAT if soft else 22
        )
        good = (lead > (DIM if soft else LIT)) & (rise.max(axis=1) > 18) & flat
        weak, strong = np.ones(len(g), np.float32), np.zeros(len(g), np.float32)
        for r0, r1 in ((y0 - 7, y0 - 1), (y1 + 1, y1 + 7)):
            r0, r1 = max(0, r0), min(h, r1)
            if r1 <= r0:
                continue
            near = g[:, r0:r1].min(axis=1)  # past the bar's own soft border
            along = ((bar - near > 10) & inside).sum(axis=1) / size
            weak, strong = np.minimum(weak, along), np.maximum(strong, along)
        good &= (weak > (0.4 if soft else 0.85)) & (strong > 0.85)
        out[k : k + 512] = np.where(good, long / np.maximum(full, 1), np.nan)
        sure[k : k + 512] = good & (long >= 0.12 * full)
    return out, sure


def seeds(times: Curve, sure: npt.NDArray[np.bool_]) -> list[list[int]]:
    """Stretches that show a bar beyond doubt, as frame numbers."""
    out: list[list[int]] = []
    for i in map(int, np.flatnonzero(sure)):
        if out and times[i] - times[out[-1][-1]] <= BLINK_S:
            out[-1].append(i)
        else:
            out.append([i])
    return [x for x in out if len(x) >= SURE]


def tries(times: Curve, who: npt.NDArray[np.int64], hp: Curve) -> list[Try]:
    """The fights, from which boss's name each frame shows (-1: none) and its health."""
    out: list[Try] = []
    for i in map(int, np.flatnonzero(who >= 0)):
        t, h, k = float(times[i]), float(hp[i]), int(who[i])
        q = next((q for q in reversed(out[-3:]) if q.group == k), None)
        if q is not None:
            gap = t - q.end_s
            known = not np.isnan(h)
            if gap <= BLINK_S or (gap < HIDDEN_S and known and h <= q.low + HEALED):
                q.end_s = t
                q.frames.append(i)
                q.last = h if known else q.last
                q.low = _low(hp[q.frames])
                continue
        out.append(Try(t, t, 1.0 if np.isnan(h) else h, 1.0 if np.isnan(h) else h, k, "", [i]))
    whole: list[Try] = []
    for q in out:  # a bar hidden for a while comes back where it was, a new try's is full
        p = whole[-1] if whole and whole[-1].group == q.group else None
        seen = hp[q.frames[:6]]
        seen = seen[~np.isnan(seen)]
        back = len(seen) > 0 and float(np.median(seen)) <= (p.low if p else 0) + 2 * HEALED
        if p is not None and q.start_s - p.end_s < HIDDEN_S and back:
            p.end_s, p.last = q.end_s, q.last
            p.frames += q.frames
            p.low = _low(hp[p.frames])
        else:
            whole.append(q)
    return [
        q for q in whole
        if q.end_s - q.start_s >= SHORT_S and int((~np.isnan(hp[q.frames])).sum()) >= SURE
    ]  # fmt: skip


def _low(hp: Curve) -> float:
    """The least health seen at least twice: a single dip is a flash over the bar."""
    least = np.sort(hp[~np.isnan(hp)])[:3]
    return float(least[len(least) // 2]) if len(least) else 1.0


def _raised(x: Curve) -> Curve:
    """What is brighter than its surroundings: letters, not the scene behind them."""
    return np.asarray(np.clip(x - _blur(x, 9), -60, 60), np.float32)


def _clear(img: Curve, own: Band) -> Curve:
    """Only what stands above or below the bar, between its two ends: the name. The ornament
    around a bar sits at its ends."""
    img[max(0, own[0] - 5) : own[1] + 7] = 0
    img[:, : own[2] + 3] = 0
    img[:, own[3] - 2 :] = 0
    return img


def overlay(strip: Gray, calm: npt.NDArray[np.int64]) -> npt.NDArray[np.bool_]:
    """What stands still while no boss is there: borders and the streamer's own graphics."""
    if len(calm) < 20:
        return np.zeros(strip.shape[1:], bool)
    some = strip[calm[:: max(1, len(calm) // 240)]]
    img = _raised(np.median(some, axis=0).astype(np.float32)[None])[0]
    return np.asarray(_blur((img > 3).astype(np.float32), 5) > 0.05)


def lettering(
    strip: Gray,
    frames: list[int],
    own: Band,
    fixed: npt.NDArray[np.bool_],
) -> Curve:
    """The name beside the bar without the game behind it: what stands still through a fight."""
    at = frames[:: max(1, len(frames) // 40)]
    img = _raised(np.median(strip[at], axis=0).astype(np.float32)[None])[0]
    return _clear(np.where(fixed, 0, np.clip(img - 6, 0, 60)).astype(np.float32), own)


def _blur(x: Curve, n: int) -> Curve:
    """Mean over n by n pixels of each picture (…, rows, columns)."""
    for axis in (-2, -1):
        x = np.moveaxis(x, axis, -1)
        edge = np.pad(x, [(0, 0)] * (x.ndim - 1) + [(n // 2 + 1, n // 2)], mode="edge")
        c = np.cumsum(edge, axis=-1, dtype=np.float32)
        x = np.moveaxis(np.asarray((c[..., n:] - c[..., :-n]) / n, np.float32), -1, axis)
    return np.asarray(x, np.float32)


def alike(a: Curve, b: Curve) -> float:
    """How well two letterings match, a pixel or two apart at most; 1 is the same name."""
    if a.shape != b.shape:
        return 0.0
    best = 0.0
    for dy in (-1, 0, 1):
        for dx in (-2, -1, 0, 1, 2):
            c = np.roll(b, (dy, dx), (0, 1))
            best = max(best, float((a * c).sum() / (np.linalg.norm(a) * np.linalg.norm(c) + 1e-6)))
    return best


def group(letters: list[Curve], same: float = SAME_NAME) -> list[int]:
    """One number per boss. Every try joins the group whose average it matches best."""
    means: list[Curve] = []
    size: list[int] = []
    out: list[int] = []
    for x in letters:
        s = [alike(m, x) for m in means]
        k = int(np.argmax(s)) if s else -1
        if k < 0 or s[k] < same:
            means.append(x.copy())
            size.append(1)
            out.append(len(means) - 1)
            continue
        size[k] += 1
        means[k] += (x - means[k]) / size[k]
        out.append(k)
    return out


@dataclass(slots=True)
class _Mark:
    """A name's letters and the pixels right around them, ready to be met again."""

    at: npt.NDArray[np.int64]
    want: Curve

    def met(self, x: Curve) -> Curve:
        """How well each (flattened) picture shows this name, -1 to 1."""
        g = x[:, self.at]
        g = g - g.mean(axis=1, keepdims=True)
        size = np.sqrt((g * g).sum(axis=1)) + 1e-3
        return np.asarray(g @ self.want / size, np.float32)


def _mark(m: Curve) -> _Mark | None:
    some = m[m > 0]
    if (some > 8).sum() < 60:
        return None
    on = m > max(8.0, float(np.percentile(some, 55)))
    at = np.flatnonzero(_blur(on.astype(np.float32), 5) > 0.01)
    want = m.reshape(-1)[at]
    want = want - want.mean()
    return _Mark(at, np.asarray(want / (np.linalg.norm(want) + 1e-6), np.float32))


def unite(means: list[Curve]) -> list[int]:
    """For each name, the first one that is the same name."""
    marks = [_mark(m) for m in means]
    out = list(range(len(means)))
    for i, a in enumerate(marks):
        for j in range(i):
            b = marks[j]
            if a is None or b is None or out[j] != j:
                continue
            one = float(a.met(means[j].reshape(1, -1))[0])
            two = float(b.met(means[i].reshape(1, -1))[0])
            if max(one, two) > SAME_MARK:
                out[i] = j
                break
    return out


def bare(letters: list[Curve]) -> list[Curve]:
    """The names on one bar without the ornament around it: what nearly every name shares. Looks
    that are clearly alike count once, so a boss met sixty times isn't taken for ornament."""
    if not letters:
        return []
    numbers = group(letters, ALIKE)
    kinds = [
        np.mean([x for x, n in zip(letters, numbers, strict=True) if n == k], axis=0)
        for k in range(max(numbers) + 1)
    ]
    if len(kinds) < 3:
        return letters
    on = np.stack(
        [_blur((np.asarray(k, np.float32) > 6).astype(np.float32), 3) > 0.2 for k in kinds]
    )
    shared = on.mean(axis=0) >= 0.75
    out = [np.where(shared, 0, x).astype(np.float32) for x in letters]
    return [o if (o > 8).sum() > 60 else x for o, x in zip(out, letters, strict=True)]


def follow(strip: Gray, means: list[Curve], times: Curve) -> npt.NDArray[np.int64]:
    """Which of these names each frame shows, -1 for none. Frames a few seconds apart decide
    together, so a flash over the letters can't turn one boss into another."""
    n, h, w = strip.shape
    score = np.zeros((n, len(means)), np.float32)
    marks = [_mark(m) for m in means]
    for k in range(0, n, 256):
        x = _raised(strip[k : k + 256].astype(np.float32)).reshape(-1, h * w)
        for i, mark in enumerate(marks):
            if mark is not None:
                score[k : k + len(x), i] = mark.met(x)
    here = score.max(axis=1, initial=0) > SHOWN
    out = np.full(n, -1, np.int64)
    for i in map(int, np.flatnonzero(here)):
        a, b = np.searchsorted(times, [times[i] - TOGETHER_S, times[i] + TOGETHER_S + 0.01])
        out[i] = int((score[a:b] * here[a:b, None]).sum(axis=0).argmax())
    return out


@dataclass(slots=True)
class Watched:
    """What a recording shows of its bosses, frame by frame."""

    tries: list[Try]
    times: Curve
    who: npt.NDArray[np.int64]
    hp: Curve

    def joined(self, same: dict[int, int]) -> list[Try]:
        """The tries when some groups turn out to be one boss (group -> group)."""
        who = self.who.copy()
        for a, b in same.items():
            who[self.who == a] = b
        return tries(self.times, who, self.hp)


def watch(times: Curve, strip: Gray, places: list[Place], top: float, height: float) -> Watched:
    """Every try in a recording, from the strip around its boss bar."""
    none = Watched([], times, np.full(len(times), -1, np.int64), np.full(len(times), np.nan))
    if not places or not len(strip):
        return none
    bands = [_band(strip, p, top, height) for p in places]
    thick = bands[0][1] - bands[0][0]
    bands = [b for i, b in enumerate(bands) if not i or b[1] - b[0] <= 2 * thick]
    read = [health(strip, b) for b in bands]
    if read[0][1].sum() < FEW * places[0].frames:
        read = [health(strip, b, True) for b in bands]
    shown = times[np.any([s for _, s in read], axis=0)]
    if not len(shown):
        return none
    after = np.searchsorted(shown, times)
    away = np.minimum(
        np.abs(times - shown[np.minimum(after, len(shown) - 1)]),
        np.abs(times - shown[np.maximum(after - 1, 0)]),
    )
    fixed = overlay(strip, np.flatnonzero(away > HIDDEN_S))
    looks: list[list[list[int]]] = []  # for each bar: stretches of frames that show one name
    for i, (_, sure) in enumerate(read):
        if i:  # a full bar passes for the shorter one inside it
            sure = sure & np.isnan(read[0][0])
        looks.append(seeds(times, sure))
    hp = read[0][0].copy()
    for h, _ in read[1:]:
        hp = np.where(np.isnan(hp), h, hp)
    who = none.who
    for again in (False, True):
        who = _identify(times, strip, bands, fixed, looks)
        if again:
            break
        # Now that the names are known they are met in many more frames: cleaner letters
        found = tries(times, who, hp)
        if not found:
            return none
        looks = [[] for _ in bands]
        for q in found:
            seen = [int((~np.isnan(h[q.frames])).sum()) for h, _ in read]
            looks[int(np.argmax(seen))].append(q.frames)
    out = tries(times, who, hp)
    for q in out:
        some = q.frames[:: max(1, len(q.frames) // 25)]
        q.look = np.median(strip[some], axis=0).astype(np.uint8)
    return Watched(out, times, who, hp)


def steady(times: Curve, who: npt.NDArray[np.int64]) -> npt.NDArray[np.int64]:
    """No boss changes its name for a few seconds and back: such a stretch belongs to the names
    around it, and a short one at the edge to its longer neighbour."""
    who = who.copy()
    at = np.flatnonzero(who >= 0)
    while True:
        parts: list[list[int]] = []  # first and last place in `at` of one name in a row
        for k, i in enumerate(at):
            if parts and who[at[parts[-1][1]]] == who[i] and (
                times[i] - times[at[parts[-1][1]]] <= HIDDEN_S
            ):  # fmt: skip
                parts[-1][1] = k
            else:
                parts.append([k, k])
        change: tuple[int, int] | None = None
        long = [times[at[b]] - times[at[a]] for a, b in parts]
        for n in np.argsort(long):
            if long[n] >= NAME_S:
                break
            near = []
            for m in (n - 1, n + 1):
                if 0 <= m < len(parts) and long[m] > long[n]:
                    first, then = (parts[m], parts[n]) if m < n else (parts[n], parts[m])
                    if times[at[then[0]]] - times[at[first[1]]] <= BLINK_S:
                        near.append(m)
            if near:
                change = int(n), max(near, key=lambda m: long[m])
                break
        if change is None:
            return who
        a, b = parts[change[0]]
        who[at[a : b + 1]] = who[at[parts[change[1]][0]]]


def _identify(
    times: Curve,
    strip: Gray,
    bands: list[Band],
    fixed: npt.NDArray[np.bool_],
    looks: list[list[list[int]]],
) -> npt.NDArray[np.int64]:
    """Which name each frame shows, learned from stretches that show one each."""
    parts: list[tuple[list[int], Curve]] = []
    for own, frames in zip(bands, looks, strict=True):
        letters = [lettering(strip, x, own, fixed) for x in frames]
        parts += zip(frames, bare(letters), strict=True)
    parts = [x for x in parts if (x[1] > 0).sum() > 60]
    parts.sort(key=lambda x: -len(x[0]))  # the longest look at a name is the cleanest
    numbers = group([x for _, x in parts])
    names = [
        np.asarray(np.mean([x for (_, x), n in zip(parts, numbers, strict=True) if n == k], axis=0),
                   np.float32)
        for k in range(max(numbers, default=-1) + 1)
    ]  # fmt: skip
    one = unite(names)
    kept = [i for i in range(len(names)) if one[i] == i]
    who = follow(strip, [names[i] for i in kept], times)
    for (own_frames, _), n in zip(parts, numbers, strict=True):
        rest = [i for i in own_frames if who[i] < 0]
        who[rest] = kept.index(one[n])
    return steady(times, who)


def gone(times: Curve, strip: Gray, places: list[Place], top: float, height: float) -> float | None:
    """When the bar leaves the screen, in a stretch of frames close together."""
    on = np.zeros(len(strip), bool)
    for p in places:
        x0, x1 = round(p.x0 * strip.shape[2]), round(p.x1 * strip.shape[2])
        y = round((p.y - top) / height * strip.shape[1])
        hp, _ = health(strip, (max(0, y - 3), y + 4, x0, x1), True)
        on |= ~np.isnan(hp)
    at = np.flatnonzero(on)
    if len(at) < 3:
        return None
    end = at[0]
    for i in at:  # a flash hides it for a moment; half a second without it is the end
        if times[i] - times[end] > 1.0:
            break
        end = i
    return float(times[end]) if end < len(strip) - 1 else None


@dataclass(slots=True)
class Phase:
    """One bar of a boss fight, wherever it was recorded."""

    source: str
    boss: str
    start_s: float
    end_s: float
    low: float
    last: float


def phases(rows: list[Phase]) -> dict[str, str]:
    """Names that are phases of one boss: name -> the boss it belongs to. A second bar right after
    the first one was emptied is a new phase when that happens again, or when the first name shows
    up in the second ("Erlang, the Sacred Divinity", "Erlang Shen")."""
    after: dict[tuple[str, str], int] = {}
    again: set[tuple[str, str]] = set()
    for a, b in pairwise(rows):
        near = a.source == b.source and 0 <= b.start_s - a.end_s < PHASE_S
        if a.boss == b.boss or not near or a.last > EMPTIED:
            continue
        after[a.boss, b.boss] = after.get((a.boss, b.boss), 0) + 1
        # the first phase soon comes back: both are one fight. The second one again, alone, or the
        # first one hours later: two bosses that were fought in a row.
        then = next((c for c in rows[rows.index(b) + 1 :] if c.source == b.source), None)
        if then and then.boss == a.boss and then.start_s - b.end_s < 3 * PHASE_S:
            again.add((a.boss, b.boss))
    time: dict[str, float] = {}
    for x in rows:
        time[x.boss] = time.get(x.boss, 0) + x.end_s - x.start_s
    own = {x.boss: x.boss for x in rows}

    def join(a: str, b: str) -> None:
        a, b = own[a], own[b]
        if a != b:
            keep, drop = (a, b) if time[a] >= time[b] else (b, a)
            for k, v in own.items():
                if v == drop:
                    own[k] = keep
            time[keep] += time[drop]

    for one, two in after:
        if (one, two) in again or _kin(one, two):
            join(one, two)
    for one, two in after:  # a phase between two that are one boss is that boss's as well
        for mid, end in after:
            if two == mid and _kin(one, end):
                join(one, two)
                join(two, end)
    return own


def _kin(a: str, b: str) -> bool:
    """Whether two names share a word that isn't an ordinary title."""
    common = {"boss", "king", "guai", "lord", "chief", "general", "captain", "prince", "loong"}

    def words(s: str) -> set[str]:
        s = s.lower().split(" of ")[0]  # two princes of one place are two bosses
        return {w for w in "".join(c if c.isalpha() else " " for c in s).split()
                if len(w) > 3 and w not in common}  # fmt: skip

    return bool(words(a) & words(b))
