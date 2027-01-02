"""One creative prompt, told as a film: what was asked for, what the footage holds, and the
treatment that turns the second into the first.

Nothing here knows a particular video. A treatment is a list of beats; each beat has a job in
the story (hook, near miss, climb...) and points at real takes. The local AI writes it from the
prompt and the footage; without an AI, `draft` builds one from what the footage proves. Code
checks every claim, then `cut` gives each beat its length, its framing and its place on the
beat of the music."""

from __future__ import annotations

import itertools
import json
import logging
import random
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from sphura.pipeline.scriptwriter import _NOT, _STALE, _WIN, FREE_NUMBERS, numbers_in
from sphura.ports.ai import LLMProvider, LLMRequest

log = logging.getLogger(__name__)
MANY_FALLS = 15  # above this a count says more about the player than about the boss
LONGEST_S = 175.0  # a Short may last three minutes
REPAIRS = 2


# ---------------------------------------------------------------- what was asked


@dataclass(frozen=True, slots=True)
class Tone:
    label: str
    pace: float  # below 1 cuts faster
    palette: str  # the score's instruments (see cinescore)
    serious: bool = True
    about: str = ""


TONES: dict[str, Tone] = {
    "cinematic": Tone("Cinematic", 1.0, "cinematic", about="weight, silence, one clear idea"),
    "rivalry": Tone(
        "Rivalry",
        0.95,
        "cinematic",
        about="two opponents; one line or number that keeps coming back and is answered at the end",
    ),
    "comeback": Tone("Comeback", 0.95, "cinematic", about="losing, nearly winning, then winning"),
    "epic": Tone("Epic victory", 0.85, "epic", about="scale and momentum, straight to the fight"),
    "dark": Tone("Dark", 1.1, "dark", about="dread; the game is winning"),
    "funny": Tone(
        "Funny", 0.8, "playful", False, "a straight face, a setup, a hard cut on the punchline"
    ),
    "fail": Tone("Unexpected fail", 0.8, "playful", False, "confidence, then disaster"),
    "hype": Tone("Trend edit", 0.7, "epic", False, "fast, on the beat, one mechanic repeated"),
    "story": Tone("Story", 1.05, "cinematic", about="a small true story, told in order"),
}
_TONE_WORDS = (
    ("rivalry", r"rival|revenge|nemesis|grudge|personal battle"),
    (
        "comeback",
        r"comeback|come back|failures?.*(win|victor|beat|defeat)|determin|persever|"
        r"never g[ai]ve up|journey",
    ),
    ("fail", r"\bfails?\b|disaster|unexpected|goes wrong|embarrass"),
    ("funny", r"funny|comed|laugh|meme|hilarious|joke|silly"),
    ("hype", r"trend|hype|edit audio|tiktok|phonk|montage|fast"),
    ("dark", r"dark|horror|scary|creepy|dread|hopeless"),
    ("epic", r"epic|legendary|badass|victory|boss kill|destroy"),
    ("cinematic", r"cinematic|emotional|beautiful|film|movie"),
    ("story", r"story|tell|narrat"),
)


@dataclass(slots=True)
class Brief:
    prompt: str
    tone: str = "cinematic"
    length: tuple[float, float] | None = None  # None: as long as the story carries
    narrator: bool = False
    slow: bool | None = None  # slow motion: asked for, forbidden, or SPHURA's call
    cam: bool = True
    text: bool = True
    music: bool = True
    count: bool = True  # the small facts: which attempt, the boss's health
    take: int = 0  # another take of the same wish opens and ends differently
    dropped: list[str] = field(default_factory=list)  # why the AI's edit wasn't used
    stretch: float = 1.0  # slower than the tone's own pace, to reach a length asked for
    best: bool = False  # only what went well: no deaths, no frustration
    focus: list[str] = field(default_factory=list)  # a boss, a place, a moment
    must: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    change: str = ""  # what to do differently from the version before
    before: dict[str, Any] | None = None  # that version's treatment
    # Versions of the same wish made earlier: {"treatment", "shown": [[stream, from, to]]}
    others: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            k: getattr(self, k)
            for k in (
                "prompt",
                "tone",
                "length",
                "narrator",
                "slow",
                "cam",
                "text",
                "music",
                "focus",
                "must",
                "avoid",
                "change",
            )
        }


_NO = r"(?:no|without|skip|remove|don'?t (?:use|want|show|add)|drop(?: the)?)\s+(?:any |the |my )?"
_S = r"(?:s\b|secs?\b|seconds?\b)"


_BEST = (
    r"\b(?:good|best|coolest|cleanest|greatest)\s+(?:\w+\s+)?(?:moments|hits|parts|bits|plays)\b"
    r"|\bhighlights?\b"
)


def time_in(prompt: str) -> float | None:
    """The second of the recording a request points at: "at 1:09:58", "1hr 9mins", "at 55:36"."""
    p = prompt.lower()
    if m := re.search(r"\b(\d{1,2}):([0-5]\d):([0-5]\d)\b", p):
        return int(m[1]) * 3600.0 + int(m[2]) * 60 + int(m[3])
    if m := re.search(
        r"\b(\d{1,2})\s*h(?:rs?|ours?)?\s*(?:and\s*)?(\d{1,2})\s*m(?:ins?|inutes?)?\b", p
    ):
        return int(m[1]) * 3600.0 + int(m[2]) * 60
    if m := re.search(
        r"\b(?:at|from|around|near)\s+(\d{1,3}):([0-5]\d)\b(?!\s*(?:ratio|format))", p
    ):
        return int(m[1]) * 60.0 + int(m[2])
    return None


def boss_in(prompt: str) -> str:
    """The name a request gives the boss, by its capitals."""
    name = r"([A-Z][\w'\u2019-]*(?:\s+(?:of\s+|the\s+)?[A-Z][\w'\u2019-]*)*)"
    m = re.search(r"\b(?:[Mm]y|[Tt]he|against|[Bb]eat|only|with|vs\.?)\s+" + name, prompt)
    return m[1] if m else ""


def read_brief(prompt: str, options: dict[str, Any] | None = None, change: str = "") -> Brief:
    """What the words say outright. The AI may add to it (`ask_brief`) but not contradict it."""
    o = options or {}
    text = f"{prompt}\n{change}".lower()
    b = Brief(prompt.strip(), change=change.strip())
    b.tone = next((k for k, p in _TONE_WORDS if re.search(p, text)), "cinematic")
    if str(o.get("tone") or "") in TONES:
        b.tone = str(o["tone"])
    if m := re.search(rf"(\d{{2,3}})\s*(?:-|\u2013|to)\s*(\d{{2,3}})[\s-]*{_S}", text):
        b.length = (float(m[1]), float(m[2]))
    elif m := re.search(
        rf"(under|below|max(?:imum)?|at most|up to)?\s*(\d{{2,3}})[\s-]*{_S}", text
    ):
        n = float(m[2])
        b.length = (n * 0.6, n) if m[1] else (n * 0.88, n * 1.08)
    if o.get("length"):
        lo, _, hi = str(o["length"]).partition("-")
        b.length = (float(lo), float(hi or lo))
    if b.length:
        b.length = (max(8.0, min(b.length)), min(LONGEST_S, max(b.length)))
    b.narrator = bool(o.get("narrator")) or bool(
        re.search(r"narrat(?:ed|or|ion)|voice[- ]?over", text)
        and not re.search(_NO + r"(?:narrat|voice)", text)
    )
    if re.search(_NO + r"slow[- ]?mo", text) or re.search(r"no artificial slow", text):
        b.slow = False
    elif re.search(r"slow[- ]?mo", text):
        b.slow = True
    b.cam = not re.search(_NO + r"(?:face ?cam|webcam|camera|face)", text)
    b.text = not re.search(_NO + r"(?:text|captions?|words)", text)
    b.count = b.text and not re.search(_NO + r"(?:counters?|numbers?|health|hp)", text)
    b.music = not re.search(_NO + r"(?:music|score|soundtrack)", text)
    b.best = bool(
        re.search(_BEST, text)
        or re.search(_NO + r"(?:deaths?|failures?|dying)\b(?! (?:count|number|tag|text))", text)
    )
    return b


_T = {"type": "string"}
_L = {"type": "array", "items": _T}


def _schema(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props)}


