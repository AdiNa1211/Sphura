"""A horizontal video that ranks every boss of one or more recordings by how hard it was for this
player: which boss goes in which tier, and the edit from the easiest to the hardest.

Everything said on screen is counted from the footage: tries, minutes and the closest loss."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from itertools import pairwise
from typing import Any

TIERS = "SABCD"
SIZE, FPS = (1920, 1080), 60
CLOSE = 0.25  # a loss with the boss below this was close
BEATEN = 0.12  # its health when a try ended that way: most likely a win
REMATCH = 3  # other bosses in between: the same boss again is a rematch (New Game Plus)
SAID = {
    "S": "ABSOLUTE NIGHTMARES",
    "A": "NOW IT GETS PERSONAL",
    "B": "OKAY. NOW IT HURTS.",
    "C": "ANNOYING. NOTHING MORE.",
    "D": "BARELY REMEMBER THEM",
}
MUSIC = {  # mood, seed, tempo, louder by dB
    "hook": ("drift", 7, 150, 1),
    "D": ("funk", 3, 112, 0),
    "C": ("bounce", 5, 104, 0),
    "B": ("drill", 11, 142, 0),
    "B2": ("trap", 52, 140, 0),
    "A": ("phonk", 21, 132, 0),
    "A2": ("trap", 61, 138, 0),
    "S": ("rage", 31, 155, 0),
    "S2": ("phonk", 63, 130, 0),
    "S3": ("drill", 64, 144, 0),
    "S4": ("drift", 65, 148, 0),
    "wait": ("tension", 2, 90, 0),
    "first": ("epic", 9, 128, 1),
    "list": ("epic", 15, 120, 2),
}


@dataclass(slots=True)
class Fight:
    source: str  # project id
    boss: str
    start_s: float
    end_s: float
    low: float
    last: float
    exact: bool = False  # end_s was read closely

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Fight:
        return cls(**d)


@dataclass(slots=True)
class Boss:
    name: str
    fights: list[Fight]
    won: bool = True
    tier: str = "D"
    rank: int = 0

    @property
    def tries(self) -> int:
        return len(self.fights)

    @property
    def minutes(self) -> float:
        return sum(f.end_s - f.start_s for f in self.fights) / 60

    @property
    def losses(self) -> list[Fight]:
        return self.fights[:-1] if self.won else self.fights

    @property
    def closest(self) -> float:
        """Health left at the closest loss; 1 when there was none."""
        return min((f.low for f in self.losses if f.low > 0), default=1.0)

    @property
    def streams(self) -> int:
        return len({f.source for f in self.fights})

    @property
    def score(self) -> float:
        close = sum(f.low < CLOSE for f in self.losses)
        return self.minutes + 0.7 * self.tries + 1.5 * close


@dataclass(slots=True)
class Quote:
    source: str
    start_s: float
    end_s: float
    text: str
    meaning: str = ""  # in English, when it was said in another language


@dataclass(slots=True)
class Face:
    source: str
    t: float
    number: int  # the try it follows, from 1
    power: float = 1.0
    x: float = 0.5  # where the player is, across the camera picture


def bosses_of(fights: list[Fight], won: dict[str, bool]) -> list[Boss]:
    """The bosses of all fights in playing order. A boss met again long after it was beaten is a
    rematch: that says nothing about how hard it was the first time."""
    order: dict[str, list[int]] = {}
    for i, f in enumerate(fights):
        order.setdefault(f.boss, []).append(i)
    out = []
    for name, at in order.items():
        kept = [at[0]]
        for a, b in pairwise(at):
            between = {f.boss for f in fights[a + 1 : b]}
            if fights[a].last <= BEATEN and len(between) >= REMATCH:
                break
            kept.append(b)
        out.append(Boss(name, [fights[i] for i in kept], won.get(name, True)))
    return rank(out)


def rank(bosses: list[Boss]) -> list[Boss]:
    """Hardest first, with a tier each. The shares widen when there are only a few bosses."""
    out = sorted(bosses, key=lambda b: -b.score)
    n = len(out)
    shares = (0.08, 0.15, 0.28, 0.45) if n >= 30 else (0.12, 0.27, 0.47, 0.7)
    ends = [max(round(n * s), i + 1) for i, s in enumerate(shares)]
    for i, b in enumerate(out):
        b.rank = i + 1
        b.tier = next((t for t, e in zip(TIERS, ends, strict=False) if i < e), "D")
        if b.tier in "SABC" and b.tries == 1 and i > 0 and b.minutes < 4:
            b.tier = "D"  # beaten at once is easy, however long the list is
    return out


def count(n: int, one: str = "TRY", many: str = "TRIES") -> str:
    return f"{n} {one if n == 1 else many}"


@dataclass(slots=True)
class Edit:
    """The finished plan: what is on screen, what is written, what is heard."""

    shots: list[dict[str, Any]] = field(default_factory=list)
    texts: list[dict[str, Any]] = field(default_factory=list)
    fx: list[tuple[str, float, float]] = field(default_factory=list)
    music: list[dict[str, Any]] = field(default_factory=list)
    chapters: list[tuple[float, str]] = field(default_factory=list)
    at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def shot(self, mode: str, src: str, t: float, d: float, **kw: Any) -> dict[str, Any]:
        d = round(d * FPS) / FPS
        s = {"mode": mode, "src": src, "t": round(max(t, 0.0), 3), "d": d,
             "at": round(self.at, 4), **kw}  # fmt: skip
        self.shots.append(s)
        self.at = round(self.at + d, 4)
        return s

    def text(self, kind: str, s: str, after: float = 0.0, d: float = 2.0, **kw: Any) -> None:
        a = self.at + after
        self.texts.append({"kind": kind, "s": s, "a": round(a, 3), "b": round(a + d, 3), **kw})

    def sound(self, name: str, after: float = 0.0, gain: float = 1.0) -> None:
        self.fx.append((name, round(self.at + after, 3), gain))

    def play(self, key: str) -> None:
        mood, seed, bpm, louder = MUSIC[key]
        self.music.append({"at": self.at, "mood": mood, "seed": seed, "bpm": bpm, "gain": louder})


class Cutter:
    """Writes the edit. `much` is how generous it is: more attempts and moments per boss."""

    def __init__(
        self,
        bosses: list[Boss],
        quotes: dict[str, list[Quote]],
        faces: dict[str, list[Face]],
        cams: dict[str, bool],
        much: float,
    ) -> None:
        self.bosses, self.quotes, self.faces, self.cams = bosses, quotes, faces, cams
        self.much = much
        self.e = Edit()
        self._used: set[tuple[str, int]] = set()

    # ---- one thing at a time

    def _split(self, src: str) -> str:
        return "split" if self.cams.get(src) else "full"

    def _tag(self, b: Boss, number: int | None = None) -> dict[str, Any]:
        line = f"ATTEMPT {number} OF {b.tries}" if number else count(b.tries)
        return {"name": b.name.upper(), "tier": b.tier, "line": line}

    def card(self, b: Boss, sub: str, d: float = 2.4) -> None:
        f = b.fights[0]
        self.e.chapters.append((self.e.at, b.name))
        self.e.text("big", b.name.upper(), 0.05, d - 0.05, sub=sub, tier=b.tier)
        self.e.sound("boom", 0.02, 0.8)
        at = f.start_s + min(7.0, (f.end_s - f.start_s) / 3)
        self.e.shot("full", f.source, at, d, dark=0.45)

    def death(self, b: Boss, n: int, before: float = 1.6, after: float = 0.7, cap: str = "",
              hold: float = 0.0) -> None:  # fmt: skip
        f = b.fights[n - 1]
        d = before + after + hold
        self.e.text("stamp", f"DEATH #{n}", before + 0.05, after + hold)
        if cap:
            self.e.text("cap", cap, 0.1, d - 0.1)
        self.e.sound("hit", before, 0.9)
        if hold:
            self.e.sound("scratch", before + after, 0.6)
        self.e.shot(self._split(f.source), f.source, f.end_s - before, d,
                    tag=self._tag(b, n), punch=before, freeze=hold)  # fmt: skip

    def row(self, b: Boss, numbers: list[int], d: float, cap: str = "") -> None:
        """One failed try after another, each on its last moment."""
        if cap and numbers:
            self.e.text("cap", cap, 0.1, max(len(numbers) * d - 0.1, 0.8))
        for n in numbers:
            f = b.fights[n - 1]
            self.e.sound("tick", 0.62 * d, 0.7)
            self.e.shot(self._split(f.source), f.source, f.end_s - 0.62 * d, d,
                        tag=self._tag(b, n), punch=0.62 * d)  # fmt: skip

    def almost(self, b: Boss, before: float = 3.0) -> None:
        """The loss that hurt most: how little the boss had left."""
        if b.closest > 0.4 or not b.losses:
            return
        n = min((i for i, f in enumerate(b.losses) if f.low > 0), key=lambda i: b.losses[i].low) + 1
        f = b.fights[n - 1]
        self.e.text("left", f"{max(1, round(f.low * 100))}% LEFT", before + 0.1, 1.8, tier=b.tier)
        self.e.sound("heart", 0, 0.8)
        self.e.sound("boom", before + 0.1, 0.8)
        self.e.shot(self._split(f.source), f.source, f.end_s - before, before + 2.0,
                    tag=self._tag(b, n), punch=before, freeze=1.1)  # fmt: skip

    def said(self, b: Boss, i: int) -> bool:
        lines = self.quotes.get(b.name, [])
        if i >= len(lines):
            return False
        q = lines[i]
        before, after = 0.6, 0.7
        d = q.end_s - q.start_s + before + after
        n = next((k + 1 for k, f in enumerate(b.fights) if f.source == q.source
                  and f.start_s - 5 < q.start_s < f.end_s + 20), None)  # fmt: skip
        self.e.text("quote", f"\u201c{q.text}\u201d", before - 0.05, d - before, meaning=q.meaning)
        self.e.shot(self._split(q.source), q.source, q.start_s - before, d,
                    tag=self._tag(b, n), loud=True)  # fmt: skip
        return True

    def face(self, b: Boss, i: int, d: float = 1.9, cap: str = "") -> bool:
        got = self.faces.get(b.name, [])
        if i >= len(got):
            return False
        x = got[i]
        if cap:
            self.e.text("cap", cap, 0.15, d - 0.15)
        self.e.sound("whoosh", -0.1, 0.5)
        self.e.shot("face", x.source, x.t - 0.2, d, x=round(x.x, 3))
        return True

    def win(self, b: Boss, before: float = 2.6, after: float = 2.4) -> None:
        f = b.fights[-1]
        if not b.won:
            if f.low > BEATEN:  # nearly empty: it may well have fallen, so nothing is claimed
                self.e.text("cap", "NO WIN ON STREAM", before, after)
            self.e.shot(self._split(f.source), f.source, f.end_s - before, before + after,
                        tag=self._tag(b, b.tries), punch=before)  # fmt: skip
            return
        self.e.sound("win", before + 0.1, 0.8)
        self.e.shot("full", f.source, f.end_s - before, before + after, punch=before, bright=True)

    def verdict(self, b: Boss, d: float = 2.8) -> None:
        f = b.fights[-1]
        self.e.text("verdict", b.name.upper(), 0.0, d, tier=b.tier, rank=b.rank, tries=b.tries,
                    minutes=max(1, round(b.minutes)),
                    closest=None if b.closest >= 1 else max(1, round(b.closest * 100)))  # fmt: skip
        self.e.sound("stamp", 0.55, 1.0)
        self.e.shot("blur", f.source, f.end_s - 4, d)

    def tier(self, t: str, f: Fight, d: float = 2.4) -> None:
        self.e.chapters.append((self.e.at, f"{t} tier"))
        self.e.play(t)
        self.e.text("tier", t, 0.0, d, sub=SAID[t])
        self.e.sound("riser", -0.9, 0.6)
        self.e.sound("boom", 0.02, 1.1)
        self.e.shot("blur", f.source, f.start_s + 5, d)

    # ---- parts

    def _pick(self, b: Boss, k: int, skip: set[int]) -> list[int]:
        """k failed tries spread over all of them, in order."""
        free = [i + 1 for i in range(len(b.losses)) if i + 1 not in skip]
        if len(free) <= k:
            return free
        return [free[round(i * (len(free) - 1) / max(k - 1, 1))] for i in range(k)]

    def hook(self) -> None:
        e, top = self.e, self.bosses[0]
        e.play("hook")
        others = [b for b in self.bosses[1:] if b.losses][:4] or [top]
        shots = [(b, n) for b in others for n in self._pick(b, 2, set())][:6]
        shots = sorted(shots, key=lambda x: x[1])[:6]
        beat = 0.8
        total = sum(b.tries for b in self.bosses)
        hours = sum(b.minutes for b in self.bosses) / 60
        time = f"{round(hours)} HOURS" if hours >= 2 else f"{round(hours * 60)} MINUTES"
        lines = [count(len(self.bosses), "BOSS", "BOSSES"), count(total), f"{time} OF BOSS FIGHTS"]
        for i, (b, n) in enumerate(shots):
            if i % 2 == 0 and i // 2 < 3:
                e.text("big", lines[i // 2], 0.0, beat * min(2, len(shots) - i), plain=True)
            f = b.fights[n - 1]
            e.sound("hit", 0.45, 0.7)
            e.shot("full", f.source, f.end_s - 0.45, beat, punch=0.45)
        if top.tries >= 5:  # who it was stays open
            f = top.fights[len(top.fights) // 3]
            e.text("big", "ONE BOSS TOOK", 0.1, 3.0, sub=count(top.tries), tier="S")
            e.sound("boom", 0.1, 1.0)
            e.sound("heart", 0.6, 0.8)
            e.shot("hide", f.source, f.end_s - 6, 3.2)
        f = self.bosses[-1].fights[0]
        e.text("title", "EVERY BOSS", 0.0, 3.2, sub="RANKED BY HOW MUCH I SUFFERED")
        e.sound("stamp", 0.3, 1.1)
        e.shot("blur", f.source, f.start_s + 2, 3.2)
        e.text("rules", "HOW THIS WORKS", 0.0, 4.8)
        e.sound("whoosh", 0, 0.6)
        e.shot("blur", f.source, f.start_s + 6, 4.8)

    def easy(self, own: list[Boss]) -> None:
        self.tier("D", own[0].fights[0])
        beat = 60 / MUSIC["D"][2]
        d = beat * (2 if self.much < 1.3 or len(own) > 12 else 4)
        most = max(b.tries for b in own)
        said = "ONE TRY EACH" if most == 1 else f"NONE TOOK MORE THAN {count(most)}"
        self.e.text("cap", said, 0.2, min(3 * d, len(own) * d) - 0.2)
        for b in sorted(own, key=lambda b: -b.rank):
            f = b.fights[-1]
            self.e.sound("tick", 0.55 * d, 0.45)
            self.e.text("tag", "", 0.0, d, **{"tag": self._tag(b)})
            self.e.shot("full", f.source, f.end_s - 0.55 * d, d, punch=0.55 * d)

    def _line(self, b: Boss, i: int) -> str:
        """One true sentence about a boss of the lower tiers."""
        lost, mins = len(b.losses), max(1, round(b.minutes))
        said = []
        if b.closest < 0.2:
            said.append(f"IT HAD {max(1, round(b.closest * 100))}% LEFT. I STILL LOST.")
        if lost > 1:
            said.append(f"BEAT ME {lost} TIMES")
        said.append(f"{count(b.tries)} IN {count(mins, 'MINUTE', 'MINUTES')}")
        if b.streams > 1:
            said.append(f"IT TOOK {b.streams} STREAMS")
        return said[i % len(said)]

    def annoying(self, own: list[Boss]) -> None:
        self.tier("C", own[0].fights[0])
        beat = 60 / MUSIC["C"][2]
        d = beat * (4 if self.much < 0.7 else 6)
        for i, b in enumerate(sorted(own, key=lambda b: -b.rank)):
            if b.losses and i % 3 == 1 and self.much >= 0.7:
                self.death(b, 1, 0.95, 0.75, hold=0.6)
            f = b.fights[-1]
            self.e.text("tag", "", 0.0, d, **{"tag": self._tag(b)})
            self.e.text("cap", self._line(b, i), 0.2, d - 0.2)
            self.e.sound("hit", 0.65 * d, 0.6)
            self.e.shot("full", f.source, f.end_s - 0.65 * d, d, punch=0.65 * d)

    def hurting(self, own: list[Boss]) -> None:
        self.tier("B", own[0].fights[0])
        for i, b in enumerate(sorted(own, key=lambda b: -b.rank)):
            if i == max(4, len(own) // 2):
                self.e.play("B2")
            mins = max(1, round(b.minutes))
            self.card(b, count(b.tries) if i % 2 else f"{count(b.tries)}. {mins} MIN.", 2.1)
            self.row(b, self._pick(b, max(1, round(3.5 * self.much)), set()), 0.8)
            self.said(b, 0)
            if self.much >= 0.6:
                self.almost(b, 2.6)
            self.win(b, 2.2, 2.0)
            if self.much >= 1 and self.faces.get(b.name) and i % 2 == 0:
                self.face(b, 0, 1.8)

    def hard(self, b: Boss) -> None:
        """A boss of the A or S tier, with its own story."""
        more = f" {count(b.streams, 'STREAM', 'STREAMS')}." if b.streams > 1 else ""
        self.card(b, f"{count(b.tries)}.{more}" if more else count(b.tries))
        big = b.tier == "S"
        k = max(2, round((8 if big else 5) * self.much))
        seen: set[int] = set()
        if b.losses:
            self.death(b, 1)
            seen.add(1)
        run = self._pick(b, k, seen)
        half = (len(run) + 1) // 2
        self.row(b, run[:half], 0.68)
        self.said(b, 0)
        self.face(b, 0)
        self.row(b, run[half:], 0.6, "AGAIN. AND AGAIN." if big and len(run) > 5 else "")
        if self.much >= 0.6:
            self.said(b, 1)
        self.almost(b)
        if big and self.much >= 0.8:
            self.face(b, 1)
        self.win(b)
        if big and self.much >= 1.0:
            self.said(b, 2)
        self.verdict(b)

    def first(self, b: Boss) -> None:
        """The hardest one: kept back until now, then told in full."""
        e = self.e
        e.play("wait")
        f = b.fights[0]
        e.text("big", "ONE LEFT.", 0.3, 2.4)
        e.sound("heart", 0, 1.0)
        e.shot("black", f.source, f.start_s, 2.8)
        facts = [count(b.tries)]
        if b.minutes >= 60:
            facts.insert(0, f"{round(b.minutes / 60, 1):g} HOURS OF FIGHTING")
        if b.streams > 1:
            facts.insert(0, f"{b.streams} STREAMS")
        for i, line in enumerate(facts):
            x = b.fights[(i * len(b.fights)) // max(len(facts), 1)]
            e.text("big", line, 0.1, 1.9, plain=True)
            e.sound("boom", 0.1, 0.8)
            if i == len(facts) - 1:
                e.sound("riser", 0.8, 0.8)
            e.shot("hide", x.source, x.start_s + 12, 2.0)
        e.play("first")
        self.card(b, "MY HARDEST BOSS", 3.2)
        if b.losses:
            self.death(b, 1)
        k = max(4, round(24 * self.much))
        run = self._pick(b, k, {1})
        parts = run
        size = max(3, len(parts) // 4)
        for i in range(0, len(parts), size):
            self.row(b, parts[i : i + size], 0.5)
            q = i // size
            if q % 2 == 0:
                self.said(b, q // 2)
            else:
                n = parts[min(i + size, len(parts)) - 1]
                self.face(b, q // 2, 2.0, f"TRY {n}. STILL HERE." if n > 9 else "")
        self.almost(b, 3.6)
        self.win(b, 4.0, 4.5)
        if not self.said(b, 2):
            self.face(b, 2, 2.4)
        self.verdict(b, 3.4)

    def reveal(self) -> None:
        e, f = self.e, self.bosses[0].fights[-1]
        e.chapters.append((e.at, "The full tier list"))
        e.play("list")
        shown = [t for t in "DCBAS" if any(b.tier == t for b in self.bosses)]
        times = [0.6 + 2.4 * i for i in range(len(shown))]
        last = times[-1] + 3.0
        e.text("list", "", 0.0, last + 6.4, rows=list(zip(shown, times, strict=True)), first=last)
        for t in times:
            e.sound("stamp", t, 1.0)
        e.sound("riser", last - 1.2, 0.9)
        e.sound("boom", last, 1.2)
        e.shot("list", f.source, f.start_s, last + 6.4)
        f = self.bosses[0].fights[-1]
        e.text("big", "WHICH BOSS BROKE YOU?", 0.1, 4.2, sub="TELL ME IN THE COMMENTS", tier="S")
        e.shot("full", f.source, f.end_s + 3, 4.4, dark=0.2)

    def make(self) -> Edit:
        self.hook()
        for t in "DCBAS":
            own = [b for b in self.bosses if b.tier == t and b.rank > 1]
            if not own:
                continue
            if t in "DC":
                (self.easy if t == "D" else self.annoying)(own)
            elif t == "B":
                self.hurting(own)
            else:
                self.tier(t, own[0].fights[0])
                for i, b in enumerate(sorted(own, key=lambda b: -b.rank)):
                    if i and i % 2 == 0:
                        self.e.play("A2" if t == "A" else ("S2", "S3", "S4")[(i // 2 - 1) % 3])
                    self.hard(b)
        self.first(self.bosses[0])
        self.reveal()
        return self.e


def plan(
    bosses: list[Boss],
    quotes: dict[str, list[Quote]],
    faces: dict[str, list[Face]],
    cams: dict[str, bool],
    minutes: float,
) -> Edit:
    """The edit closest to the length asked for. Few bosses make a shorter video than that: no
    try is stretched to fill the time."""
    best: Edit | None = None
    for step in range(5, 45):
        e = Cutter(bosses, quotes, faces, cams, step / 20).make()
        if best is None or e.at <= minutes * 60 * 1.04:
            best = e
        else:
            break
    assert best is not None
    return best


def used(e: Edit, fights: list[Fight]) -> list[Fight]:
    """The fights whose ending is on screen: those have to be exact."""
    out = []
    for f in fights:
        for s in e.shots:
            if s["src"] == f.source and s["t"] < f.end_s + 1 and s["t"] + s["d"] > f.end_s - 1:
                out.append(f)
                break
    return out


def describe(bosses: list[Boss], e: Edit, game: str) -> tuple[str, str]:
    """Title and description. The hardest boss isn't given away."""
    total = sum(b.tries for b in bosses)
    hours = sum(b.minutes for b in bosses) / 60
    what = f"{game} Boss" if game else "Boss"
    title = f"I Ranked Every {what} by How Much I Suffered"[:100]
    top = bosses[0]
    lines = [
        f"{count(len(bosses), 'boss', 'bosses')}. {count(total, 'try', 'tries')}. "
        f"{hours:.1f} hours of boss fights. One boss took {count(top.tries, 'try', 'tries')}.",
        "",
        "Ranked by how many tries each boss took me, how long I fought it and how often I lost at "
        "the last moment. All from my own streams.",
        "",
        "Which boss broke you? Tell me in the comments.",
        "",
        "CHAPTERS",
        "0:00 Intro",
    ]
    last = 0.0
    for at, name in e.chapters:
        if at - last < 10:  # YouTube wants ten seconds at least
            continue
        said = "The hardest one" if name == top.name else name
        lines.append(f"{int(at // 60)}:{int(at % 60):02d} {said}")
        last = at
    tag = "".join(w.capitalize() for w in "".join(
        c if c.isalnum() else " " for c in game).split())  # fmt: skip
    lines += ["", " ".join(f"#{t}" for t in (tag, "TierList", "BossFight") if t)]
    return title, "\n".join(lines)
