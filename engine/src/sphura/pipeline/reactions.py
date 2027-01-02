"""Moments people share: what the streamer said, and what the game did to him right after.

Loud hits and fast motion say little about that. A line does: "he'll die, he'll die" and then he
dies himself, "God of War was so easy" from the ground, "don't tell me there is a phase three".
Everything here reads the transcript, the deaths and the picture signals of the analysis, so
nothing is decoded and any game works."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

SURE = 0.55  # below this a line is too uncertain to be shown
GAP_S, MOST_S = 6.0, 26.0  # lines this close belong together; the longest stretch of lines
LEAD_S = 4.0  # shown before he dies
JINX_S = 16.0  # a claim is answered by the game within this long
AFTER_S = 14.0  # a line this soon after a death is about it
SHORTEST, LONGEST = 8.0, 32.0
DARK = 0.12  # a frame this much darker than usual: the screen went black

# What a line is, by how people talk. The first that fits counts. Romanised Hindi is as Whisper
# spells it.
KINDS: tuple[tuple[str, float, str], ...] = (
    ("fear", 3.1, r"don'?t tell me|not another|(?:phase|round) (?:two|three|four|2|3|4)"),
    ("claim", 3.0,
     r"he'?ll die|he(?:'s| is) dead|not (?:gonna|going to) die|(?:is|was|so|too|very) easy|easy"
     r"|got (?:this|him)|one (?:more )?hit|last (?:hit|one)|let'?s finish|finish him"
     r"|we(?:'re| are) (?:good|safe)|no problem|mar (?:gaya|jaega|jata)|khatm|asani se"),
    ("fear", 2.6,
     r"i'?m dead|i(?:'m| am) (?:gonna|going"
     r" to) die|no,? no,? no|please,? please|not again|wait,? wait|i(?:'m| am) scared"),
    ("denial", 2.4,
     r"i (?:literally |almost )?had (?:him|it)|how (?:is|did|does|many)|why (?:did|didn'?t|am|is|"
     r"are|do|can'?t)|almost|i(?:'m| am) (?:bad|sick)|think i am bad|not my fault|the game is|lag"
     r"|cheat|unfair|i hate|i give up|tried so hard|he died|almoost"),
    ("shock", 2.0,
     r"what the|what (?:is|was) (?:this|that)|oh my|no way|holy|are you (?:serious|kidding|good)"
     r"|where did|what are you|kya (?:hai|tha|cheej|kar)|arey|ye kya"),
)  # fmt: skip
CASUAL = re.compile(
    r"\b(?:bro|bruh|guys|man|bhai|yaar|yeah|okay|ok|shit|fuck\w*|damn|hell|dude|gonna|wanna|i'm"
    r"|he's|let's|don't|can't|please)\b", re.I)  # fmt: skip
CLEAR = re.compile(r"\b(?:what|dead|bro|easy|how|why|holy|boss|phase)\b", re.I)
SCRAPS = {"on", "and", "so", "is", "to", "but", "or", "the", "of", "in", "oh", "ah"}
SWEAR = re.compile(r"\b(f)uck(\w*)|\b(s)hit|\b(b)itch|\bchutiya\w*|\bharaam\w*|\bbc\b|\bmc\b", re.I)
HOOKS = {
    "claim": "Famous last words",
    "fear": "He knew",
    "denial": "Still not over it",
    "shock": "Did not see that coming",
}


@dataclass(slots=True)
class Said:
    a: float
    b: float
    text: str
    sure: float = 1.0
    lang: str = "en"
    words: list[tuple[str, float, float]] = field(default_factory=list)


@dataclass(slots=True)
class Moment:
    a: float  # the stretch of the recording to show
    b: float
    kind: str
    quote: str
    at: float  # when the quote is said
    fell: float | None  # when he died, if he did
    score: float
    lines: list[Said]
    hook: str = ""
    turn: float = 0.0  # when the face matters most

    @property
    def id(self) -> str:
        return f"said{round(self.at)}"

    def placed(self, fell: float, end: float) -> Moment:
        """The same moment once it is known when he died."""
        if fell <= self.at:
            a, b = fell - LEAD_S, self.b
        else:
            a, b = min(self.a, self.at - 3.0), max(self.b, fell + 4.5)
        if b - a > LONGEST:  # the silence in between is cut out anyway
            b = max(a + LONGEST, self.at + 4.0)
        return replace(self, a=round(max(a, 0.0), 2), b=round(min(b, end), 2), fell=fell,
                       hook=hook_of(self.kind, self.quote, fell, self.at),
                       turn=max(fell + 1.5, self.at))  # fmt: skip

    @property
    def swears(self) -> bool:
        return any(SWEAR.search(s.text) for s in self.lines)


def hook_of(kind: str, quote: str, fell: float | None, at: float) -> str:
    """The words on the first seconds. What he says from the ground is the best tease of all:
    it is read while he still fights."""
    n = len(quote.split())
    if fell is not None and fell <= at and kind in ("claim", "denial") and 3 <= n <= 8:
        return f"\u201c{quote.rstrip('.,')}\u201d"
    if kind == "fear" and fell is None:
        return "Please, not this"
    return HOOKS[kind]


def wanted(x: Said, best: Said) -> bool:
    """Whether a line belongs to the joke, or is just talk around it."""
    near = x.b > best.a - 4 and x.a < best.b + 4
    return x is best or bool(kind_of(x.text)[0]) or (near and x.lang == best.lang)


def polite(text: str) -> str:
    """Swear words with stars, so a title or caption never holds a post back."""
    return SWEAR.sub(lambda m: m.group(0)[0] + "*" * max(len(m.group(0)) - 1, 2), text)


def kind_of(text: str) -> tuple[str, float]:
    low = text.lower().replace("\u2019", "'")
    for name, worth, pattern in KINDS:
        if re.search(rf"(?<![a-z])(?:{pattern})(?![a-z])", low):
            return name, worth
    return "", 0.0


def mine(s: Said) -> bool:
    """Whether the streamer said it, not somebody in the game: characters don't talk like this."""
    n = len(s.text.split())
    if s.sure < SURE or n > 18:
        return False
    if s.lang == "hi" and s.sure >= 0.7:
        return True
    return bool(CASUAL.search(s.text)) or (n <= 9 and bool(kind_of(s.text)[0]))