def ask_brief(llm: LLMProvider, b: Brief, known: list[str]) -> Brief:
    """Lets the AI read between the lines: the tone, who or what it is about, what to avoid."""
    schema = _schema(
        {"tone": {"type": "string", "enum": list(TONES)}, "focus": _L, "must": _L, "avoid": _L}
    )
    got = _ask(
        llm,
        "You read a creator's request for a gaming video and note what they want.",
        f"REQUEST\n{b.prompt}\n{b.change}\n\nTones: "
        + "; ".join(f"{k} = {t.about or t.label}" for k, t in TONES.items())
        + f"\nBosses and names in the footage: {', '.join(known) or 'unknown'}\n\n"
        "tone: the one that fits the request best. focus: bosses, places or people named in "
        "the request (as spelled in the footage). must / avoid: things they insist on or "
        "forbid, one short phrase each. Leave a list empty when nothing was said.",
        schema,
        500,
        0.0,
    )
    if got.get("tone") in TONES:
        b.tone = str(got["tone"])
    for k in ("focus", "must", "avoid"):
        setattr(b, k, [str(x)[:90] for x in got.get(k) or [] if str(x).strip()][:6])
    return b


# ---------------------------------------------------------------- what the footage holds


@dataclass(slots=True)
class Take:
    """One usable stretch of one recording. Times are seconds of that recording."""

    id: str
    kind: str  # fall | strike | danger | words | walk | face | win | moment | gag
    src: str  # the stream (project) it is from
    t: float  # the instant that matters
    a: float  # it may be shown from here
    b: float  # to here
    text: str  # what happens, true and plain
    number: int = 0  # which fall
    hp: float | None = None  # the boss's health left, 0-1
    power: float = 1.0  # how hard it hits, against ordinary play
    quote: str = ""  # said on screen
    quote_at: float = 0.0
    seen: str = ""  # what the picture shows
    up: bool = False  # a face after a win
    dealt: float = 0.0  # share of the boss's health this blow took


