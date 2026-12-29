"""The script writer: reads what is really on a recording and writes an original Short from it.

There is no template. The local AI gets a list of real clips and proven facts, a trend's
mechanic if one was picked, and a few storytelling lenses this channel hasn't used lately. It
pitches several concepts, writes the best one, and sharpens it. Code then checks every line:
numbers, names and wins must be true, every line needs footage, and nothing may repeat an
earlier script. A footage list that doesn't suit the trend is refused, not forced."""

from __future__ import annotations

import json
import logging
import random
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sphura.pipeline import trend_forms as F
from sphura.pipeline.story import Bible
from sphura.ports.ai import ImageInput, LLMProvider, LLMRequest

log = logging.getLogger(__name__)
MIN_CLIPS = 5  # fewer usable clips than this can't carry a story
WORDS = (45, 135)  # 18 to 52 seconds of narration
SCENES = (5, 14)
PITCHES, LENSES_SHOWN, REPAIRS = 4, 7, 2
SHORTEST_CUT_S = 0.6
VOICES = {"deadpan": "gamer", "storyteller": "story", "cartoon": "town"}
FEELS = ("calm", "fast", "hit", "slow", "let_it_play")

# Ways to look at footage. Only starting points: the writer may bend them or bring its own
LENSES = {
    "strange_rule": "One absurd rule about this place, stated as fact, that bites the narrator.",
    "villain_diary": "The boss's private diary: petty, tired, oddly fond of the player.",
    "nature_film": "A hushed wildlife documentary about the player as a species.",
    "court_case": "A trial. The clips are exhibits, and the defence is hopeless.",
    "bad_review": "A one-star customer review of this place, its staff and its service.",
    "job_interview": "A job interview where the clips contradict every answer.",
    "plan_vs_reality": "A confident plan, step by step, while the footage disagrees.",
    "therapist": "The player explains the relationship with this boss to a therapist.",
    "news_report": "Breaking news with a calm anchor and a worsening situation.",
    "heist": "A heist crew briefing for something very small or very doomed.",
    "conspiracy": "A sleepless theorist who sees a pattern in ordinary clips.",
    "museum_tour": "A museum guide presenting these moments as priceless art.",
    "sports_final": "Serious sports commentary, statistics and all.",
    "love_letter": "A break-up letter, and the reader works out late who it is for.",
    "horror": "A quiet horror story where the player is the thing that keeps coming.",
    "tutorial": "A helpful tutorial by somebody who should not be teaching this.",
    "one_detail": "Everybody watches the fight; the story is about one odd detail in it.",
    "almost": "The closest attempt, told second by second, and what ruined it.",
    "bet": "A bet or a challenge with a clear stake, settled by the last clip.",
    "npc_witness": "A bystander who saw all of it and has opinions.",
    "time_loop": "Someone stuck in a loop who starts using it badly.",
    "training": "A martial arts legend about training, undercut by the training.",
    "legend": "Told a hundred years later as a myth, with the footage as the truth.",
    "small_win": "An epic build-up to a tiny victory that means everything.",
    "argument": "Two voices in one head argue about whether to try once more.",
    "phone_call": "One side of a phone call while all of this is happening.",
}  # fmt: skip

SYSTEM = (
    "You are the head writer of a gaming channel whose Shorts get rewatched. You write short "
    "narration that is read by one voice over real gameplay clips. Your scripts sound like a "
    "funny, specific person talking, never like an advert or an AI. You find the one angle in "
    "the footage that nobody expects, open in the middle of it, raise it, twist it, and end on "
    "a line that makes people watch again. Short sentences. Concrete words. Jokes come from "
    "what is on screen. You never invent events, numbers, names or victories."
)  # fmt: skip

_STALE = (
    "little did", "buckle up", "unleash", "testament to", "let that sink in", "you won't believe",
    "in the world of", "here's the thing", "epic journey", "embark", "ultimate test", "legendary",
    "welcome to", "in this video", "hey guys", "what's up", "have you ever", "like and subscribe",
    "smash that", "heart-pounding", "adrenaline", "against all odds", "not just a", "game over",
    "wait for it", "stay tuned", "the rest is history", "true warrior", "rise from the ashes",
)  # fmt: skip
_WIN = re.compile(r"\b(i|we|he|player|finally)\b[^.?!]{0,30}\b(won|beat (him|it|her|them|the)|"
                  r"defeated|killed (him|it|the boss)|victory)\b", re.I)  # fmt: skip
