"""Watches recordings closely for a film: which fight the request is about, the frame each blow
lands, how much health the boss had left, what is said on screen and how the streamer's face
answers. Everything read is kept, so a second version starts at once."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections import Counter, defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import numpy as np

from sphura.domain.errors import NotFoundError, SphuraError
from sphura.pipeline import bossbar, film, impact
from sphura.pipeline.film import Brief, Material, Take
from sphura.pipeline.stage_layout import FULL, USUAL, Rect, StageLayout
from sphura.pipeline.story import Beat, Bible
from sphura.ports.ai import ImageInput, LLMProvider, LLMRequest

log = logging.getLogger(__name__)
VERSION = 9  # bump when reading changes, so kept readings are redone
WORKERS = 3
CLOSE_FALLS, TOLD_FALLS = 30, 16  # read closely; offered to the writer
STRIKES, FACES_LOW, FACES_UP, MOMENTS = 16, 7, 3, 12
LEFT_FRAME = 1.9  # this far from the usual pose, the face is no longer in the picture
SEE = 12  # pictures the local model reads well at once
BAR_SIZE = (270, 292)
PHASE_GAP_S, LONGEST_FIGHT_S = 45.0, 600.0  # a boss's phases are one attempt
BLACK = 7.0  # brightness below which a screen is a loading screen
LAST_S, NO_BAR_S = 28.0, 12  # where the bar is learned; a longer time without it ends an attempt
DEALT = 0.008  # share of the boss's health a blow of the player's takes at least
SAME_BLOW = 0.86  # how alike two pictures are when it is the same attack
STOP = {
    "about",
    "after",
    "again",
    "before",
    "boss",
    "cinematic",
    "create",
    "difficult",
    "emotional",
    "every",
    "eventual",
    "failures",
    "fight",
    "from",
    "game",
    "gameplay",
    "have",
    "into",
    "journey",
    "make",
    "moment",
    "moments",
    "short",
    "show",
    "stream",
    "that",
    "their",
    "them",
    "then",
    "this",
    "video",
    "victory",
    "want",
    "what",
    "when",
    "where",
    "with",
    "your",
}
Step = Callable[[str], None]


@dataclass(slots=True)
class Reel:
    """One recording and what is already known of it."""

    project_id: str
    name: str
    asset: Any
    bible: Bible
    layout: StageLayout


@dataclass(slots=True)
class Battle:
    boss: str
    falls: list[tuple[Reel, Beat]] = field(default_factory=list)
    win: tuple[Reel, Beat] | None = None
    start: float | None = None  # where the winning attempt begins, when the request says it


def order_key(name: str) -> tuple[str, list[int], str]:
    """Streams of one series in order: "Day 7", "Part 2", "PT3"."""
    n = [int(x) for x in re.findall(r"(?:day|part|pt|ep|episode|#)\s*\.?\s*(\d+)", name.lower())]
    return series(name), n, name


def series(name: str) -> str:
    s = re.sub(r"(?:day|part|pt|ep|episode|#)\s*\.?\s*\d+", " ", name.lower())
    return " ".join(re.findall(r"[a-z]+", s))


def words_of(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in STOP}


def _plain(boss: str) -> str:
    b = " ".join(re.findall(r"[a-z]+", boss.lower()))
    return "" if b in ("", "boss", "the boss", "a boss", "this boss", "unknown") else b


def battles(reels: list[Reel]) -> list[Battle]:
    """The fights told by these recordings, in order. A fight one stream leaves unfinished goes on
    at the start of the next, and attempts at one named boss belong together."""
    out: list[Battle] = []
    for r in reels:
        ends = [a.end.t_s for a in r.bible.arcs if a.end is not None]
        told = [(a.start_s, a.boss, list(a.deaths), a.end) for a in r.bible.arcs]
        told += [
            (k.t_s, k.label, [], k)
            for k in r.bible.of("kill")
            if all(abs(k.t_s - e) > 60 for e in ends)
        ]
        for i, (_, boss, deaths, end) in enumerate(sorted(told, key=lambda x: x[0])):
            name = _plain(boss)
            last = out[-1] if out else None
            goes_on = (
                i == 0
                and last is not None
                and last.win is None
                and last.falls
                and last.falls[-1][0] is not r
                and (not name or not _plain(last.boss) or _plain(last.boss) == name)
            )
            into = (
                last
                if goes_on
                else next(
                    (b for b in out if name and _plain(b.boss) == name and b.win is None), None
                )
            )
            if into is None:
                into = Battle(boss)
                out.append(into)
            if name and not _plain(into.boss):
                into.boss = boss
            into.falls += [(r, d) for d in deaths]
            if end is not None:
                into.win = (r, end)
    return out


WINS = re.compile(r"victor|\bwin|\bwon\b|defeat|\bbeat|finally|\bkill(?:ed|ing)? (?:him|her|it)")


def believe(found: list[Battle], reels: list[Reel], b: Brief) -> bool:
    """Not every game shows a defeat screen. When the creator says they won and no win was found,
    the first long fight after their last death that ends without one is that win."""
    if not WINS.search(b.prompt.lower()) or any(x.win for x in found):
        return False
    x = max((x for x in found if x.falls), key=lambda x: len(x.falls), default=None)
    if x is None:
        return False
    # Attempts the judge couldn't name still belong here when they lead up to that win
    last, d = x.falls[-1]
    extra: list[tuple[Reel, Beat]] = []
    for r in reels[reels.index(last) :]:
        died = r.bible.of("death")
        for f in sorted(r.bible.fights, key=lambda f: f.start_s):
            if (r is last and f.start_s < d.t_s) or f.end_s - f.start_s < 30:
                continue
            lost = next((q for q in died if f.start_s + 10 < q.t_s < f.end_s + 16), None)
            if lost is not None:
                extra.append((r, lost))
            elif f.end_s - f.start_s >= 60:
                x.falls += extra
                x.win = (r, Beat("kill", f.end_s, f.start_s, f.end_s, x.boss, 1.0))
                return True
    return False


def choose(found: list[Battle], b: Brief) -> Battle | None:
    """The fight this request is about."""
    want = [words_of(f) for f in b.focus] + [words_of(b.prompt)]
    open_end = bool(
        re.search(
            r"unfinished|not (?:yet )?beaten|haven'?t beaten|can'?t beat|still "
            r"(?:stuck|los)",
            b.prompt.lower(),
        )
    )

    beaten = bool(WINS.search(b.prompt.lower()))

    def score(x: Battle) -> float:
        named = words_of(x.boss)
        s = 50.0 * any(named & w for w in want)
        s += min(len(x.falls), 25) / 4
        s += (-6.0 if open_end else 14.0 if beaten else 6.0) if x.win else 0.0
        return s

    good = [x for x in found if x.falls or x.win]
    return max(good, key=score, default=None)


def _alike(a: set[str], b: set[str]) -> float:
    """How much of the shorter name is in the other, also when misspelled or misread."""
    few, many = sorted((a, b), key=len)
    same = [w for w in few if any(SequenceMatcher(None, w, x).ratio() >= 0.8 for x in many)]
    return len(same) / max(len(few), 1)


def only_named(found: list[Battle], b: Brief, reels: list[Reel], home: str) -> list[Battle]:
    """The fights with the boss the request names. Another boss never stands in for him."""
    said = {w for w in re.findall(r"[A-Z][a-z]{3,}", b.prompt)}
    names = [f for f in b.focus if words_of(f) and words_of(f) <= {w.lower() for w in said}]
    if not names and (one := film.boss_in(b.prompt)):
        names = [one]
    game = set().union(*(words_of(r.bible.game) for r in reels))
    want = set().union(*(words_of(n) for n in names)) - game
    if not want:
        return found
    alike = [(_alike(words_of(x.boss), want), x) for x in found]
    if his := [x for n, x in alike if n == 1]:
        return his
    here = next((r for r in reels if r.project_id == home), None)
    if here is not None and _alike(words_of(here.name), want) == 1:
        # this stream is about him, so a fight without a name in it is his
        ends = [(x, [*x.falls, *([x.win] if x.win else [])]) for x in found if not _plain(x.boss)]
        if mine := [x for x, seen in ends if any(r is here for r, _ in seen)]:
            return mine
    if his := [x for n, x in alike if n >= 0.5]:
        return his
    raise SphuraError(
        f"SPHURA can't tell which fight is {names[0]}. Open the stream with that fight and add "
        "when you won to your words, like \u201cat 15:20\u201d"
    )


def led_to(bible: Any, start: float, boss: str) -> list[Beat]:
    """The deaths of the attempts right before the fight that starts there."""
    at, out = start, []
    for f in sorted(bible.fights, key=lambda f: -f.start_s):
        if f.end_s > start:
            continue
        if at - f.end_s > 180:
            break
        at = f.start_s
    for arc in bible.arcs:
        if not _plain(arc.boss) or _alike(words_of(arc.boss), words_of(boss)) >= 0.5:
            out += [d for d in arc.deaths if at <= d.t_s < start]
    return sorted(out, key=lambda d: d.t_s)


def _fell(r: Reel, d: Beat) -> tuple[float, float]:
    """Where the blow of a death is to be looked for: the end of its fight when that is known, else
    the seconds before the death shows."""
    f = r.bible.fight_at(d.t_s, 0.0, 16.0)
    if f is not None and f.end_s < d.t_s + 1:
        return f.end_s - 4.5, f.end_s + 0.6
    return d.t_s - 10, d.t_s + 0.6


class Watcher:
    """Reads what a film needs from the picture and sound of recordings."""

    def __init__(
        self,
        decoder: Any,
        sample: Any,
        sound: Callable[[str, str], Any],
        llm: LLMProvider | None,
        folder: Path,
    ) -> None:
        self._d, self._sample, self._sound, self._llm = decoder, sample, sound, llm
        self._folder = folder
        self._bar: bossbar.Bar | None = None  # of the fight being watched
        self._fell: tuple[float, list[float]] = (0.0, [])  # its win: start, health by the second
        self._busy = threading.Lock()

    # ---- pixels

    def _frames(
        self,
        r: Reel,
        a: float,
        b: float,
        fps: float,
        size: tuple[int, int],
        area: Rect | None = None,
    ) -> Any:
        """Frames of the game area (or another area), (n, h, w, 3)."""
        g = area or (USUAL if r.layout.usual else r.layout.game)
        x, y, w, h = (0.25, 0.0, 0.5, 1.0) if r.layout == FULL and area is None else g
        a = max(0.0, a)
        got = [
            np.frombuffer(f.rgb, np.uint8).reshape(-1, size[1], size[0], 3)
            for f in self._d.iter_crop_frames(
                r.asset.source_uri, a, max(b - a, 0.2), fps, (w, h, x, y), size[0], size[1], 32
            )
        ]
        return np.concatenate(got) if got else np.zeros((0, size[1], size[0], 3), np.uint8)

    def _look(self, r: Reel, a: float, b: float) -> impact.Look | None:
        a = max(0.0, a)
        return impact.look(a, self._frames(r, a, b, impact.FPS, impact.SIZE))

    def began(self, r: Reel, a: float, end: float) -> float:
        """Where the attempt won at `end` starts, for a stream whose deaths aren't read yet: back
        along the boss's health bar until it is gone for long, or the picture was black."""
        g = self._frames(r, a, end, 2.0, (64, 36)).mean(axis=3)
        dark = np.percentile(g.reshape(len(g), -1), 90, axis=1) < BLACK
        gone = np.flatnonzero(dark[: max(0, int((end - a - 15) * 2))])
        if len(gone):
            a += (int(gone[-1]) + 1) / 2
        bar = bossbar.learn(self._frames(r, max(a, end - LAST_S), end - 3, 2.0, BAR_SIZE))
        if bar is None:
            return a
        seen = np.isfinite(bossbar.read(self._frames(r, a, end, 1.0, BAR_SIZE), bar))
        on = np.flatnonzero(seen[:-1] & seen[1:])  # one frame alone is something else
        if len(on) < 8:
            return a
        gaps = np.flatnonzero(np.diff(on) > NO_BAR_S)
        return a + float(on[int(gaps[-1]) + 1 if len(gaps) else 0])

    def _each(self, fn: Callable[[Any], Any], xs: list[Any]) -> list[Any]:
        def safe(x: Any) -> Any:
            try:
                return fn(x)
            except (SphuraError, OSError, ValueError):
                log.warning("a stretch couldn't be read closely", exc_info=True)
                return None

        with ThreadPoolExecutor(WORKERS) as pool:
            return list(pool.map(safe, xs))

    # ---- one fight

    def fight(self, x: Battle, step: Step) -> list[Take]:
        takes: list[Take] = []
        falls = (
            x.falls
            if len(x.falls) <= CLOSE_FALLS
            else [
                x.falls[i]
                for i in sorted(
                    {round(k * (len(x.falls) - 1) / (CLOSE_FALLS - 1)) for k in range(CLOSE_FALLS)}
                )
            ]
        )
        number = {id(d): i + 1 for i, (_, d) in enumerate(x.falls)}
        step("watching every attempt up close")
        ends = [_fell(r, d) for r, d in falls]
        looks = self._each(
            lambda q: self._look(q[0][0], q[1][0] - 1, q[1][1] + 2),
            list(zip(falls, ends, strict=True)),
        )
        known = []
        for (r, d), (a, b), k in zip(falls, ends, looks, strict=True):
            hs = impact.hits(k, a, b) if k else []
            hit = max(hs, key=lambda h: h.power * (1 - 0.05 * (b - h.t_s)), default=None)
            at = hit.t_s if hit else max(a, b - 1)
            t = Take(
                "",
                "fall",
                r.project_id,
                at,
                max(0.0, at - 6),
                at + 3.6,
                f"death {number[id(d)]}",
                number[id(d)],
                power=hit.power if hit else 1.0,
            )
            takes.append(t)
            known.append((r, t, k))
        self._health(x, known, step)
        if x.win:
            takes += self._winning(x, known, step)
        return takes

    def _span(self, x: Battle) -> tuple[float, float]:
        assert x.win is not None
        r, w = x.win
        if x.start is not None:
            return max(x.start, w.t_s - LONGEST_FIGHT_S), w.t_s
        f = r.bible.fight_at(w.t_s, 3.0, 16.0)
        a = f.start_s if f is not None else w.t_s - 100
        died = max((d.t_s for q, d in x.falls if q is r and d.t_s < w.t_s - 5), default=0.0) + 12
        for q in sorted(r.bible.fights, key=lambda q: -q.start_s):  # its earlier phases
            if q.start_s < a and a - q.end_s < PHASE_GAP_S and q.end_s > died:
                a = q.start_s
        return max(a, died, w.t_s - LONGEST_FIGHT_S), w.t_s

    def _health(self, x: Battle, known: list[Any], step: Step) -> None:
        """How much health the boss had left at each fall."""
        if len(known) < 3:
            return
        step("reading the boss's health bar")
        got = self._each(
            lambda k: self._frames(k[0], k[1].t - 9, k[1].t + 0.3, 2.0, BAR_SIZE), known
        )
        early: list[Any] = []
        for r, d in x.falls[:: max(1, len(x.falls) // 8)]:
            f = r.bible.fight_at(d.t_s, 2.0, 16.0)
            if f is not None and f.end_s - f.start_s > 20:
                early.append((r, f.start_s + 4, f.start_s + 12))
        calm = self._each(lambda q: self._frames(q[0], q[1], q[2], 1.0, BAR_SIZE), early)
        first = [g for g in calm if g is not None]
        every = [g for g in got if g is not None and len(g)] + first
        bar = bossbar.learn(np.concatenate(every)) if every else None
        if bar is None:
            return
        self._bar = bar
        for (_, t, _), g in zip(known, got, strict=True):
            if g is None or not len(g):
                continue
            hp = bossbar.read(g[-7:], bar)
            hp = hp[~np.isnan(hp)]
            if len(hp) >= 3:  # effects over the bar only ever hide health
                t.hp = round(float(np.percentile(hp, 80)), 3)

    def _winning(self, x: Battle, known: list[Any], step: Step) -> list[Take]:
        assert x.win is not None
        r = x.win[0]
        step("studying the attempt that worked")
        a, b = self._span(x)
        cuts = [(s, min(s + 40, b + 2.5)) for s in map(float, np.arange(a, b + 2.4, 40.0))]
        looks = [k for k in self._each(lambda q: self._look(r, *q), cuts) if k is not None]
        out: list[Take] = []
        late = [h for k in looks for h in impact.hits(k, b - 6, b + 1.2)]
        last = [h for h in late if h.t_s > b - 2]  # the win shows right after the last blow
        final = max(last or late, key=lambda h: h.power, default=None)
        end = final.t_s if final else b
        raw = hp = np.zeros(0, np.float32)
        if self._bar is None:
            self._bar = bossbar.learn(self._frames(r, a + 3, end - 3, 2.0, BAR_SIZE))
        if self._bar is None and end - a > LAST_S:
            self._bar = bossbar.learn(self._frames(r, end - LAST_S, end - 3, 2.0, BAR_SIZE))
        if self._bar is not None:
            raw = bossbar.read(self._frames(r, a, end, 1.0, BAR_SIZE), self._bar)
            hp = bossbar.settle(raw)
        self._fell = (a, [round(float(h), 3) for h in hp] if np.isfinite(hp).all() else [])

        def dealt(t: float) -> float:
            n = int(t - a)
            if not len(hp) or np.isnan(raw[max(0, n - 1) : n + 3]).all():
                return 0.0
            lost = float(hp[min(max(n - 2, 0), len(hp) - 1)] - hp[min(n + 2, len(hp) - 1)])
            return round(lost, 3) if lost >= DEALT else 0.0

        strikes = [
            (h, k)
            for k in looks
            for h in impact.hits(k, k.t0 + 0.5, end - 9)[:14]
            if not impact.blacks_out(k, h.t_s)
        ]
        # A blow that costs the boss health is the player's own
        strikes.sort(key=lambda q: -q[0].power * (1.6 if dealt(q[0].t_s) else 1.0))
        same: tuple[float, Any, Take] | None = None
        for h, k in strikes[:40]:  # the blow that ended an attempt, met again
            for _, t, fk in known:
                if fk is None or t.power < 2:
                    continue
                s = impact.alike(k.sig[k.at(h.t_s)], fk.sig[fk.at(t.t)])
                if h.t_s > a + (end - a) * 0.4 and s > SAME_BLOW and (same is None or s > same[0]):
                    same = (s, h, t)
        kept: list[Any] = []
        for h, _ in strikes:
            if len(kept) >= STRIKES:
                break
            if all(abs(h.t_s - q.t_s) > max(3.0, (end - a) / 40) for q in kept) and (
                same is None or abs(same[1].t_s - h.t_s) > 2.5
            ):
                kept.append(h)
        for h in kept:
            out.append(
                Take(
                    "",
                    "strike",
                    r.project_id,
                    h.t_s,
                    h.t_s - 3,
                    h.t_s + 3,
                    "a blow lands in the winning attempt"
                    + ("; it hurts the boss" if dealt(h.t_s) else ""),
                    power=h.power,
                    dealt=dealt(h.t_s),
                )
            )
        if same is not None:
            h, t = same[1], same[2]
            out.append(
                Take(
                    "",
                    "danger",
                    r.project_id,
                    h.t_s,
                    h.t_s - 3,
                    h.t_s + 4,
                    f"looks like the attack that ended death {t.number}; survived this time",
                    power=h.power,
                )
            )
        out.append(
            Take(
                "",
                "win",
                r.project_id,
                end,
                max(a, end - 12),
                end + 0.9,
                f"the blow that beats {x.boss or 'the boss'}",
                power=final.power if final else 3.0,
            )
        )
        if a - 7 > 0 and r.bible.live_share(a - 7, a - 1) > 0.5:
            out.append(
                Take(
                    "",
                    "walk",
                    r.project_id,
                    a - 3,
                    a - 6,
                    a - 0.5,
                    "walking back in, before the winning attempt",
                )
            )
        if self._bar is not None:
            seen = []
            for t in out:
                n = int(t.t - a)
                if t.kind in ("strike", "danger") and len(hp):
                    if np.isnan(raw[max(0, n - 1) : n + 3]).all():
                        continue  # no health bar: a cutscene between two phases
                    t.hp = round(float(hp[min(max(n, 0), len(hp) - 1)]), 3)
                seen.append(t)
            if sum(t.kind == "strike" for t in seen) >= 4:
                out = seen
        return out

    # ---- the streamer

    def faces(
        self,
        x: Battle | None,
        falls: list[Take],
        reels: dict[str, Reel],
        others: list[Take],
        step: Step,
    ) -> list[Take]:
        """Where the streamer reacts: the face and body leave their usual pose."""
        jobs: list[tuple[Reel, float, float, bool, str]] = []
        low = sorted(falls, key=lambda t: (t.hp if t.hp is not None else 0.6, -t.number))[:9]
        for t in low:
            jobs.append((reels[t.src], t.t + 0.6, t.t + 14, False, f"after death {t.number}"))
        if x and x.win:
            r, w = x.win
            jobs.append((r, w.t_s + 0.8, w.t_s + 24, True, "after the win"))
        for t in [o for o in others if o.kind in ("gag", "moment")][:5]:
            jobs.append((reels[t.src], t.t + 0.2, t.t + 9, t.kind == "moment", f"after {t.text}"))
        jobs = [j for j in jobs if j[0].layout.cam is not None]
        if not jobs:
            return []
        step("reading the reactions")
        size = (64, 64)

        def read(j: tuple[Reel, float, float, bool, str]) -> Any:
            k = j[0].layout
            f = self._frames(j[0], j[1], j[2], 5.0, size, k.face or k.cam)
            return f.astype(np.float32).mean(axis=3)

        got = self._each(read, jobs)
        usual: dict[str, Any] = {}
        for pid in {j[0].project_id for j in jobs}:
            mine = [
                g
                for j, g in zip(jobs, got, strict=True)
                if j[0].project_id == pid and g is not None and len(g)
            ]
            if mine:
                usual[pid] = np.median(np.concatenate(mine), axis=0)
        out: list[Take] = []
        for j, g in zip(jobs, got, strict=True):
            base = usual.get(j[0].project_id)
            if g is None or base is None or len(g) < 12:
                continue
            away = np.abs(g - base).mean(axis=(1, 2))
            away = away / (np.median(away) + 1)
            away = np.where(away > LEFT_FRAME, 2 * LEFT_FRAME - away, away)  # turned away, gone
            moves = np.r_[0.0, np.abs(np.diff(g, axis=0)).mean(axis=(1, 2))]
            s = np.convolve(away + 0.6 * moves / (np.median(moves) + 1), np.ones(6) / 6, "same")
            # Two parts of a win: the first burst and the strongest later on
            picks = [int(np.argmax(s))]
            if j[3]:
                rest = s.copy()
                rest[max(0, picks[0] - 20) : picks[0] + 20] = 0
                picks = sorted([*picks, int(np.argmax(rest))])
            for i in picks:
                at = j[1] + i / 5
                a = max(j[1], at - 0.8)
                out.append(
                    Take(
                        "",
                        "face",
                        j[0].project_id,
                        at,
                        a,
                        min(a + 6, j[2]),
                        f"the streamer's face {j[4]}",
                        power=round(float(s[i]), 2),
                        up=j[3],
                    )
                )
        downs = sorted((t for t in out if not t.up), key=lambda t: -t.power)[:FACES_LOW]
        return [*downs, *[t for t in out if t.up][:FACES_UP]]

    # ---- everything else

    def moments(
        self,
        reels: list[Reel],
        judged: Callable[[Reel], list[dict[str, Any]]],
        want: set[str],
        funny: bool,
        step: Step,
    ) -> list[Take]:
        """The judged moments that suit the request, each with the instant it hits."""
        pool: list[tuple[float, Reel, dict[str, Any]]] = []
        for r in reels:
            for m in judged(r):
                fun = m["category"] in ("funny", "unexpected")
                text = " ".join([m["what"], *m["names"], *m["tags"]])
                s = m["quality"] / 10 + 0.5 * len(words_of(text) & want)
                pool.append((s + (0.6 if fun and funny else -0.2 if fun else 0.0), r, m))
        pool.sort(key=lambda q: -q[0])
        top = pool[:MOMENTS]
        if not top:
            return []
        step("finding the instant each moment hits")
        looks = self._each(lambda q: self._look(q[1], q[2]["peak"] - 4, q[2]["peak"] + 4), top)
        out = []
        for (s, r, m), k in zip(top, looks, strict=True):
            h = next(iter(impact.hits(k)), None) if k else None
            at = h.t_s if h else m["peak"]
            kind = "gag" if m["category"] in ("funny", "unexpected") else "moment"
            out.append(
                Take(
                    "",
                    kind,
                    r.project_id,
                    at,
                    max(0.0, m["a"]),
                    max(m["b"], at + 2),
                    m["what"][:150],
                    power=round(s * 4 + (h.power / 4 if h else 0), 2),
                )
            )
        return out

    def words(self, x: Battle, takes: list[Take], reels: dict[str, Reel], step: Step) -> list[Take]:
        """What characters say on screen and what is in the picture, read by the AI. A line counts
        only when two pictures show it, so a misread word can't become a quote."""
        if self._llm is None:
            return []
        shots: list[tuple[Take | None, Reel, float]] = []
        falls = [t for t in takes if t.kind == "fall"]
        for t in falls:
            shots += [(t, reels[t.src], t.t + d) for d in (0.35, 1.5, 2.7)]
        if x.win:
            r = x.win[0]
            a, b = self._span(x)
            n = min(24, int((b - a) / 3))
            shots += [(None, r, a + 1 + i * 3.0) for i in range(n)]
        for t in takes:
            if t.kind in ("danger", "win", "moment", "gag"):
                shots.append((t, reels[t.src], t.t))
        seen: list[tuple[Take | None, Reel, float, str]] = []
        for i in range(0, len(shots), SEE):
            step(f"reading what is said on screen: {min(i + SEE, len(shots))} of {len(shots)}")
            part = shots[i : i + SEE]
            for (of, r, at), (line, what) in zip(part, self._read(part), strict=True):
                seen.append((of, r, at, line))
                if of is not None and what and not of.seen:
                    of.seen = what
        lines = self._confirm(seen, _agree([s[3] for s in seen]), [x.boss], step)
        out: list[Take] = []
        last = ""
        for (shown, r, at, _), line in zip(seen, lines, strict=True):
            if shown is not None:
                if line and not shown.quote:
                    shown.quote, shown.quote_at = line, at
                continue
            if line and line != last:
                out.append(
                    Take(
                        "",
                        "words",
                        r.project_id,
                        at + 0.3,
                        at - 0.4,
                        at + 4,
                        "said during the winning attempt",
                        quote=line,
                        quote_at=at,
                    )
                )
            last = line or last
        return out

    def _confirm(
        self, seen: list[Any], lines: list[str], names: list[str], step: Step
    ) -> list[str]:
        """Every line looked at once more, large: a line half hidden by an overlay, or a name plate,
        must never be quoted."""
        assert self._llm is not None
        first: dict[str, Any] = {}
        for (_, r, at, _), line in zip(seen, lines, strict=True):
            if line and _whole(line, names) and line not in first:
                first[line] = (r, at)
        ask = list(first.items())[:SEE]
        good: set[str] = set()
        if ask:
            step("checking the lines it read")
            try:
                images = []
                for i, (_, (r, at)) in enumerate(ask):
                    x, y, w, h = USUAL if r.layout.usual else r.layout.game
                    box = (x, y + h * 0.55, x + w, y + h)
                    jpg = self._sample(r.asset.source_uri, [at], 960, box)[0]
                    images.append(ImageInput(at, jpg, f"Picture {i + 1}"))
                one = {
                    "type": "object",
                    "properties": {
                        "line": {"type": "string"},
                        "covered": {"type": "boolean"},
                        "name_plate": {"type": "boolean"},
                    },
                    "required": ["line", "covered", "name_plate"],
                }
                got = json.loads(
                    self._llm.complete(
                        LLMRequest(
                            system="You read video game screenshots exactly. You never guess.",
                            prompt=f"{len(images)} pictures, each with a subtitle. For each, in order: "  # noqa: E501
                            "line = the subtitle, letter by letter. covered = true when other text, "  # noqa: E501
                            "a bar or a logo lies over any of its words. name_plate = true when it "
                            "is a name, a title or a menu, not a spoken sentence.",
                            images=images,
                            max_tokens=80 * len(images),
                            temperature=0.0,
                            json_schema={
                                "type": "object",
                                "properties": {"pictures": {"type": "array", "items": one}},
                                "required": ["pictures"],
                            },
                        )
                    ).text
                )["pictures"]
                for (line, _), q in zip(ask, got, strict=False):
                    same = _near(_letters(line), _letters(str(q.get("line") or "")))
                    if same and not q.get("covered") and not q.get("name_plate"):
                        good.add(line)
            except Exception as e:  # nothing confirmed: better no quote than a wrong one
                log.warning("couldn't check the lines: %s", e)
        return [line if line in good else "" for line in lines]

    def _read(self, shots: list[Any]) -> list[tuple[str, str]]:
        assert self._llm is not None
        blank = [("", "")] * len(shots)
        try:
            frames: list[bytes] = []
            for _, r, at in shots:
                x, y, w, h = USUAL if r.layout.usual else r.layout.game
                frames += self._sample(r.asset.source_uri, [at], 640, (x, y, x + w, y + h))
            one = {
                "type": "object",
                "properties": {"line": {"type": "string"}, "what": {"type": "string"}},
                "required": ["line", "what"],
            }
            got = json.loads(
                self._llm.complete(
                    LLMRequest(
                        system="You read video game screenshots exactly. You never guess.",
                        prompt=f"{len(frames)} pictures. For each, in order: line = the subtitle a "
                        "character speaks, copied exactly without the speaker's name, or empty when "  # noqa: E501
                        "there is none (menus, item names, damage numbers, big titles like DEFEATED "  # noqa: E501
                        "are not subtitles; a boss's name over a health bar is not one either). When "  # noqa: E501
                        "anything covers a part of the subtitle, leave line empty. what = what is happening, 4 to 9 plain words.",  # noqa: E501
                        images=[
                            ImageInput(q[2], f, f"Picture {i + 1}")
                            for i, (q, f) in enumerate(zip(shots, frames, strict=True))
                        ],
                        max_tokens=80 * len(frames),
                        temperature=0.0,
                        json_schema={
                            "type": "object",
                            "properties": {"pictures": {"type": "array", "items": one}},
                            "required": ["pictures"],
                        },
                    )
                ).text
            )
            rows = [
                (str(q.get("line") or "").strip(' "“”'), str(q.get("what") or "").strip()[:90])
                for q in got["pictures"]
            ]
            return (rows + blank)[: len(shots)]
        except Exception as e:  # the film is still true without them
            log.warning("couldn't read the pictures: %s", e)
            return blank

    # ---- keeping

    def key(self, reels: list[Reel], x: Battle | None, b: Brief) -> str:
        about = [
            VERSION,
            self._llm is not None,
            [r.asset.id for r in reels],
            b.cam,
            [(r.asset.id, round(d.t_s, 1)) for r, d in x.falls]
            if x
            else sorted(words_of(b.prompt)),
            round(x.win[1].t_s, 1) if x and x.win else None,
            *([x.boss, x.start] if x and x.start is not None else []),
        ]
        return hashlib.sha1(json.dumps(about).encode()).hexdigest()[:16]

    def load(self, key: str) -> Material | None:
        try:
            d = json.loads((self._folder / f"{key}.json").read_text(encoding="utf-8"))
            d["takes"] = [Take(**t) for t in d["takes"]]
            d["numbers"], d["names"] = set(d["numbers"]), set(d["names"])
            return Material(**d)
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def keep(self, key: str, m: Material) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        d = {**asdict(m), "numbers": sorted(m.numbers), "names": sorted(m.names)}
        tmp = self._folder / f"{key}.tmp"
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._folder / f"{key}.json")

    # ---- all of it

    def gather(
        self,
        reels: list[Reel],
        x: Battle | None,
        b: Brief,
        funny: bool,
        judged: Callable[[Reel], list[dict[str, Any]]],
        step: Step,
    ) -> Material:
        key = self.key(reels, x, b) + ("f" if funny else "")
        with self._busy:  # a preview and a Short being made can want the same footage
            m = self.load(key)
            if m is None:
                m = self._watch(reels, x, b, funny, judged, step)
                self.keep(key, m)
            return m

    def _watch(
        self,
        reels: list[Reel],
        x: Battle | None,
        b: Brief,
        funny: bool,
        judged: Callable[[Reel], list[dict[str, Any]]],
        step: Step,
    ) -> Material:
        self._bar = None
        self._fell = (0.0, [])
        by_id = {r.project_id: r for r in reels}
        takes = self.fight(x, step) if x else []
        want = words_of(b.prompt + " " + " ".join(b.focus)) | {
            w for f in b.focus for w in words_of(f)
        }
        near = {(t.src, int(t.t // 20)) for t in takes}
        more = (
            []
            if x and (x.start is not None or (not funny and len(takes) > 12))
            else [
                t
                for t in self.moments(reels, judged, want, funny, step)
                if (t.src, int(t.t // 20)) not in near
            ]
        )
        falls = [t for t in takes if t.kind == "fall"]
        faces = self.faces(x, falls, by_id, more, step) if b.cam else []
        rank = [r.project_id for r in reels]

        def when(t: Take) -> tuple[int, float]:
            return rank.index(t.src), t.t

        offered = takes + more
        if len(falls) > TOLD_FALLS:
            offered = _best_falls(falls, faces) + [t for t in offered if t.kind != "fall"]
        offered += self.words(x, offered, by_id, step) if x else []
        everything = sorted(offered + faces, key=when)
        count: Counter[str] = Counter()
        letter = {
            "fall": "D",
            "strike": "S",
            "danger": "T",
            "words": "Q",
            "walk": "B",
            "face": "F",
            "win": "W",
            "moment": "M",
            "gag": "G",
        }
        for t in everything:
            count[t.kind] += 1
            t.id = f"{letter[t.kind]}{t.number if t.kind == 'fall' else count[t.kind]}"
            if t.kind in ("fall", "win", "gag"):
                heard = [s for a, e, s in by_id[t.src].bible.speech if t.t + 0.3 < a < t.t + 8]
                if heard:
                    t.text += f"; the streamer then says: {' '.join(heard)[:110]}"
        m = Material(everything)
        m.boss = x.boss if x else ""
        m.began, m.health = self._fell
        m.falls, m.won = (len(x.falls), x.win is not None) if x else (0, False)
        m.beside = any(r.layout.beside for r in reels)
        self._facts(m, x, reels)
        return m

    def _facts(self, m: Material, x: Battle | None, reels: list[Reel]) -> None:
        name = m.boss or "the boss"
        if x and x.falls:
            m.facts.append(f"The player died {m.falls} times to {name}")
            m.numbers.add(m.falls)
        if x and x.win:
            m.facts.append(f"Then the player beat {name}")
            m.numbers |= {1, m.falls + 1}
        elif x:
            m.facts.append(f"{name} is not beaten in this footage")
        close = sorted((t for t in m.of("fall") if t.hp), key=lambda t: t.hp or 1)
        if close:
            p = max(1, round((close[0].hp or 0) * 100))
            m.facts.append(f"The closest failure (death {close[0].number}) left it at {p}% health")
        for t in m.takes:
            if t.hp is not None:
                m.numbers.add(max(1, round(t.hp * 100)))
            if t.number:
                m.numbers.add(t.number)
        if x and x.falls and x.win and x.falls[0][0] is x.win[0]:
            mins = round((x.win[1].t_s - x.falls[0][1].t_s) / 60)
            if mins >= 5:
                m.facts.append(f"From the first death to the win: {mins} minutes")
                m.numbers.add(mins)
        elif x and x.win and len({r.project_id for r, _ in x.falls} | {x.win[0].project_id}) > 1:
            n = len({r.project_id for r, _ in x.falls} | {x.win[0].project_id})
            m.facts.append(f"It took {n} streams")
            m.numbers.add(n)
        for t in m.takes:
            for n in re.findall(r"\d+", t.quote):
                m.numbers.add(int(n))
        m.names = {n for r in reels for a in r.bible.arcs for n in [a.boss] if _plain(n)}
        m.facts.append(f"Game: {reels[0].bible.game or 'unknown'}")

    def loudness(self, r: Reel, a: float, b: float) -> float | None:
        """Loudness of a stretch in dB, or None without its sound."""
        try:
            w = self._sound(r.project_id, r.asset.id)
            x = w.read(a, b) if w is not None else np.zeros(0)
        except (OSError, ValueError, NotFoundError):
            return None
        return float(20 * np.log10(np.sqrt(np.mean(x * x)) + 1e-6)) if len(x) else None


def _best_falls(falls: list[Take], faces: list[Take]) -> list[Take]:
    """The falls worth telling: the closest, the hardest hits, the first and the last."""
    keep = {falls[0].number, falls[-1].number}
    keep |= {
        t.number
        for t in sorted((t for t in falls if t.hp is not None), key=lambda t: t.hp or 1)[:5]
    }
    keep |= {t.number for t in falls for f in faces if f.src == t.src and 0 < f.t - t.t < 15}
    for t in sorted(falls, key=lambda t: -t.power):
        if len(keep) >= TOLD_FALLS:
            break
        keep.add(t.number)
    return [t for t in falls if t.number in keep]


def _letters(s: str) -> str:
    return " ".join(re.findall(r"[a-z']+", s.lower()))


def _whole(line: str, names: list[str]) -> bool:
    """Whether this can be a spoken line: no hole in a word ("cease yo...nd"), not a boss's name."""
    if re.search(r"\w(?:\.{2,}|\u2026)\w", line):
        return False
    said = set(_letters(line).split())
    return not any(
        len(said & set(_letters(n).split())) >= 0.6 * max(len(said), 1) for n in names if n
    )


def _agree(raw: list[str]) -> list[str]:
    """Readings of the same line made one: the most common spelling, seen at least twice."""
    norm = [" ".join(re.findall(r"[a-z']+", s.lower())) for s in raw]
    groups: list[list[int]] = []
    for i, n in enumerate(norm):
        if len(n.split()) < 2:
            continue
        for g in groups:
            if _near(n, norm[g[0]]):
                g.append(i)
                break
        else:
            groups.append([i])
    out = [""] * len(raw)
    for g in groups:
        if len(g) < 2:
            continue
        spelled: dict[str, int] = defaultdict(int)
        for i in g:
            spelled[raw[i]] += 1
        best = max(spelled, key=lambda s: (spelled[s], len(s)))
        for i in g:
            out[i] = best
    return out


def _near(a: str, b: str) -> bool:
    x, y = set(a.split()), set(b.split())
    if not x or not y:
        return False
    return len(x & y) >= 0.7 * max(len(x), len(y))