@dataclass(slots=True)
class Material:
    takes: list[Take] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    numbers: set[int] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    boss: str = ""
    falls: int = 0  # all of them, also those with no usable picture
    won: bool = False
    beside: bool = False  # room next to the camera for a number
    best: bool = False  # only what went well is offered
    many: bool = False  # so many falls that the count is kept out of the video
    began: float = 0.0  # where the winning attempt starts, and its health bar second by second
    health: list[float] = field(default_factory=list)

    def of(self, *kinds: str) -> list[Take]:
        return [t for t in self.takes if t.kind in kinds]

    def get(self, i: str) -> Take | None:
        return next((t for t in self.takes if t.id == i), None)

    def quotes(self) -> list[tuple[str, int]]:
        """What is said on screen, most repeated first."""
        n = Counter(t.quote for t in self.takes if t.quote)
        return n.most_common()

    def text(self) -> str:
        rows = []
        hard = sorted((t.power for t in self.takes if t.kind != "face"), reverse=True)
        big = hard[len(hard) // 5] if hard else 0.0
        for t in self.takes:
            bits = [t.text]
            if t.hp is not None:
                bits.append(f"boss has {round(t.hp * 100)}% health left")
            if t.kind != "face" and t.power >= big:
                bits.append("one of the hardest hits")
            if t.quote:
                bits.append(f"on-screen line: \u201c{t.quote}\u201d")
            if t.seen:
                bits.append(f"picture: {t.seen}")
            rows.append(f"{t.id} [{t.kind}] " + "; ".join(bits))
        said = [f"- \u201c{q}\u201d ({n} times)" for q, n in self.quotes()[:14]]
        return (
            "FACTS (all true)\n"
            + "\n".join(f"- {f}" for f in self.facts)
            + ("\n\nLINES SAID ON SCREEN\n" + "\n".join(said) if said else "")
            + "\n\nTAKES, in the order they happened\n"
            + "\n".join(rows)
        )


# ---------------------------------------------------------------- the treatment


@dataclass(slots=True)
class Beat:
    role: str
    takes: list[str]
    text: str = ""
    by: str = ""  # them: a line said on screen | me: the player | "": no text


@dataclass(slots=True)
class Treatment:
    title: str
    logline: str
    spine: str  # the one thing the video keeps coming back to
    beats: list[Beat]
    why: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "logline": self.logline,
            "spine": self.spine,
            "why": self.why,
            "beats": [
                {"role": b.role, "takes": b.takes, "text": b.text, "by": b.by} for b in self.beats
            ],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Treatment:
        return cls(
            d["title"],
            d["logline"],
            d["spine"],
            [Beat(b["role"], list(b["takes"]), b["text"], b["by"]) for b in d["beats"]],
            list(d.get("why") or []),
        )


@dataclass(frozen=True, slots=True)
class Role:
    about: str
    kinds: tuple[str, ...]  # takes that can do this job
    most: int  # takes in one beat
    s: float  # seconds per take at an ordinary pace


ANY = ("fall", "strike", "danger", "words", "win", "moment", "gag")
ROLES: dict[str, Role] = {
    "hook": Role("The first second. Starts on the instant of impact, never before it", ANY, 1, 1.2),
    "line": Role("A line said on screen, over the picture it was said on", ANY, 1, 1.9),
    "flurry": Role(
        "Two to five hits in a row, half a second each: repetition as rhythm",
        ("fall", "strike", "moment", "gag"),
        5,
        0.62,
    ),
    "almost": Role("So close. The boss nearly dead, then it goes wrong", ("fall",), 2, 2.4),
    "face": Role(
        "Only the streamer's face. One or two in a video, where it hurts or heals",
        ("face",),
        1,
        1.35,
    ),
    "number": Role("A black screen and at most four words", (), 0, 0.75),
    "return": Role("Walking back in. The breath before the last try", ("walk",), 1, 1.3),
    "turn": Role(
        "The moment the balance changes; often a new line from the opponent",
        ("words", "strike", "danger", "moment"),
        2,
        1.5,
    ),
    "climb": Role(
        "The fight that works: different blows, on the beat, health falling",
        ("strike", "moment", "danger"),
        8,
        1.0,
    ),
    "test": Role(
        "The danger that ended it before, survived this time", ("danger", "strike"), 1, 2.4
    ),
    "climax": Role(
        "The decisive moment, uncut and long enough to feel", ("win", "moment", "gag"), 1, 6.5
    ),
    "setup": Role(
        "Calm before it goes wrong; a promise the next beat breaks",
        ("walk", "strike", "moment", "gag", "words", "fall"),
        1,
        2.4,
    ),
    "punch": Role(
        "The punchline: the hit and a held half second", ("fall", "gag", "moment"), 1, 1.6
    ),
    "release": Role("The answer: the real reaction with the last line on it", ("face",), 2, 2.4),
    "button": Role(
        "The last shot when there is no face: it answers or loops to the first",
        (*ANY, "walk"),
        1,
        1.8,
    ),
}
CAN_REPEAT = {"flurry", "face", "almost", "line", "setup", "punch", "turn"}
OPENS = ("hook", "line", "flurry", "setup", "climax")
ENDS = ("release", "button", "climax", "punch", "face")

SYSTEM = (
    "You are the editor and storyteller behind gaming Shorts that people watch to the end and "
    "watch again. You are given a creator's request and a list of real takes from their streams. "
    "You find the one thing in that footage the whole video can hang on: a line that keeps being "
    "said, a number, a promise, a mistake made twice. You cut everything that doesn't serve it."
)

CRAFT = """HOW THE BEST ONES WORK
- One spine. Plant it in the first three seconds, bring it back, and let the last beat answer it.
- Open on the impact itself. No build-up, no greeting, no explaining.
- Compress what repeats. Ten failures are one quick rhythm, not ten scenes.
- Get closer and closer: the attempts that nearly worked hurt more than the early ones.
- Go quiet right before it turns.
- Contrast: how sure the opponent is at the start against how it ends.
- The same danger twice: once it wins, once it doesn't.
- Give the decisive moment real time. It is the only beat that may be long.
- Text says what the picture can't. Never describe the picture. Most beats need no text."""


def _ask(
    llm: LLMProvider, system: str, prompt: str, schema: dict[str, Any], tokens: int, heat: float
) -> dict[str, Any]:
    got = llm.complete(
        LLMRequest(
            system=system, prompt=prompt, json_schema=schema, max_tokens=tokens, temperature=heat
        )
    )
    out = json.loads(got.text)
    return out if isinstance(out, dict) else {}


IDEA_SCHEMA = _schema(
    {
        "ideas": {
            "type": "array",
            "items": _schema(
                {"spine": _T, "opening": _T, "turn": _T, "ending": _T, "why_watch": _T, "takes": _L}
            ),
        },
        "best": {"type": "integer"},
    }
)
PLAN_SCHEMA = _schema(
    {
        "title": _T,
        "logline": _T,
        "spine": _T,
        "beats": {
            "type": "array",
            "items": _schema(
                {
                    "role": {"type": "string", "enum": list(ROLES)},
                    "takes": _L,
                    "text": _T,
                    "by": {"type": "string", "enum": ["them", "me", ""]},
                }
            ),
        },
        "why": _L,
    }
)


def _asked(b: Brief) -> str:
    out = [f"REQUEST\n{b.prompt}", f"Tone: {TONES[b.tone].label} ({TONES[b.tone].about})"]
    if b.length:
        out.append(f"Length: {round(b.length[0])} to {round(b.length[1])} seconds")
    else:
        out.append("Length: as short as the story allows, usually 25 to 50 seconds")
    out += [f"Must have: {x}" for x in b.must] + [f"Must not have: {x}" for x in b.avoid]
    if not b.cam:
        out.append("Must not have: the streamer's face")
    if not b.text:
        out.append("Must not have: any text on screen")
    return "\n".join(out)


def _roles(m: Material) -> str:
    have = {t.kind for t in m.takes}
    return "\n".join(
        f"- {k}: {r.about}. About {r.s:g} s"
        + (" per take" if r.most > 1 else "")
        + (
            f". Takes of kind: {', '.join(x for x in r.kinds if x in have)}"
            if r.kinds
            else ". No takes"
        )
        for k, r in ROLES.items()
        if not r.kinds or have & set(r.kinds)
    )


def write(
    llm: LLMProvider,
    m: Material,
    b: Brief,
    rng: random.Random,
    step: Callable[[str], None] = lambda _: None,
) -> Treatment | None:
    """The AI's treatment, every claim checked; None when it couldn't write a true one."""
    head = f"{_asked(b)}\n\n{m.text()}\n\n{CRAFT}\n\n{_made_before(m, b)}"
    if b.before and b.change:
        step("reworking the edit")
        plan = head + _change_prompt(b, m)
        idea: dict[str, Any] = {}
    else:
        step("looking for the story in it")
        got = _ask(
            llm,
            SYSTEM,
            head
            + (
                "Pitch three ideas for this request that differ in what they hang on, not only in "
                "wording. spine: the one thing it keeps coming back to. opening, turn, ending: one "
                "sentence each, naming takes. why_watch: why somebody stays to the end. takes: the ids "  # noqa: E501
                "it needs. best: the number, from 1, you would post."
            ),
            IDEA_SCHEMA,
            1500,
            0.9,
        )
        ideas = [x for x in got.get("ideas") or [] if isinstance(x, dict) and x.get("spine")]
        if not ideas:
            return None
        n = got.get("best")
        idea = ideas[n - 1 if isinstance(n, int) and 1 <= n <= len(ideas) else 0]
        plan = head + _plan_prompt(idea, m)
    step("writing the edit")
    t = _parse(_ask(llm, SYSTEM, plan, PLAN_SCHEMA, 2200, 0.7), m, b)
    for _ in range(REPAIRS):
        wrong = problems(t, m, b)
        if not wrong:
            break
        step("checking it against the footage")
        t = _parse(
            _ask(
                llm,
                SYSTEM,
                head
                + _plan_prompt(idea, m)
                + "\n\nYOUR EDIT\n"
                + json.dumps(t.to_dict(), ensure_ascii=False)
                + "\n\nKeep what works and "
                "fix this:\n" + "\n".join(f"- {w}" for w in wrong),
                PLAN_SCHEMA,
                2200,
                0.4,
            ),
            m,
            b,
        )
    t = mend(t, m, b)
    left = [w for w in problems(t, m, b) if not (w.startswith("It is about") and _near(t, m, b))]
    if left:
        b.dropped = left
        log.info("treatment dropped: %s", left)
        return None
    return t


def shown_in(o: dict[str, Any], m: Material) -> list[tuple[str, float, float]]:
    """The footage an earlier version shows; from its takes when it was not written down."""
    if o.get("shown"):
        return [(str(s), float(a), float(e)) for s, a, e in o["shown"]]
    ids = [i for x in (o.get("treatment") or {}).get("beats") or [] for i in x["takes"]]
    return [(q.src, q.t - 0.5, q.t + 0.5) for i in ids if (q := m.get(i))]


def _seen(t: Take, spans: list[tuple[str, float, float]]) -> bool:
    return any(s == t.src and a - 0.3 < t.t < e + 0.3 for s, a, e in spans)


def _made_before(m: Material, b: Brief) -> str:
    """What the earlier versions did, so the writer does something else."""
    if not b.others:
        return ""
    out = ["VERSIONS ALREADY MADE OF THIS REQUEST"]
    spans: list[tuple[str, float, float]] = []
    for i, o in enumerate(b.others[:4]):
        spans += shown_in(o, m)
        t = o.get("treatment") or {}
        beats = t.get("beats") or []
        lines = " / ".join(x["text"] for x in beats if x["text"])
        shape = " > ".join(x["role"] for x in beats)
        out.append(f"{i + 1}. {t.get('title')}. It hangs on: {t.get('spine')}. {shape}. {lines}")
    fresh = [t.id for t in m.of("fall", "strike", "danger", "moment") if not _seen(t, spans)]
    out.append(
        "Make a clearly different video: another idea, another opening take, another order of "
        "roles, another title and other words. Keep only what the request itself states, such as "
        "a text it gives in quotes."
        + (f" Takes nobody has seen yet, use these first: {', '.join(fresh)}" if fresh else "")
    )
    return "\n".join(out) + "\n\n"


OPEN_ON_HIT = r"(?:open|start)\w* (?:on|with)[^.]*(?:hit|blow|attack)"
LAST_WORDS = ("FINALLY.", "STAY DOWN.", "THAT'S HOW IT ENDS.", "NEXT.")


def no_health_cards(t: Treatment, b: Brief) -> Treatment:
    """Never a black screen with the boss's health on it, unless the request gives that text."""
    asked = b.prompt.lower()
    return replace(
        t,
        beats=[
            x
            for x in t.beats
            if x.role != "number" or "%" not in x.text or x.text.lower().strip(" .!") in asked
        ],
    )


def only_text(t: Treatment, b: Brief) -> Treatment:
    """A request that gives the only text gets that one, on the first shot, and no other."""
    got = re.search(r"\bonly text\s*(?::|is\b)\s*[\"\u201c]?([^.\"\u201d\n]+)", b.prompt, re.I)
    if got is None or not b.text:
        return t
    beats = [replace(x, text="", by="") for x in t.beats if x.role != "number"]
    if beats:
        beats[0] = replace(beats[0], text=got[1].strip(), by="me")
    return replace(t, beats=beats)


def vary(t: Treatment, m: Material, b: Brief) -> Treatment:
    """Another version of a wish: it opens on another blow and shows blows the earlier versions
    left out, still in the order they happened."""
    if not b.others:
        return t
    spans = [s for o in b.others for s in shown_in(o, m)]
    opened = [s[:1] for o in b.others if (s := shown_in(o, m))]
    order = {q.id: i for i, q in enumerate(m.takes)}
    beats = [replace(x, takes=list(x.takes)) for x in t.beats]
    hook = beats[0] if beats and beats[0].role == "hook" else None
    was = m.get(hook.takes[0]) if hook and hook.takes else None
    if hook and was and not was.quote and any(_seen(was, s) for s in opened):
        blows = sorted(
            (q for q in m.of("strike", "danger", "fall", "moment") if not q.quote),
            key=lambda q: -q.power * (1.6 if q.dealt else 1.0),
        )[: max(6, len(b.others) + 3)]
        new = next((q for q in blows if not any(_seen(q, s) for s in opened)), None)
        if new is not None:
            hook.takes = [new.id]
            told = any(was.id in x.takes for x in beats[1:])
            if was.kind == "fall" and new.kind != "fall" and not told:
                beats.insert(1, Beat("almost", [was.id]))  # the fall still belongs in the story
    for kinds in (("strike", "moment"), ("fall",)):
        spots = [
            (x, i)
            for x in beats[1:]
            if x.role in ("flurry", "climb", "test", "turn", "setup")
            for i, k in enumerate(x.takes)
            if (q := m.get(k)) and q.kind in kinds and not q.quote
        ]
        have = {i for x in beats for i in x.takes}
        free = [q for q in m.of(*kinds) if q.id not in have and not _seen(q, spans)]
        picked = []
        for x, i in spots:
            old = m.get(x.takes[i])
            assert old is not None
            if free and _seen(old, spans):
                old = min(free, key=lambda q, at=old: abs(order[q.id] - order[at.id]))  # type: ignore[misc]
                free.remove(old)
            picked.append(old)
        picked.sort(key=lambda q: order[q.id])
        for (x, i), q in zip(spots, picked, strict=True):
            x.takes[i] = q.id
    said = [x for x in beats if x.text]
    ends = {
        str(xs[-1]["text"]).upper()
        for o in b.others
        if (xs := [x for x in (o.get("treatment") or {}).get("beats") or [] if x["text"]])
    }
    last = said[-1] if said else None
    if last and last is not hook and last.by == "me" and m.won and last.text.upper() in ends:
        words = [w for w in LAST_WORDS if w not in ends]
        if words and last.text.lower() not in b.prompt.lower():
            last.text = words[0]
    title, had = t.title, {str((o.get("treatment") or {}).get("title")) for o in b.others}
    if title in had and m.won:
        who = _name(m) or "This Boss"
        names = (f"How {who} Fell", f"The Last Hit on {who}", f"{who} Had No Answer")
        title = next((x for x in names if x not in had), title)
    return replace(t, beats=beats, title=title)


def _near(t: Treatment, m: Material, b: Brief) -> bool:
    """A story that is only somewhat off the length asked for beats one written without the AI.
    Footage often can't fill it."""
    return b.length is None or b.length[0] * 0.55 < length_of(t, m, b) < b.length[1] * 1.3


def _plan_prompt(idea: dict[str, Any], m: Material) -> str:
    chosen = "\n".join(
        f"{k}: {idea.get(k)}" for k in ("spine", "opening", "turn", "ending") if idea.get(k)
    )
    return "\n".join(
        [
            *(["IDEA", chosen, ""] if chosen else []),
            "Write the edit as beats, first to last. Each beat has a role:",
            _roles(m),
            "",
            "- Use only the roles this story needs, in the order it needs. No role is required.",
            "- After the hook, takes follow the order they happened.",
            "- takes: ids from the list. Don't use a take twice unless its return means something.",
            "- text: at most 8 words, or empty. by=them copies a line said on screen, word for word. "  # noqa: E501
            "by=me is the player talking: plain, short, first person.",
            "- Never a percentage or the boss's health on a black screen (role number).",
            "- Only numbers from the facts. No win unless the facts say so.",
            "- The last beat's text answers the spine. It is the line people remember.",
            "- title: under 60 characters, makes a stranger curious, true.",
            "- why: three short sentences on the decisions that matter.",
        ]
    )


def _change_prompt(b: Brief, m: Material) -> str:
    return (
        "THE EDIT AS IT IS\n"
        + json.dumps(b.before, ensure_ascii=False)
        + f"\n\nThe creator wants this changed: {b.change}\n"
        "Change what they ask for and leave the rest as it is.\n\n" + _plan_prompt({}, m)
    )


def _clean(x: Any, n: int) -> str:
    s = re.sub(r"[#*_\"“”]|[^\w\s.,!?'\u2019:;…%&+-]", "", str(x or "").replace("\u2019", "'"))
    return " ".join(s.split())[:n].strip()


def _label(text: str) -> tuple[str, str]:
    """A small model sometimes writes the field's name into the line itself ("by=them: ...")."""
    open_ = r"[\s(\[\"'\u201c]*"
    label = open_ + r"by(?:\s*[=:_-]\s*|(?=\w)|\s+(?=\w+\s*:))(them|me)\b[\s)\]:,.-]*"
    if m := re.match(label, text, re.IGNORECASE):
        return m[1].lower(), text[m.end() :]
    if m := re.search(r"[\s(\[]+by\s*[=:]\s*(them|me)[)\].\s]*$", text, re.IGNORECASE):
        return m[1].lower(), text[: m.start()]
    return "", text


def _parse(raw: dict[str, Any], m: Material, b: Brief) -> Treatment:
    beats = []
    for x in (raw.get("beats") or [])[:24]:
        if not isinstance(x, dict) or x.get("role") not in ROLES:
            continue
        ids = [str(i).strip().upper() for i in x.get("takes") or []]
        role = ROLES[x["role"]]
        ids = [i for i in ids if (t := m.get(i)) and t.kind in role.kinds][: role.most]
        said_by, words = _label(str(x.get("text") or ""))
        text = _clean(words, 70) if b.text else ""
        by = (said_by or str(x.get("by") or "")) if text else ""
        if b.count and re.fullmatch(r"\d{1,3}\s?%(?: (?:health|hp|left))?", text.lower()):
            text = by = ""  # the counter beside the picture already says it
        if text and said(text, m) and len(text.split()) > 1:
            by = "them"  # their words, whoever the writer gave them to
        beats.append(Beat(x["role"], ids, text, by if by in ("them", "me") else "me" * bool(text)))
    return Treatment(
        _clean(raw.get("title"), 80),
        _clean(raw.get("logline"), 220),
        _clean(raw.get("spine"), 160),
        beats,
        [_clean(w, 200) for w in (raw.get("why") or [])[:5]],
    )


# ---------------------------------------------------------------- the checks


def _norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", s.lower()))


COUNTED = re.compile(r"\b(?:deaths?|died|times|attempts?|tr(?:y|ies)|los(?:t|ses)|lives)\b", re.I)


def said(text: str, m: Material) -> str:
    """The on-screen line a quote is taken from; "" when nobody says it."""
    want = _norm(text)
    return next((q for q, _ in m.quotes() if want and want in _norm(q)), "")


def untrue(text: str, m: Material) -> str:
    if m.best and re.search(r"\b(?:deaths?|died|dying|killed me|fail\w*)\b", text, re.I):
        return f"\u201c{text}\u201d talks about deaths. This video has only the good moments"
    if m.many and COUNTED.search(text) and max(numbers_in(text), default=0) > 2:
        return f"\u201c{text}\u201d says how many deaths there were. Say many instead"
    odd = sorted(numbers_in(text) - m.numbers - FREE_NUMBERS)
    if odd:
        return f"\u201c{text}\u201d uses the number {odd[0]}, which is not in the facts"
    if not m.won and any(_WIN.search(s) and not _NOT.search(s) for s in re.split(r"[.?!]", text)):
        return f"\u201c{text}\u201d claims a win, but there is none on this footage"
    return ""


def problems(t: Treatment, m: Material, b: Brief) -> list[str]:
    """What is wrong with a treatment, in words its writer can act on."""
    out: list[str] = []
    if len(t.beats) < 3:
        return ["It needs at least three beats that use takes from the list"]
    for i, x in enumerate(t.beats):
        r = ROLES[x.role]
        if r.kinds and not x.takes:
            out.append(
                f"Beat {i + 1} ({x.role}) has no usable take. It needs: {', '.join(r.kinds)}"
            )
        if x.role == "number" and not x.text:
            out.append(f"Beat {i + 1} (number) needs its words")
        if x.by == "them" and not said(x.text, m):
            out.append(f"\u201c{x.text}\u201d is not said on screen. Copy a line, or use by=me")
        if x.by == "me" and (w := untrue(x.text, m)):
            out.append(w)
        if len(x.text.split()) > 11:
            out.append(f"\u201c{x.text[:40]}\u2026\u201d is too long; 8 words at most")
        out += [
            f"\u201c{p}\u201d is a cliché" for p in _STALE if x.by == "me" and p in x.text.lower()
        ]
        if not b.cam and x.role in ("face", "release"):
            out.append("The streamer's face must not be shown")
    if t.beats[0].role not in OPENS:
        out.append("Start with a hook")
    if t.beats[-1].role not in ENDS:
        out.append(f"End on one of: {', '.join(ENDS)}")
    if (
        m.won
        and m.of("win")
        and TONES[b.tone].serious
        and not any("W" in i for x in t.beats for i in x.takes)
    ):
        out.append("The win is on the footage and never shown. Use it as the climax")
    n = Counter(i for x in t.beats for i in x.takes)
    out += [f"{i} is used {k} times" for i, k in n.items() if k > 2]
    order = [
        m.takes.index(q)
        for x in t.beats[1:]
        for i in x.takes
        if (q := m.get(i)) and q.kind in ("fall", "win")
    ]
    if TONES[b.tone].serious and any(y < x for x, y in itertools.pairwise(order)):
        out.append("After the hook, attempts must follow the order they happened")
    if w := untrue(t.title, m):
        out.append("Title: " + w)
    if b.length:
        s = length_of(t, m, b)
        if s < b.length[0] * 0.85:
            out.append(f"It is about {s:.0f} s; add beats to reach {b.length[0]:.0f} s")
        elif s > b.length[1] * 1.12:
            out.append(f"It is about {s:.0f} s; cut beats to stay under {b.length[1]:.0f} s")
    return out[:9]


def mend(t: Treatment, m: Material, b: Brief) -> Treatment:
    """Small faults code can settle itself: a false line goes silent, an empty beat goes."""
    beats = []
    whole: list[Beat] = []
    for x in t.beats:
        p = whole[-1] if whole else None
        if p and x.role != "punch" and x.takes and x.takes == p.takes and not (p.text and x.text):
            p.text, p.by = p.text or x.text, p.by or x.by  # one shot, not the same shot twice
            continue
        whole.append(x)
    t.beats = whole
    for x in t.beats:
        if x.by == "them" and (q := said(x.text, m)):
            x.text = q if len(q.split()) <= 11 else x.text
        elif x.by == "them" or (x.by == "me" and untrue(x.text, m)):
            x.text, x.by = "", ""
        if len(x.text.split()) > 11:
            x.text, x.by = "", ""
        if (ROLES[x.role].kinds and not x.takes) or (x.role == "number" and not x.text):
            continue
        if not b.cam and x.role in ("face", "release"):
            continue
        beats.append(x)
    if not b.text:
        beats = [x for x in beats if x.role != "number"]
        for x in beats:
            x.text, x.by = "", ""
    if beats and beats[0].role not in OPENS:
        first = m.get(beats[0].takes[0]) if beats[0].takes else None
        if first is not None and first.kind in ROLES["hook"].kinds:
            beats[0].role, beats[0].takes = "hook", beats[0].takes[:1]
    if beats and beats[-1].role not in ENDS and b.cam:
        ups = [q.id for q in m.of("face") if q.up][:2]
        if ups:
            beats.append(Beat("release", ups))
    if TONES[b.tone].serious:  # an attempt from earlier on, shown after a later one, goes
        at = {q.id: i for i, q in enumerate(m.takes) if q.kind in ("fall", "win")}
        last = -1
        for x in beats[1:]:
            x.takes = [i for i in x.takes if i not in at or at[i] >= last]
            last = max([last, *(at[i] for i in x.takes if i in at)])
        beats = [x for x in beats if x.takes or not ROLES[x.role].kinds]
    t.beats = beats
    b.stretch = 1.0
    while b.length and b.stretch < 1.6 and length_of(t, m, b) < b.length[0] * 0.92:
        b.stretch += 0.1
    fits = b.length[1] * 1.12 if b.length else LONGEST_S
    while len(t.beats) > 4 and length_of(t, m, b) > fits:
        weak = min(
            (i for i, x in enumerate(t.beats) if 0 < i < len(t.beats) - 1),
            key=lambda i: _worth(t.beats[i], i, t.beats),
        )
        if len(t.beats[weak].takes) > 2:
            t.beats[weak].takes.pop(len(t.beats[weak].takes) // 2)
        else:
            t.beats.pop(weak)
    if untrue(t.logline, m):
        t.logline = f"{m.boss or 'One boss'}, again and again" + (
            ", then the win." if m.won else "."
        )
    t.why = [w for w in t.why if not (m.many and untrue(w, m))]
    if untrue(t.title, m) or not t.title:
        t.title = title_of(m)
    return t


def _worth(x: Beat, i: int, all_: list[Beat]) -> float:
    base = {
        "climax": 9.0,
        "test": 5.0,
        "almost": 5.0,
        "turn": 4.0,
        "line": 4.0,
        "climb": 4.5,
        "punch": 6.0,
        "setup": 4.0,
        "release": 8.0,
    }.get(x.role, 3.0)
    twin = any(y.role == x.role for y in all_[:i])
    return base + (1.0 if x.text else 0.0) - (1.5 if twin else 0.0) + 0.2 * len(x.takes)


# ---------------------------------------------------------------- without an AI


def _name(m: Material) -> str:
    name = m.boss.split(",")[0].strip()  # "Erlang, the Sacred Divinity"
    return name if name.lower() not in ("", "the boss", "boss") else ""


def keep_count_out(m: Material, prompt: str) -> Material:
    """With many falls the struggle is told, not the score: no count, no number of an attempt.
    A prompt that names the count itself still gets it."""
    if m.falls <= MANY_FALLS or m.falls in numbers_in(prompt):
        return m
    takes = [
        replace(
            t,
            number=0,
            text=re.sub(r"\bdeath \d+", "one of the deaths", t.text),
        )
        for t in m.takes
    ]
    facts = [
        re.sub(r"\bdied \d+ times", "died many times", re.sub(r" \(death \d+\)", "", f))
        for f in m.facts
    ]
    facts.append(
        "Never say how many deaths, tries or attempts there were: say many, again and again"
    )
    seen = {t.number for t in m.takes} | {m.falls, m.falls + 1}
    health = {max(1, round(t.hp * 100)) for t in m.takes if t.hp is not None}
    return replace(
        m, takes=takes, facts=facts, numbers=(m.numbers - seen) | health | {1}, many=True
    )


def keep_best(m: Material) -> Material:
    """Only what went well: the blows that landed, the danger survived, the win and the joy after
    it. Unchanged when the footage holds too little of that."""
    takes = [
        replace(t, text="a dangerous attack, survived") if t.kind == "danger" else t
        for t in m.takes
        if t.kind not in ("fall", "gag") and (t.kind != "face" or t.up)
    ]
    if sum(t.kind in ("strike", "danger", "win", "moment") for t in takes) < 5:
        return m
    facts = [f for f in m.facts if not re.search(r"died|fail|death|It took", f)]
    facts.append("Good moments only: never show or mention a death, a failure or frustration")
    health = {max(1, round(t.hp * 100)) for t in takes if t.hp is not None}
    return replace(m, takes=takes, facts=facts, numbers=health | {1}, falls=0, best=True)


WIN_TAIL_S, WIN_SCREEN_S = 0.9, 3.6  # kept after the last blow; the same with the win screen


def with_win_screen(m: Material, b: Brief) -> Material:
    """Holds on the game's own win screen when the request asks for it."""
    if not re.search(r"\bdefeated\b|\b(?:win|victory) (?:screen|banner)\b", b.prompt, re.I):
        return m
    return replace(
        m,
        takes=[
            replace(t, b=max(t.b, t.t + WIN_SCREEN_S)) if t.kind == "win" else t for t in m.takes
        ],
    )


def title_of(m: Material) -> str:
    who = _name(m) or "This Boss"
    if m.many:
        return f"{who} Killed Me Again and Again" + ("\u2026 Then This" if m.won else "")
    if m.falls >= 2:
        return f"{who} Killed Me {m.falls} Times" + ("\u2026 Then This" if m.won else "")
    return f"The Moment {who} Fell" if m.won else "You Won't Forget This One"


def _spread(xs: list[Take], n: int) -> list[Take]:
    """n of them across the whole list, first and last included."""
    if len(xs) <= n or n < 2:
        return xs[: max(n, 0)] if n < 2 else xs
    return [xs[round(i * (len(xs) - 1) / (n - 1))] for i in range(n)]


def draft(m: Material, b: Brief, rng: random.Random) -> Treatment | None:
    """A treatment from what the footage proves, for when no AI is running. Which shape it takes
    follows from the footage and the tone; `rng` picks between openings that work."""
    falls, strikes = m.of("fall"), m.of("strike")
    light = m.of("gag") or len(m.of("moment")) >= 3 or len(falls) >= 3
    if m.best:
        t = _best(m, b)
    elif TONES[b.tone].serious or not light:
        t = (
            _journey(m, b, rng)
            if len(falls) >= 2
            else _fight(m, b, rng)
            if len(strikes) >= 3 or m.of("win")
            else _gallery(m, b, rng)
        )
    else:
        t = _gags(m, b, rng) if m.of("gag") or m.of("fall") else _gallery(m, b, rng)
    if t is None:
        return None
    t = mend(t, m, b)
    if b.length and length_of(t, m, b) < b.length[0] * 0.85:
        t.why.append(f"This footage carries about {length_of(t, m, b):.0f} s; more would be filler")
    return t if len(t.beats) >= 3 else None


def alter(t: Treatment, m: Material, b: Brief) -> Treatment | None:
    """A change to an edit without an AI: only what the words plainly ask for."""
    c = b.change.lower()
    if re.search(r"short(?:er)?|fast(?:er)?|tight(?:er)?|quick(?:er)?|trim", c) and not b.length:
        now = length_of(t, m, b)
        b.length = (now * 0.55, now * 0.78)
    if re.search(_NO + r"(?:text|captions?|words)", c):
        for x in t.beats:
            x.text, x.by = "", ""
    if re.search(_NO + r"(?:counter|black|number)", c):
        t.beats = [x for x in t.beats if x.role != "number"]
    t = mend(t, m, b)
    return t if len(t.beats) >= 3 else None


def _low(m: Material, after: Take | None, used: set[str]) -> Take | None:
    """The face that goes with a fall: the first good one after it."""
    pool = [f for f in m.of("face") if not f.up and f.id not in used]
    if after is not None:
        near = [f for f in pool if f.src == after.src and 0 < f.t - after.t < 40]
        if near:
            return max(near, key=lambda f: f.power)
        later = [f for f in pool if f.src == after.src and f.t < after.t]
        if later:  # the latest one before it, so the mood never jumps back
            return max(later, key=lambda f: f.t)
    return max(pool, key=lambda f: f.power, default=None)


def _journey(m: Material, b: Brief, rng: random.Random) -> Treatment:
    falls = m.of("fall")
    tries = "Many" if m.many else str(m.falls)
    order = {t.id: i for i, t in enumerate(m.takes)}
    who = _name(m).upper()
    count = (
        f"{who} KILLED ME {m.falls} TIMES"
        if who and len(who) <= 14
        else f"{m.falls} DEATHS. ONE BOSS."
    )
    count = [count, f"{m.falls} TIMES.", f"ATTEMPT {m.falls + 1}." if m.won else count][b.take % 3]
    if m.many:
        name = who if who and len(who) <= 14 else "THIS BOSS"
        count = (
            f"{name} KILLED ME AGAIN AND AGAIN",
            "I DIED. A LOT.",
            f"{name} WOULDN'T LET ME WIN",
        )[b.take % 3]
    hard = sorted(falls, key=lambda t: -t.power)
    close = sorted(
        (t for t in falls if t.hp is not None and t.hp <= 0.35), key=lambda t: t.hp or 1
    )[:2]
    close.sort(key=lambda t: order[t.id])
    opens = [t for t in hard if t not in close][:4] or hard
    hook = opens[b.take % len(opens)]
    used = {hook.id, *(t.id for t in close)}
    beats = [Beat("hook", [hook.id], count, "me")]
    top = m.quotes()[0] if m.quotes() else ("", 0)
    first_close = order[close[0].id] if close else len(order)
    if top[1] >= 2:
        lines = [t for t in falls if t.quote == top[0] and t.id not in used]
        if lines:
            x = max(lines[: max(1, len(lines) // 2)], key=lambda t: t.power)
            beats.append(Beat("line", [x.id], top[0], "them"))
            used.add(x.id)
    floor = max((order[i] for x in beats[1:] for i in x.takes), default=-1)
    quick = [t for t in falls if t.id not in used and floor < order[t.id] < first_close]
    best = sorted(quick, key=lambda t: -t.power)[:8]
    if b.take:
        rng.shuffle(best)
    quick = sorted(_spread(best, 3 + b.take % 2), key=lambda t: order[t.id])
    if len(quick) >= 2:
        beats.append(Beat("flurry", [t.id for t in quick]))
        used |= {t.id for t in quick}
    if f := _low(m, quick[-1] if quick else hook, used):
        beats.append(Beat("face", [f.id]))
        used.add(f.id)
    for x in close:
        again = x.quote == top[0] and top[1] >= 2
        beats.append(Beat("almost", [x.id], x.quote if again else "", "them" if again else ""))
    if close and (f := _low(m, close[-1], used)):
        beats.append(Beat("face", [f.id]))
        used.add(f.id)
    if not m.won:
        beats.append(
            Beat("number", [], rng.choice(("NOT YET.", "NEXT STREAM.", "I'LL BE BACK.")), "me")
        )
        end = (m.of("walk") or [falls[-1]])[-1]
        beats.append(Beat("button", [end.id]))
        return Treatment(
            title_of(m),
            f"{tries} attempts at {m.boss or 'one boss'}, and no win yet.",
            top[0] or f"{tries} deaths",
            beats,
            ["There is no win in this footage, so it ends where the story really is: unfinished"],
        )
    beats.append(Beat("number", [], "TOO MANY DEATHS." if m.many else f"{m.falls} DEATHS.", "me"))
    if w := m.of("walk"):
        beats.append(Beat("return", [w[-1].id], "ONE MORE TIME.", "me"))
    beats += _win_run(m, b, used, order)
    why = [
        "The failures are one quick rhythm; only the closest attempts get time",
        "The last fight is cut on the beat of the score and its final exchange plays uncut",
    ]
    if top[1] >= 2:
        why.insert(0, f"\u201c{top[0]}\u201d is said {top[1]} times, so the video hangs on it")
    return Treatment(
        title_of(m),
        f"{tries} deaths to {m.boss or 'one boss'}, then the win.",
        top[0] or f"{tries} deaths",
        beats,
        why,
    )


def _win_run(m: Material, b: Brief, used: set[str], order: dict[str, int]) -> list[Beat]:
    """From the first good blow of the attempt that worked to the face after it."""
    out: list[Beat] = []
    old = m.quotes()[0][0] if m.quotes() else ""  # a turn needs new words, not the old line
    words = [t for t in m.of("words") if t.id not in used and t.quote != old]
    if words:
        x = min(words, key=lambda t: order[t.id])
        out.append(Beat("turn", [x.id], x.quote if len(x.quote.split()) <= 11 else "", "them"))
        used.add(x.id)
    ks = [t for t in m.of("strike") if t.id not in used]
    n = 5 if b.length and b.length[1] < 32 else 7
    ks = sorted(
        sorted(ks, key=lambda t: -t.power)[b.take % 3 : n + 3 + b.take % 3],
        key=lambda t: order[t.id],
    )
    if picks := _spread(ks, n):
        out.append(Beat("climb", [t.id for t in picks]))
    if d := [t for t in m.of("danger") if t.id not in used]:
        out.append(Beat("test", [max(d, key=lambda t: t.t).id]))
    if w := m.of("win"):
        out.append(Beat("climax", [w[-1].id]))
    ups = [f for f in m.of("face") if f.up]
    first = "SO MANY DEATHS. 1 WIN." if m.many else f"{m.falls} DEATHS. 1 WIN."
    ends = (first, "IT ONLY TAKES ONE.", "WORTH EVERY DEATH.")
    end = ends[b.take % 3] if m.falls > 1 else "FINALLY."
    if ups and b.cam:
        out.append(Beat("release", [f.id for f in ups[:2]], end, "me"))
    elif w:
        out.append(Beat("button", [w[-1].id], end, "me"))
    return out


def _fight(m: Material, b: Brief, rng: random.Random) -> Treatment:
    order = {t.id: i for i, t in enumerate(m.takes)}
    pool = m.of("danger", "strike")
    hook = max(pool or m.takes, key=lambda t: t.power + rng.random())
    used = {hook.id}
    beats = [Beat("hook", [hook.id], (_name(m) or "ONE FIGHT").upper()[:26], "me")]
    if w := m.of("walk"):
        beats.append(Beat("return", [w[-1].id]))
    beats += _win_run(m, b, used, order)
    return Treatment(
        title_of(m),
        f"One fight with {m.boss or 'a boss'}, from the first blow to the last.",
        m.boss or "the fight",
        beats,
        ["It opens inside the fight and only slows down for the last exchange"],
    )


def _best(m: Material, b: Brief) -> Treatment | None:
    """The fight at its best: the hardest blow first, then two runs of blows with the danger
    between them, the last blow uncut and the joy after it."""
    order = {t.id: i for i, t in enumerate(m.takes)}
    pool = sorted(m.of("strike", "moment"), key=lambda t: -t.power)
    mine = [t for t in pool if t.dealt or t.kind == "moment"]
    pool = mine if len(mine) >= 7 else pool  # the player's own blows, when enough are sure
    if len(pool) < 3:
        return None
    hook = pool[b.take % min(3, len(pool))]
    rest = sorted((t for t in pool if t is not hook), key=lambda t: order[t.id])[-15:]
    beats = [Beat("hook", [hook.id], (_name(m) or "ONE FIGHT").upper()[:26], "me")]
    danger = max(m.of("danger"), key=lambda t: t.power, default=None)
    split = len(rest) // 2
    if danger is not None:
        split = sum(order[t.id] < order[danger.id] for t in rest)
    for part in (rest[:split], [danger] if danger else [], rest[split:]):
        if part:
            role = "test" if part[0] is danger else "climb"
            beats.append(Beat(role, [t.id for t in _spread(part, 6)]))
    ups = [f.id for f in m.of("face") if f.up][:2]
    if w := m.of("win"):
        beats.append(Beat("climax", [w[-1].id]))
        beats.append(
            Beat("release", ups, "FINALLY.", "me")
            if ups and b.cam
            else Beat("button", [w[-1].id], "FINALLY.", "me")
        )
    else:
        beats.append(Beat("button", [pool[0].id]))
    return Treatment(
        title_of(m),
        f"The best moments against {m.boss or 'one boss'}.",
        "the best of the fight",
        beats,
        ["Only blows that landed and danger survived; no deaths"],
    )


def _gags(m: Material, b: Brief, rng: random.Random) -> Treatment:
    gags = sorted(m.of("gag"), key=lambda t: -t.power)
    pool = gags or sorted(m.of("fall"), key=lambda t: -t.power)
    pool = pool[:5]
    order = {t.id: i for i, t in enumerate(m.takes)}
    best, rest = pool[0], sorted(pool[1:], key=lambda t: order[t.id])
    beats: list[Beat] = []
    used: set[str] = set()
    for i, x in enumerate([*rest[:3], best]):
        if i > 0:
            beats.append(Beat("setup", [x.id]))
        beats.append(Beat("punch" if i else "hook", [x.id]))
        if (f := _low(m, x, used)) and (i in (0, 2) or x is best):
            beats.append(Beat("face", [f.id]))
            used.add(f.id)
    return Treatment(
        title_of(m) if m.falls > 1 else "I Was So Sure",
        "Confidence, then this.",
        "confidence",
        beats,
        ["The best one is last; every joke ends on its hit"],
    )


def _gallery(m: Material, b: Brief, rng: random.Random) -> Treatment | None:
    pool = sorted(m.of("moment", "gag", "strike", "danger"), key=lambda t: -t.power)[:9]
    if len(pool) < 3:
        return None
    order = {t.id: i for i, t in enumerate(m.takes)}
    top, hook = pool[0], pool[1]
    mid = sorted(pool[2:], key=lambda t: order[t.id])
    beats = [Beat("hook", [hook.id])]
    if len(mid) >= 2:
        beats.append(Beat("climb", [t.id for t in mid if t.kind != "gag"][:8]))
    beats.append(
        Beat("climax", [top.id]) if top.kind in ROLES["climax"].kinds else Beat("button", [top.id])
    )
    if ups := [f for f in m.of("face") if f.up]:
        beats.append(Beat("release", [ups[0].id]))
    return Treatment(
        title_of(m),
        "The moments worth keeping, building to the best one.",
        "escalation",
        beats,
        ["Each moment is bigger than the one before it"],
    )


# ---------------------------------------------------------------- to shots


@dataclass(slots=True)
class Piece:
    """One shot of the finished video."""

    take: Take | None
    a: float
    b: float
    role: str
    scene: str = "game"  # game | face | release | black
    text: str = ""
    by: str = ""
    text_from: float = 0.0  # seconds into the piece
    hit: float | None = None  # recording time of the blow, if one lands in it
    held: tuple[str, float] | None = None  # (stream, second) of a still shown under a face
    slow: float = 1.0

    @property
    def dur(self) -> float:
        return (self.b - self.a) / self.slow


def read_s(text: str) -> float:
    return 0.45 + 0.23 * len(text.split()) if text else 0.0


def _after(win: Take) -> float:
    """How long the win screen is held after the last blow."""
    return max(0.0, win.b - win.t - WIN_TAIL_S)


def _span(t: Take, role: str, pace: float, text: str) -> tuple[float, float]:
    """Where in its recording a take is entered and left for this job."""
    r = ROLES[role]
    need = max(r.s * pace, read_s(text))
    if role == "hook":  # the first frame is the blow itself
        lead = 0.0 if t.kind != "words" else 0.2
        return t.t - lead, t.t - lead + max(1.0, need)
    if role in ("flurry", "climb"):
        lead = 0.1 if role == "flurry" else 0.42 * r.s * pace
        return t.t - lead, t.t - lead + r.s * pace
    if role in ("line", "turn") and t.quote:
        a = max(t.quote_at - 0.15, t.a) if t.kind == "words" else max(t.t - 0.1, t.quote_at - 0.7)
        return a, a + need
    if role == "almost":
        tail = 1.0 * pace if not (text or t.quote) else max(1.7, read_s(text) + 0.3)
        return t.t - 1.2 * pace, t.t + tail
    if role == "test":
        return t.t - 0.7, t.t - 0.7 + need
    if role == "climax":
        if t.kind == "win":
            return max(t.a, t.b - max(5.0, r.s * pace) - _after(t)), t.b
        return t.t - 2.2 * pace, t.t + 1.4
    if role == "setup":
        return t.t - need - 0.3, t.t - 0.3
    if role == "punch":
        return t.t - 0.35, t.t - 0.35 + need
    if role == "button" and t.kind == "win":
        return t.b - need, t.b
    if t.kind in ("face", "walk"):
        return t.a, t.a + need
    return t.t - need * 0.5, t.t + need * 0.5


CALM_HOOK_S = 2.0  # the opening blow of a fight told in long shots


def cut(t: Treatment, m: Material, b: Brief, beat_s: float = 0.5) -> list[Piece]:
    """The treatment as shots. The climb is laid on the beat of the score."""
    pace = TONES[b.tone].pace * b.stretch
    out: list[Piece] = []
    seen: list[tuple[str, float, float]] = []
    last_game: tuple[str, float] | None = None
    calm = any(x.role == "run" for x in t.beats)
    for x in t.beats:
        takes = [q for i in x.takes if (q := m.get(i))]
        if x.role == "number":
            anchor = takes[0] if takes else (m.takes[0] if m.takes else None)
            if anchor is not None:
                out.append(
                    Piece(
                        anchor,
                        anchor.a,
                        anchor.a + max(0.7, read_s(x.text)),
                        x.role,
                        "black",
                        x.text,
                        x.by,
                        held=last_game,
                    )
                )
            continue
        for k, q in enumerate(takes):
            text = x.text if (k == 0 or x.role == "release") else ""
            if x.role == "run":
                e = q.a + max(2, round((q.b - q.a) / beat_s)) * beat_s
                hit = q.t if q.t < e else None
                out.append(Piece(q, q.a, e, "climb", "game", text, x.by if text else "", hit=hit))
                last_game = (q.src, e - 0.05)
                continue
            a, e = _span(q, x.role, pace, text)
            if x.role == "hook" and calm:  # long enough to see what was hit
                e = max(e, a + CALM_HOOK_S)
            if x.role == "climb":  # whole or half beats, so cuts land on the music
                n = max(1, round((e - a) / beat_s))
                a, e = a, a + n * beat_s
            if x.role == "climax" and b.others and q.kind == "win":  # seen before: only its end
                a = max(a, e - 5.0 - _after(q))
            if x.role == "climax":
                a = e - max(1, round((e - a) / beat_s)) * beat_s
            again = any(i == q.id and a < y - 0.2 and x0 < e - 0.2 for i, x0, y in seen)
            if again and q.kind != "win":  # the same take again starts later on
                a, e = a + 0.5, e + 0.5
            shift = max(q.a - a, 0.0)
            a, e = a + shift, min(e + shift, q.b)
            if e - a < 0.35:
                continue
            scene = "face" if q.kind == "face" else "game"
            p = Piece(q, a, e, x.role, scene, text, x.by if text else "")
            if x.role == "release":
                p.scene = "release"
            if p.scene != "game":
                p.held = last_game
            if scene == "game":
                last_game = (q.src, q.t + 0.1 if x.role == "climax" and q.t < e else e - 0.05)
                if q.kind != "walk" and a - 0.05 <= q.t <= e:
                    p.hit = q.t
            if text and x.role == "almost" and q.quote and q.quote_at > a:
                p.text_from = min(q.quote_at - a, max(0.0, e - a - read_s(text)))
            if x.role == "release" and k == 0 and len(takes) > 1:
                p.text, p.by = "", ""  # the last line comes with the last face
            seen.append((q.id, a, e))
            out.append(p)
    return out


SHORT_FIGHT_S = 150.0  # a win up to this long is shown in order, in long shots
# Shortest and longest of those shots: an even pace, quicker, a few long ones
RUN_S = ((2.5, 6.0), (2.0, 3.5), (3.0, 7.0))
SHORT_ROOM_S = 12.0  # with less time than this the shots may lie anywhere in the fight
G = 2  # places per second where such a shot may start or end


def in_order(
    t: Treatment, m: Material, b: Brief, beat_s: float = 0.5
) -> tuple[Treatment, Material]:
    """A short fight as one: long shots from its first blow to its last, so the health falls on
    screen instead of jumping between cuts. The words and the ending of the edit stay."""
    win = next(iter(m.of("win")), None)
    end = next((i for i, x in enumerate(t.beats) if x.role == "climax"), None)
    if win is None or end is None or not 20 < win.t - m.began <= SHORT_FIGHT_S:
        return t, m
    if m.get((t.beats[end].takes or [""])[0]) is not win:
        return t, m

    def told(x: Beat) -> bool:
        return any((q := m.get(i)) is not None and q.kind == "fall" for i in x.takes)

    n = max((i + 1 for i, x in enumerate(t.beats[:end]) if told(x)), default=0)
    while 0 < n < end and t.beats[n].role in ("number", "face"):
        n += 1
    before, tail = list(t.beats[:n]), list(t.beats[end:])
    hook = next((x for x in t.beats[:end] if x.role in ("hook", "line") and x.text), None)
    text, by = (hook.text, hook.by) if hook and hook not in before else ("", "")
    # Every second version opens on a blow from later in the fight
    if not n and (len(b.others) % 2 or re.search(OPEN_ON_HIT, b.prompt.lower())):
        first = next((x for x in t.beats[:end] if x.role == "hook"), None)
        if first is not None:
            before, text, by = [replace(first, text=text, by=by)], "", ""

    def cut_s(xs: list[Beat]) -> list[Piece]:
        return cut(replace(t, beats=xs), m, b, beat_s)

    closing = cut_s(tail)
    want = sum(b.length) / 2 if b.length else 28.0
    opening = sum(max(p.dur, CALM_HOOK_S if p.role == "hook" else 0.0) for p in cut_s(before))
    room = want - opening - sum(p.dur for p in closing)
    seen = [s for o in b.others for s in shown_in(o, m) if s[0] == win.src]
    seen += [(p.take.src, p.a, p.b) for p in cut_s(before) if p.take and p.role == "hook"]
    pace = RUN_S[len(b.others) % len(RUN_S)]
    spans = _runs(m, closing[0].a - 0.5, max(room, 5.0 if b.length else 8.0), pace, seen)
    if not spans:
        return t, m
    shots = []
    for i, (a, e) in enumerate(spans):
        hits = [q for q in m.of("strike", "danger") if a + 0.2 < q.t < e - 0.2]
        top = max(hits, key=lambda q: q.power, default=None)
        at = top.t if top else e
        shots.append(Take(f"R{i + 1}", "strike", win.src, at, a, e, "the fight, uncut", hp=None))
    runs = [Beat("run", [q.id]) for q in shots]
    runs[0].text, runs[0].by = text, by
    return replace(t, beats=[*before, *runs, *tail]), replace(m, takes=[*m.takes, *shots])


def _runs(
    m: Material,
    end: float,
    room: float,
    pace: tuple[float, float],
    seen: list[tuple[str, float, float]],
) -> list[tuple[float, float]]:
    """Which stretches to keep: the ones that leave the least lost health in the gaps and that
    earlier versions (`seen`) didn't show."""
    size = int((end - m.began) * G)
    blind = len(m.health) < 20  # won at the first try: the bar is only known from deaths
    reach = size if blind or room < SHORT_ROOM_S else 12 * G  # the longest jump
    if size <= room * G:
        return [(m.began, end)] if size > pace[0] * G else []

    def hp(i: int) -> float:
        if blind:
            return 1.0
        x = max(i / G - 2.0, 0.0)  # `bossbar.settle` sees a loss up to two seconds early
        k = min(int(x), len(m.health) - 1)
        on = m.health[min(k + 1, len(m.health) - 1)]
        return float(m.health[k] + (on - m.health[k]) * (x % 1))

    level = [hp(i) for i in range(size + 1)]
    blows = [((q.t - m.began) * G, q.power) for q in m.of("strike", "danger")]
    hits = [h for h, _ in blows]
    bad = [any(-0.6 * G < h - i < 0.7 * G for h in hits) for i in range(size + 1)]

    def gap(i: int, j: int) -> float:
        if blind:
            return 0.3 * (bad[i] + bad[j])
        lost = max(level[i] - level[j], 0.0)
        idle = 0.05 * float(((j - i) / G) ** 1.5) if i else 0.0  # the walk before the first blow
        jump = 2000.0 * max(lost - 0.16, 0.0) ** 2  # one the viewer notices
        return 300.0 * lost * lost + jump + idle + 0.3 * (bad[i] + bad[j])

    lo, total = round(pace[0] * G), round(room * G)
    hi = min(round(pace[1] * G), total)

    old_to = [0]  # how many of the places before each one were shown already
    for i in range(size):
        at = m.began + (i + 0.5) / G
        old_to.append(old_to[-1] + any(a < at < e for _, a, e in seen))

    def dull(a: int, e: int) -> float:  # a new shot, more so when no blow lands in it
        again = 1.1 * (old_to[e] - old_to[a])
        if blind:  # no health to follow: the hardest blows
            again += 1.2 - 0.3 * max((w for h, w in blows if a + 1 < h < e - 1), default=0.0)
        return 0.5 + 0.8 * (not any(a < h < e for h in hits)) + again

    # best[used][i]: the cheapest way to have shown `used` places when a shot ends at i
    best: list[dict[int, tuple[float, int, int, int]]] = [{} for _ in range(total + 1)]
    for n in range(lo, hi + 1):
        for a in range(0, min(reach, size - n)):
            opens = 0.0 if any(a < h < a + n for h in hits) else 12.0  # a blow, not walking
            best[n][a + n] = ((gap(0, a) if a else 0.0) + dull(a, a + n) + opens, a, 0, -1)
    for used in range(lo, total + 1):
        for i, (cost, *_) in list(best[used].items()):
            for a in range(i + G, min(i + reach, size - lo)):
                skip = cost + gap(i, a)
                for n in range(lo, min(hi, total - used, size - a) + 1):
                    c = skip + dull(a, a + n)
                    known = best[used + n].get(a + n)
                    if known is None or c < known[0]:
                        best[used + n][a + n] = (c, a, used, i)
    ends = [
        (cost + gap(i, size), used, i)
        for used in range(max(total - G, lo), total + 1)
        for i, (cost, *_) in best[used].items()
    ]
    if not ends:
        return []
    _, used, i = min(ends)
    out = []
    while i >= 0:
        _, a, was, prev = best[used][i]
        out.append((round(m.began + a / G, 2), round(m.began + i / G, 2)))
        used, i = was, prev
    return out[::-1]


def length_of(t: Treatment, m: Material, b: Brief) -> float:
    return sum(p.dur for p in cut(t, m, b))