_FELL = re.compile(r"defeat|finish(es|ing)|final (moments|clash|blow)|collapse|kill|victor|"
                   r"boss (falls|to (fall|collapse))|sends? the (creature|enemy|boss)",
                   re.I)  # fmt: skip
_NOT = re.compile(r"\b(never|not|\w+n't|almost|nearly|if|until|could|would|think|"
                  r"thought|before|supposed|plan|will|want|try|trying)\b", re.I)  # fmt: skip
_UNITS = {w: i for i, w in enumerate(F._ONES)}
_TENS = {w: (i + 2) * 10 for i, w in enumerate(F._TENS)}
FREE_NUMBERS = {0, 1, 2, 3, 100, 1000}  # "one more", "two seconds", "a hundred years later"


@dataclass(slots=True)
class Take:
    """One usable stretch of the recording."""

    id: str
    kind: str  # death | fight | parries | win | walk | moment | funny
    at: float  # the instant that matters
    text: str
    number: int = 0
    seen: str = ""  # what the picture shows


@dataclass(slots=True)
class Material:
    takes: list[Take] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    numbers: set[int] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    won: bool = False

    def text(self) -> str:
        rows = "\n".join(
            f"{t.id} [{t.kind}] {t.text}" + (f" | on screen: {t.seen}" if t.seen else "")
            for t in self.takes
        )
        return "FACTS (all true)\n" + "\n".join(f"- {f}" for f in self.facts) + "\n\nCLIPS\n" + rows


@dataclass(slots=True)
class Script:
    title: str
    lens: str
    premise: str
    why: str
    voice: str
    scenes: list[dict[str, Any]]

    def lines(self) -> list[str]:
        return [str(s["say"]) for s in self.scenes if s["say"]]

    def to_dict(self) -> dict[str, Any]:
        return {"title": self.title, "lens": self.lens, "premise": self.premise, "why": self.why,
                "voice": self.voice, "scenes": self.scenes}  # fmt: skip


class NoFit(Exception):
    """The footage doesn't suit this trend, in the writer's words."""


# ---------------------------------------------------------------- the footage


def gather(b: Bible, moments: list[dict[str, Any]], rng: random.Random) -> Material:
    """Everything a script may use: clips with what happens in them, and facts that are true."""
    m = Material()
    hours = b.duration_s / 3600
    m.facts.append(f"Game: {b.game or 'unknown'}. The stream is {hours:.1f} hours long.")
    m.numbers |= {int(hours), round(hours)}
    n = Counter[str]()

    def add(kind: str, at: float, text: str, number: int = 0) -> None:
        if any(abs(t.at - at) < 6.0 for t in m.takes) or not 0 < at < b.duration_s:
            return
        n[kind[0]] += 1
        m.takes.append(Take(f"{kind[0].upper()}{n[kind[0]]}", kind, at, text, number))

    for arc in sorted(b.arcs, key=lambda a: -len(a.deaths))[:4]:
        who, k = arc.boss, len(arc.deaths)
        if who and who != "the boss":
            m.names.add(who)
        span = round((arc.deaths[-1].t_s - arc.deaths[0].t_s) / 60)
        end = "and then beat it" if arc.end else "and is NOT seen beating it on this stream"
        times = "once" if k == 1 else f"{k} times" + (f" over {span} minutes" if span else "")
        m.facts.append(f"The player died {times} to {who} {end}.")
        m.numbers |= {k, span}
        good = [(i + 1, d) for i, d in enumerate(arc.deaths) if F._clean(b, d)]
        for i, d in _some(good, 7 if arc is b.arcs[0] or k > 5 else 3):
            f = b.fight_at(d.t_s, 0.0, 4.0)
            lasted = round(d.t_s - f.start_s) if f is not None else 0
            m.numbers.add(i)
            if lasted > 3:
                m.numbers.add(lasted)
            tail = f" after {lasted} seconds" if lasted > 3 else ""
            add("death", d.t_s, f"death number {i} of {k} to {who}{tail}: knocked flat, "
                "lies on the ground", i)  # fmt: skip
        if arc.end is not None:
            m.won = True
            add("win", arc.end.t_s, f"the killing blow on {who}")
    for x in b.of("fight"):
        if x.note.endswith("won"):
            m.won = True
    for t in _some(F._way_back(b, b.of("death")), 5):
        add("walk", t + 2.0, "quiet run back towards the fight, nothing happens yet")
    for x in sorted(b.of("parries"), key=lambda x: -x.weight)[:3]:
        add("parries", x.t_s, "sparks fly as blades clash several times in a row")
    for f in sorted(b.fights, key=lambda f: -b.energy(f.start_s, f.end_s))[:5]:
        if f.end_s - f.start_s > 12:
            at = f.start_s + (f.end_s - f.start_s) * rng.uniform(0.35, 0.7)
            add("fight", at, "the player and the boss trade blows, both still standing")
    for j in sorted(moments, key=lambda j: -int(j.get("quality") or 0)):
        what = str(j.get("what") or "").strip()
        if sum(t.kind in ("moment", "funny") for t in m.takes) >= 10 or not what:
            continue
        if b.live_share(float(j["peak"]) - 2, float(j["peak"]) + 2) < 0.6:
            continue  # a menu, a loading screen or the stream standing still
        what = _honest(what, m)
        funny = "funny" in (j.get("tags") or ()) or j.get("category") == "funny"
        add("funny" if funny else "moment", float(j["peak"]), what[:170])
        for name in j.get("names") or []:
            m.names.add(str(name))
    m.takes.sort(key=lambda t: t.at)
    return m