def short(text: str) -> str:
    """A line without what Whisper heard twice: "I'm dead, I'm dead, I'm dead" stays at two."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?,])\s+", text.strip()) if p.strip()]
    out: list[str] = []
    for p in parts:
        key = re.sub(r"\W", "", p.lower())
        if sum(re.sub(r"\W", "", q.lower()) == key for q in out) < 2:
            out.append(p)
    return " ".join(out).strip(" ,")


def quote_of(text: str) -> str:
    """The part of a line that carries it, without the scrap of a sentence before it."""
    parts = [p for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p]
    if len(text.split()) > 9 and len(parts) > 1:
        n = max(range(len(parts)), key=lambda i: kind_of(parts[i])[1])
        text = parts[n]
    low = text.lower().replace("\u2019", "'")
    for _, _, pattern in KINDS:
        if m := re.search(rf"(?<![a-z])(?:{pattern})(?![a-z])", low):
            before = text[: m.start()].split()
            text = text[m.start() :] if len(before) == 1 and before[0].lower() in SCRAPS else text
            break
    words = short(text).split()
    said = " ".join(words[:11]).strip(" ,")
    return said[:1].upper() + said[1:]


def darks(bright: Any, hop: float) -> list[float]:
    """When the picture went black for a moment, as games do after a death."""
    if bright is None or not len(bright):
        return []
    x = np.asarray(bright, float)
    low = x < DARK * max(float(np.median(x)), 1e-6)
    starts = np.flatnonzero(low & ~np.r_[False, low[:-1]])
    return [float(i * hop) for i in starts if low[i : i + 2].all()]


def _fall(deaths: Sequence[float], dark: Sequence[float], a: float, b: float) -> float | None:
    """The death around these lines. A black screen follows a death by some seconds."""
    near = [d for d in deaths if a - AFTER_S <= d <= b + JINX_S]
    if near:
        return min(near, key=lambda d: abs(d - (a + b) / 2))
    after = [d for d in dark if a - 6 <= d <= b + JINX_S]
    return after[0] - 4.0 if after else None


def find(
    said: list[Said], deaths: Sequence[float], loud: Any, bright: Any, hop: float, end: float
) -> list[Moment]:
    """Every moment of a recording worth a look, best first."""
    own = [s for s in said if mine(s)]
    dark = darks(bright, hop)
    out: list[Moment] = []
    k = 0
    while k < len(own):
        g = [own[k]]
        while (k + 1 < len(own) and own[k + 1].a - g[-1].b < GAP_S
               and own[k + 1].b - g[0].a < MOST_S):  # fmt: skip
            k += 1
            g.append(own[k])
        k += 1
        told = [(s, *kind_of(s.text)) for s in g]
        told = [(s, n, w * (0.55 + 0.45 * s.sure)) for s, n, w in told if n]
        if not told:
            continue
        fell = _fall(deaths, dark, g[0].a, g[-1].b)
        sure_fall = fell is not None and any(abs(d - fell) < 0.1 for d in deaths)

        def worth(x: tuple[Said, str, float], fell: float | None = fell,
                  proven: bool = sure_fall) -> float:  # fmt: skip
            s, name, w = x
            w *= 1.0 if len(s.text.split()) <= 9 else 0.85
            w *= 0.88 if name == "shock" and len(s.text.split()) <= 3 else 1.0
            w *= 0.88 if SWEAR.search(s.text) else 1.0
            w *= 1.0 if s.lang == "hi" or CASUAL.search(s.text) or proven else 0.9
            if name == "claim":  # a claim is only funny when the game disagrees
                if fell is None:
                    return 0.6
                gap = fell - s.a
                hit = -AFTER_S < gap < JINX_S
                return w * (1.0 if hit and proven else 0.75 if hit else 0.3)
            if name in ("denial", "fear") and fell is None:
                return w * 0.85
            return w

        best = max(told, key=worth)
        s, name, _ = best
        talk = {re.sub(r"\W", "", x.text.lower()) for x, _, _ in told}
        level = 0.0
        if loud is not None and len(loud):
            i, j = int(g[0].a / hop), int(g[-1].b / hop) + 1
            level = float(np.clip(np.max(loud[i:j], initial=0.0), 0, 20)) / 20
        rush = max(len(x.text.split()) - len(set(x.text.lower().split())) for x in g)
        score = worth(best) + 0.35 * min(len(talk) - 1, 3) + 0.12 * min(rush, 6) + 0.6 * level
        if s.lang == "hi" and not CLEAR.search(s.text):
            score -= 1.0  # Whisper spells Hindi loosely: hard to caption, hard to follow
        a, b = g[0].a - 4.5, g[-1].b + 1.8
        if fell is not None:
            if fell <= s.a:  # said from the ground: show how he got there
                a = fell - LEAD_S
            else:  # said before it: stay until it happened and the face showed it
                a, b = max(s.a - 5.0, a), max(fell + 5.5, b)
        if b - a > LONGEST:
            a = max(a, min(s.a - 7.0, (fell - LEAD_S) if fell is not None else s.a - 7.0))
            b = min(b, a + LONGEST)
        a, b = max(a, 0.0), min(b, end)
        if b - a < SHORTEST or not a < s.a < b:
            continue
        turn = max(fell + 1.5, s.a) if fell is not None else s.b
        out.append(Moment(round(a, 2), round(b, 2), name, quote_of(s.text), s.a, fell,
                          round(score, 3),
                          [x for x in g if x.b > a and x.a < b and wanted(x, s)],
                          hook_of(name, quote_of(s.text), fell, s.a), turn))  # fmt: skip
    out.sort(key=lambda m: -m.score)
    kept: list[Moment] = []
    for m in out:  # one Short per stretch
        if all(m.b <= x.a or m.a >= x.b for x in kept):
            kept.append(m)
    return kept