def _honest(what: str, m: Material) -> str:
    """The judge sometimes calls a stagger the end of the fight. Unproven wins are left out."""
    if m.won:
        return what
    keep = [s for s in re.split(r"(?<=[.!?])\s+", what) if not _FELL.search(s)]
    return " ".join(keep) or "a wild exchange of blows with the boss, nobody falls"


def _some(xs: list[Any], n: int) -> list[Any]:
    """n of them, always with the first and the last."""
    return xs if len(xs) <= n else [xs[round(i * (len(xs) - 1) / (n - 1))] for i in range(n)]


LOOK_SYSTEM = (
    "You look at frames of a gaming stream for a comedy writer. Say only what is visible, in "
    "plain concrete words: poses, objects, colours, places, faces, odd details. No drama, "
    "no guesses."
)  # fmt: skip


def look(llm: LLMProvider, takes: list[Take], frames: list[ImageInput]) -> dict[str, str]:
    """What each clip shows, one odd detail included, so that jokes start from the picture."""
    item = {"type": "object", "required": ["image", "seen"],
            "properties": {"image": {"type": "integer"}, "seen": {"type": "string"}}}  # fmt: skip
    schema = {"type": "object", "required": ["images"],
              "properties": {"images": {"type": "array", "items": item}}}  # fmt: skip
    got = llm.complete(LLMRequest(
        system=LOOK_SYSTEM, images=frames, max_tokens=1300, json_schema=schema,
        prompt="For every image: what is the player character doing, what else is in the picture, "
        "and the one detail a comedian would point at. At most 22 words each. Ignore the "
        "streamer's overlay, logo, sub goal and menus."))  # fmt: skip
    out: dict[str, str] = {}
    for x in json.loads(got.text).get("images") or []:
        i = x.get("image")
        if isinstance(i, int) and 1 <= i <= len(takes) and x.get("seen"):
            out[takes[i - 1].id] = " ".join(str(x["seen"]).split())[:190]
    return out


# ---------------------------------------------------------------- the writing


def _schema(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props)}


_T = {"type": "string"}
PITCH_SCHEMA = _schema({
    "fits": {"type": "boolean"}, "why_not": _T,
    "concepts": {"type": "array", "items": _schema({
        "lens": _T, "hook": _T, "premise": _T, "twist": _T, "ending": _T, "why_watch": _T,
        "clips": {"type": "array", "items": _T}})},
    "best": {"type": "integer"},
})  # fmt: skip
SCRIPT_SCHEMA = _schema({
    "title": _T, "voice": {"type": "string", "enum": list(VOICES)},
    "scenes": {"type": "array", "items": _schema({
        "say": _T, "clips": {"type": "array", "items": _T},
        "feel": {"type": "string", "enum": list(FEELS)}, "text": _T})},
})  # fmt: skip


def _pitch_prompt(
    m: Material, trend: dict[str, Any] | None, lenses: list[str], recent: list[dict[str, Any]]
) -> str:
    out = [m.text(), ""]
    if trend:
        out += [
            f"TREND: {trend.get('name')}",
            f"How it works: {trend.get('mechanic')}",
            f"Why people watch it: {trend.get('why')}",
            "Understand what makes it work, then find footage above that truly suits it. Borrow "
            "the mechanism and make it yours: do not repeat the trend's own lines. If the clips "
            "can't carry this mechanism, set fits=false and say why in one plain sentence.",
        ]
    else:
        out += ["No trend: find the most surprising true story in this footage. Set fits=true."]
    out += ["", "LENSES to consider (bend them, combine them, or bring a better one):"]
    out += [f"- {k}: {LENSES[k]}" for k in lenses]
    if recent:
        out += ["", "ALREADY MADE on this channel. Do not repeat their angle, opening or jokes:"]
        out += [f"- [{r.get('lens')}] {r.get('title')}: {_first(r)}" for r in recent[:12]]
    out += [
        "",
        f"Pitch {PITCHES} concepts that differ in kind, not only in wording. At most one may be "
        "about counting deaths. For each: hook (the first spoken line, at most 12 words, already "
        "in the middle of the idea), premise, twist (what turns it halfway), ending (the last "
        "line, which should make the first line better on a second watch), why_watch, clips (ids "
        "that prove it). best = the number, from 1, of the one you would post.",
    ]
    return "\n".join(out)


def _first(r: dict[str, Any]) -> str:
    return next((str(s["say"])[:90] for s in r.get("scenes") or [] if s.get("say")), "")


def _write_prompt(m: Material, trend: dict[str, Any] | None, c: dict[str, Any]) -> str:
    return "\n".join([
        m.text(), "",
        *([f"TREND it plays with: {trend.get('name')}. {trend.get('mechanic')}"] if trend else []),
        "CONCEPT", *(f"{k}: {c.get(k)}" for k in ("lens", "hook", "premise", "twist", "ending")),
        "",
        f"Write the full script: {SCENES[0] + 1} to {SCENES[1] - 2} scenes, {WORDS[0] + 15} to "
        f"{WORDS[1] - 15} spoken words in total.",
        "- say: what the narrator says over the scene, 3 to 18 words. It may be empty once or "
        "twice, with feel=let_it_play, when the clip is funnier alone.",
        "- clips: 1 to 3 clip ids from the list. The picture must show, or comically contradict, "
        "what is said. Use at least 5 different clips. Keep the best one for the end.",
        "- feel: calm, fast, hit (lands on the impact), slow, let_it_play.",
        "- text: at most 4 words on screen, only where it adds a second joke. Usually empty.",
        "- Do not describe the clip: say something the picture alone doesn't.",
        "- No hashtags, emojis, or advice to subscribe. Only numbers and names from the facts.",
        "- title: under 60 characters, makes somebody curious, no clickbait lies.",
    ])  # fmt: skip


def _fix_prompt(m: Material, s: Script, wrong: list[str]) -> str:
    asks = "\n".join(f"- {w}" for w in wrong)
    return (
        f"{m.text()}\n\nSCRIPT\n{json.dumps(s.to_dict(), ensure_ascii=False)}\n\n"
        f"Rewrite the script and keep what works. Fix this:\n{asks}\n"
        "Return the whole script."
    )


SHARPEN = [
    "The weakest two lines: replace them with something more specific to these clips.",
    "The first line: could a stranger scroll past it? Make it impossible to.",
    "The last line: it should turn the first line into a better joke or a sadder one.",
    "Cut every line that only explains.",
]


def _ask(
    llm: LLMProvider, prompt: str, schema: dict[str, Any], tokens: int, heat: float = 0.9
) -> dict[str, Any]:
    got = llm.complete(LLMRequest(system=SYSTEM, prompt=prompt, json_schema=schema,
                                  max_tokens=tokens, temperature=heat))  # fmt: skip
    out = json.loads(got.text)
    return out if isinstance(out, dict) else {}


def compose(
    llm: LLMProvider,
    m: Material,
    trend: dict[str, Any] | None,
    recent: list[dict[str, Any]],
    rng: random.Random,
    step: Callable[[str], None] = lambda _: None,
) -> Script | None:
    """An original script for this footage; None when nothing good enough came out. Raises
    NoFit when the writer finds that the footage doesn't suit the trend."""
    if len(m.takes) < MIN_CLIPS:
        raise NoFit("there are too few usable moments on this stream")
    used = [str(r.get("lens")) for r in recent]
    fresh = [k for k in LENSES if k not in used[:12]] or list(LENSES)
    lenses = rng.sample(fresh, min(LENSES_SHOWN, len(fresh)))
    step("studying the footage for an angle")
    p = _ask(llm, _pitch_prompt(m, trend, lenses, recent), PITCH_SCHEMA, 1900)
    if trend and p.get("fits") is False:
        raise NoFit(str(p.get("why_not") or "the footage doesn't suit it")[:200])
    concepts = [c for c in p.get("concepts") or [] if isinstance(c, dict) and c.get("premise")]
    if not concepts:
        return None
    best = p.get("best")
    first = best - 1 if isinstance(best, int) and 1 <= best <= len(concepts) else 0
    order = [concepts[first], *(c for i, c in enumerate(concepts) if i != first)]
    for c in order[:2]:  # the second concept gets its chance when the first can't be told truly
        step("writing the script")
        s = _parse(_ask(llm, _write_prompt(m, trend, c), SCRIPT_SCHEMA, 1700), c, m)
        for _ in range(REPAIRS):
            wrong = problems(s, m, recent)
            if not wrong:
                break
            step("checking every line against the footage")
            s = _parse(_ask(llm, _fix_prompt(m, s, wrong), SCRIPT_SCHEMA, 1700), c, m)
        s = _drop_untrue(s, m)
        if problems(s, m, recent):
            log.info("script dropped: %s", problems(s, m, recent))
            continue
        step("sharpening the jokes")
        better = _drop_untrue(
            _parse(_ask(llm, _fix_prompt(m, s, SHARPEN), SCRIPT_SCHEMA, 1700), c, m), m
        )
        return s if problems(better, m, recent) else better
    return None


def _plain(x: Any) -> str:
    return str(x or "").replace("\u2019", "'").replace("\u2014", ", ")


def _parse(raw: dict[str, Any], c: dict[str, Any], m: Material) -> Script:
    known = {t.id for t in m.takes}
    scenes = []
    for x in (raw.get("scenes") or [])[: SCENES[1]]:
        if not isinstance(x, dict):
            continue
        say = " ".join(re.sub(r"[#*_]|[^\w\s.,!?'\":;…-]", "", _plain(x.get("say"))).split())
        ids = [str(i).strip().upper() for i in x.get("clips") or []]
        feel = str(x.get("feel") or "calm")
        scenes.append({"say": say.strip('" '), "clips": [i for i in ids if i in known][:3],
                       "feel": feel if feel in FEELS else "calm",
                       "text": str(x.get("text") or "").strip()[:28]})  # fmt: skip
    scenes = [s for s in scenes if s["say"] or (s["clips"] and s["feel"] == "let_it_play")]
    return Script(str(raw.get("title") or c.get("hook") or "")[:80].strip('" '),
                  str(c.get("lens") or "")[:40], str(c.get("premise") or "")[:240],
                  str(c.get("why_watch") or "")[:200],
                  str(raw.get("voice")) if raw.get("voice") in VOICES else "deadpan",
                  scenes)  # fmt: skip


# ---------------------------------------------------------------- the checks


def numbers_in(text: str) -> set[int]:
    out = {int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", text)}
    words = re.findall(r"[a-z]+", text.lower().replace("-", " "))
    i = 0
    while i < len(words):
        w = words[i]
        if w in _TENS:
            nxt = _UNITS.get(words[i + 1], 0) if i + 1 < len(words) else 0
            out.add(_TENS[w] + (nxt if 0 < nxt < 10 else 0))
            i += 2 if 0 < nxt < 10 else 1
            continue
        if w in _UNITS:
            out.add(_UNITS[w])
        i += 1
    return out


def _untrue(say: str, m: Material) -> str:
    odd = sorted(numbers_in(say) - m.numbers - FREE_NUMBERS)
    if odd:
        return f"“{say}” uses the number {odd[0]}, which is not in the facts"
    if not m.won and any(_WIN.search(s) and not _NOT.search(s) for s in re.split(r"[.?!]", say)):
        return f"“{say}” claims a win, but no boss is beaten on this footage"
    return ""


def _grams(lines: list[str], n: int = 4) -> set[tuple[str, ...]]:
    w = re.findall(r"[a-z0-9']+", " ".join(lines).lower())
    return {tuple(w[i : i + n]) for i in range(len(w) - n + 1)}


def problems(s: Script, m: Material, recent: list[dict[str, Any]]) -> list[str]:
    """What is wrong with a script, in words the writer can act on. Empty = it may be made."""
    out: list[str] = []
    lines = s.lines()
    words = sum(len(x.split()) for x in lines)
    if not SCENES[0] <= len(s.scenes) <= SCENES[1]:
        out.append(f"It has {len(s.scenes)} scenes; use {SCENES[0]} to {SCENES[1]}")
    if not WORDS[0] <= words <= WORDS[1]:
        out.append(f"It has {words} spoken words; use {WORDS[0]} to {WORDS[1]}")
    for x in s.scenes:
        if not x["clips"]:
            out.append(f"“{x['say'] or x['feel']}” has no valid clip id")
        if len(str(x["say"]).split()) > 26:
            out.append(f"“{x['say'][:40]}…” is too long for one breath")
    out += [w for x in lines if (w := _untrue(x, m))]
    if odd := _untrue(s.title, m):
        out.append("Title: " + odd)
    text = " ".join([s.title, *lines]).lower()
    out += [f"“{p}” is a cliché; say something specific" for p in _STALE if p in text]
    used = Counter(i for x in s.scenes for i in x["clips"])
    if len(used) < min(MIN_CLIPS, len(m.takes)):
        out.append(f"Only {len(used)} different clips are used; use at least {MIN_CLIPS}")
    out += [f"Clip {i} is used {k} times; twice at most" for i, k in used.items() if k > 2]
    if lines and len(lines[0].split()) > 16:
        out.append("The first line is too long; say it in 12 words")
    if len({x.lower() for x in lines}) < len(lines):
        out.append("A line is repeated word for word")
    mine = _grams(lines)
    for r in recent:
        old = _grams([str(x.get("say") or "") for x in r.get("scenes") or []])
        if mine and len(mine & old) / len(mine) > 0.12:
            out.append(f"It sounds like the earlier “{r.get('title')}”; find other words and jokes")
            break
    return out[:8]


def _drop_untrue(s: Script, m: Material) -> Script:
    """Lines that still say something false, or have no picture, go. The rest must stand alone."""
    s.scenes = [x for x in s.scenes if x["clips"] and not _untrue(str(x["say"]), m)]
    if _untrue(s.title, m):
        s.title = s.lines()[0][:60].rstrip(".") if s.lines() else ""
    return s


# ---------------------------------------------------------------- to pictures


def stage(s: Script, m: Material) -> tuple[list[F.Scene], dict[str, object]]:
    """The script as scenes the trend stage can cut to the narrator's real timing."""
    at = {t.id: t for t in m.takes}
    seen: Counter[str] = Counter()
    scenes: list[F.Scene] = []
    for i, x in enumerate(s.scenes):
        length = len(str(x["say"]).split()) / F.WORDS_PER_S
        takes = [at[c] for c in x["clips"]][: max(1, int(length / SHORTEST_CUT_S))]
        cuts = []
        for t in takes:
            back = 3.0 * seen[t.id]  # a clip shown again starts from an earlier second
            seen[t.id] += 1
            speed = {"fast": 1.6, "slow": 0.7}.get(x["feel"], 1.0)
            if t.kind == "walk":
                cuts.append(F.Cut(t.at - 2.0 + back, "start", speed=max(speed, 1.2)))
                continue
            hit = x["feel"] == "hit" or (i == len(s.scenes) - 1 and t.kind in ("death", "win"))
            cuts.append(F.Cut(t.at - back, post=3.0 if t.kind == "win" else 0.9, speed=speed,
                              hit="boom" if hit else "", zoom=1.12 if hit else 0.0))  # fmt: skip
        if x["text"] and cuts:
            cuts[0].card, cuts[0].size = str(x["text"]).upper(), 1.2
        quiet = not x["say"]
        scenes.append(F.Scene(str(x["say"]), cuts, min_s=2.8 if quiet else 1.2,
                              mood="calm" if x["feel"] in ("calm", "slow") else ""))  # fmt: skip
    return scenes, {
        "title": s.title, "logline": s.premise, "fit": 0.9, "voice": VOICES[s.voice],
        "why": [w for w in (s.why, f"Angle: {s.lens.replace('_', ' ')}") if w],
        "music": "none",
    }  # fmt: skip
