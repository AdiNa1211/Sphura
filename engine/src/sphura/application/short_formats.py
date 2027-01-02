"""Every kind of Short SPHURA can make, one source per engine.

A source says which formats a stream can carry right now (with real ideas for each) and makes
the picked one with the engine that already does it. The Shorts Studio only knows sources, so
a new recipe, playbook or trend form shows up there by itself, and a new engine needs nothing
more than a class with `id`, `formats` and `make` added to `all_sources`."""

from __future__ import annotations

import contextlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol

from sphura.application.clips import shorts_folder
from sphura.application.trend_radar import ORIGINAL
from sphura.domain.errors import NotFoundError, SphuraError
from sphura.domain.models import AspectRatio, Clip, HighlightTier
from sphura.pipeline import concepts
from sphura.pipeline.planner import FORMATS as PLAN_FORMATS
from sphura.pipeline.planner import VARIANTS
from sphura.pipeline.reactions import polite
from sphura.pipeline.research import appeal
from sphura.pipeline.scriptwriter import MIN_CLIPS
from sphura.pipeline.story import Bible
from sphura.pipeline.trending import detect_game

log = logging.getLogger(__name__)

GROUPS = {
    "story": "Stories",
    "boss": "Boss fights and victories",
    "action": "Best gameplay",
    "funny": "Funny moments, fails and memes",
    "top": "Countdowns and compilations",
    "cinematic": "Cinematic and lore",
    "ai": "Made up by AI",
}
MANY_DEATHS = 5  # a story about dying needs this many deaths to one boss
EACH = "The moments it would use. Each Short is cut from one of them."
Step = Callable[[str], None]


@dataclass(slots=True)
class Idea:
    id: str
    title: str
    about: str = ""
    duration_s: float = 0.0
    said: list[str] = field(default_factory=list)  # the narrator's lines
    shown: list[str] = field(default_factory=list)  # or the text on screen
    at_s: float = 0.0  # a frame that stands for it
    score: float = 0.0  # 0-1, how well this stream carries it
    versions: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Format:
    id: str
    group: str
    name: str
    about: str
    ideas: list[Idea]
    options: list[dict[str, Any]] = field(default_factory=list)  # drawn by the UI as they are
    note: str = ""  # why it can be trusted: a trend, views of researched Shorts
    preview: bool = True  # False: nobody knows the moments until it is made
    trend: dict[str, Any] | None = None  # the trend behind it, with videos to watch
    written: bool = False  # its script is written for this footage when you preview or make it


@dataclass(slots=True)
class Stream:
    """One recording's facts, read once for all sources."""

    project_id: str
    name: str
    seed: int
    bible: Bible | None
    moments: list[Any]  # ranked highlights
    scanned: bool  # deaths, fights and wins are known

    @property
    def game(self) -> str:
        return detect_game(self.name) or ""

    @property
    def worst(self) -> int:
        return max((len(a.deaths) for a in self.bible.arcs), default=0) if self.bible else 0


@dataclass(slots=True)
class Pick:
    project_id: str
    format: str  # "<source>:<format>"
    idea: str
    options: dict[str, Any] = field(default_factory=dict)
    seed: int = 0


@dataclass(slots=True)
class Part:
    """A stretch of a recording, to watch before anything is made."""

    start_s: float
    end_s: float
    text: str = ""
    speed: float = 1.0
    project_id: str = ""  # another recording; "" = the stream itself


@dataclass(slots=True)
class _Said:
    duration: float
    text: str


@dataclass(slots=True)
class Preview:
    parts: list[Part]
    note: str = ""
    title: str = ""
    separate: bool = False  # each part becomes its own Short


@dataclass(slots=True)
class Made:
    clips: list[Clip] = field(default_factory=list)
    reel_id: str = ""
    note: str = ""  # the work goes on elsewhere (its own worker)
    folder: str = ""  # under the stream's export folder
    rendered: bool = False  # the engine renders and queues its result itself


class Source(Protocol):
    id: str

    def formats(self, s: Stream) -> list[Format]: ...

    def preview(self, s: Stream, p: Pick) -> Preview: ...

    def make(self, p: Pick, step: Step) -> Made: ...


def _choice(key: str, label: str, choices: list[tuple[str, str]], default: str) -> dict[str, Any]:
    return {"id": key, "label": label, "type": "choice", "default": default,
            "choices": [{"id": i, "label": t} for i, t in choices]}  # fmt: skip


def _tick(key: str, label: str, default: bool = False) -> dict[str, Any]:
    return {"id": key, "label": label, "type": "tick", "default": default}


LENGTH = _choice("length", "Longest", [("", "Whole moment"), ("15", "15 s"), ("20", "20 s"),
                 ("30", "30 s"), ("45", "45 s"), ("58", "58 s"), ("90", "90 s")], "")  # fmt: skip


def _play_idea(sp: Any, score: float) -> Idea:
    said = [x.text for x in sp.lines if not x.text.startswith("Huss")]
    shown = [c.text.replace("\n", " ") for s in sp.shots for c in s.cards]
    last = sp.shots[-1]
    return Idea(sp.key, sp.title or sp.name, sp.logline, round(sp.duration_s(), 1), said,
                [] if said else list(dict.fromkeys(shown))[:8],
                round(last.a + (last.b - last.a) * 0.4, 1), min(score, 1.0))  # fmt: skip


def _play_parts(sp: Any) -> Preview:
    parts = [Part(x.a, x.b, " / ".join(c.text.replace("\n", " ") for c in x.cards), x.speed)
             for x in sp.shots]  # fmt: skip
    note = "The narrator, text, sound and effects come when you make it." if sp.lines else (
        "Text, sound and effects come when you make it.")  # fmt: skip
    return Preview(parts, note)


def _moments_parts(moments: list[Any], note: str, separate: bool = False) -> Preview:
    parts = []
    for m in moments:
        r, j = m.candidate.range, m.candidate.judgement
        parts.append(Part(r.start_s, r.end_s, (j.title if j else "") or "Moment"))
    return Preview(parts, note, separate=separate)


def _moment_idea(m: Any, key: str | None = None) -> Idea:
    c = m.candidate
    j = c.judgement
    what = (j.what_happens if j else "")[:160]
    return Idea(key or c.id, (j.title if j else "") or "Moment", what,
                round(c.range.duration_s, 1), at_s=round(c.peak_s, 1),
                score=(j.quality / 10 if j else 0.4))  # fmt: skip


# ---------------------------------------------------------------- the engines


class TrendSource:
    """Trend Radar's formats, written for this stream (narrated where the format is)."""

    id = "trend"
    GROUP: ClassVar = {"hold_on": "funny"}

    def __init__(self, radar: Any, studio: Any) -> None:
        self._radar, self._studio = radar, studio

    @staticmethod
    def _shown(t: dict[str, Any]) -> dict[str, Any]:
        return {"mechanic": t.get("mechanic") or "", "evidence": t.get("evidence") or "",
                "examples": t.get("examples") or []}  # fmt: skip

    def formats(self, s: Stream) -> list[Format]:
        if s.bible is None or not s.scanned:
            return []  # a script may only tell deaths and wins that are proven
        trends = [t for t in self._radar.trends() if t.get("form") and not t.get("blocked")]
        if self._studio.has_ai:
            return self._written(s, trends)
        got = self._studio.trend_ideas(s.project_id, s.seed, s.bible)["ideas"]
        out, used = [], set()
        for t in trends:  # without the AI: the versions that were written by hand
            form = t["form"]
            sp = got.get(form)
            if sp is None or form in used:
                continue
            used.add(form)
            idea = _play_idea(sp, 0.65 * sp.fit + 0.35 * t["heat"])
            idea.id = form
            out.append(Format(form, self.GROUP.get(form, "story"), t["name"], sp.logline,
                              [idea], note="Trending now", trend=self._shown(t)))  # fmt: skip
        return out

    def _written(self, s: Stream, trends: list[dict[str, Any]]) -> list[Format]:
        """Every trend, and one with no trend at all: each gets a script of its own. Whether the
        footage suits a trend is the writer's call, made when it has read the clips."""
        takes = self._studio.material(s.project_id, s.bible).takes
        if len(takes) < MIN_CLIPS:
            return []
        out = [self._open(s, ORIGINAL, "Original story", "SPHURA studies this stream and finds "
                          "its own angle: a joke, a twist or a bet.", 1.0, None)]  # fmt: skip
        for t in trends:
            key = t["id"] if t["form"] == "ai" else t["form"]
            about = t.get("gaming") or t.get("mechanic") or ""
            f = self._open(s, key, t["name"], about, 0.5 + 0.45 * t["heat"], t)
            if all(x.id != f.id for x in out):
                out.append(f)
        return out

    def _open(
        self, s: Stream, key: str, name: str, about: str, score: float, t: dict[str, Any] | None
    ) -> Format:
        done = self._studio.written(s.project_id, key, s.seed)
        idea = Idea(key, done.title if done else "A new script for this footage",
                    done.premise if done else "", said=done.lines() if done else [],
                    score=score)  # fmt: skip
        return Format(key, "story", name, about, [idea], note="Trending now" if t else "",
                      trend=self._shown(t) if t else None,
                      written=not self._radar.fixed(key, s.seed, s.project_id))  # fmt: skip

    def preview(self, s: Stream, p: Pick) -> Preview:
        if self._studio.has_ai and not self._radar.fixed(p.idea, p.seed, p.project_id):
            sp = self._studio.script_play(p.project_id, p.idea, self._radar.find(p.idea), p.seed)
            got = _play_parts(sp)
            said: list[_Said] = []
            for x in sp.shots:  # the line that is spoken when each shot starts
                at = sum(y.duration for y in said)
                line = next((n.text for n in reversed(sp.lines) if n.at <= at + 0.3), "")
                said.append(_Said((x.b - x.a) / x.speed, line))
            for part, y in zip(got.parts, said, strict=True):
                part.text = y.text or part.text
            got.title = sp.title
            got.note = f"{sp.logline} Press Make to get exactly this script."
            return got
        found = self._studio.trend_ideas(s.project_id, p.seed, s.bible)["ideas"].get(p.idea)
        if s.bible is None or found is None:
            raise NotFoundError("this stream doesn't have the moments for that anymore")
        return _play_parts(found)

    def make(self, p: Pick, step: Step) -> Made:
        return Made([self._studio.clip(self._radar.make(p.project_id, p.idea, p.seed, step))])


class RecipeSource:
    """Creative Studio's recipes: edits built from the whole stream."""

    id = "studio"
    GROUP: ClassVar = {"slowburn": "story", "grief": "story", "replay": "action", "trailer": "boss",
             "bossrush": "boss", "fight": "boss", "montage": "top", "countdown": "top",
             "countdown_video": "top"}  # fmt: skip
    ABOUT: ClassVar = {"fight": "One boss fight from the first swing to the final blow."}
    STORY: ClassVar = {"slowburn", "grief", "trailer"}

    def __init__(self, studio: Any) -> None:
        self._studio = studio

    @staticmethod
    def _base(key: str) -> str:
        return re.sub(r"_\d+$", "", key)

    def formats(self, s: Stream) -> list[Format]:
        if s.bible is None:
            return []
        found: dict[str, Format] = {}
        for sp in concepts.propose(s.bible, s.seed, s.bible.duration_s):
            base = self._base(sp.key)
            if base in self.STORY and s.worst < MANY_DEATHS:
                continue
            if not sp.shots or sp.duration_s() < 6:
                continue
            f = found.setdefault(base, Format(
                base, self.GROUP.get(base, "action"), sp.name.split(":")[0],
                self.ABOUT.get(base, sp.logline), []))  # fmt: skip
            f.ideas.append(_play_idea(sp, sp.fit))
        out = list(found.values())
        if self._studio.has_ai and len(s.bible.beats) >= 6:
            out.append(Format("wildcard", "ai", "AI Director",
                              "The local AI invents its own format from what happened.",
                              [Idea("wildcard", "Surprise me", score=0.45)],
                              preview=False))  # fmt: skip
        return out

    def preview(self, s: Stream, p: Pick) -> Preview:
        plays = concepts.propose(s.bible, p.seed, s.bible.duration_s) if s.bible else []
        sp = next((x for x in plays if x.key == p.idea), None)
        if sp is None:
            raise NotFoundError("this stream doesn't have the moments for that anymore")
        return _play_parts(sp)

    def make(self, p: Pick, step: Step) -> Made:
        step("the AI is writing the edit" if p.idea == "wildcard" else "cutting the edit")
        return Made([self._studio.clip(self._studio.make(p.project_id, p.idea, p.seed))])


class PlanSource:
    """The planner and its playbooks: one moment, or one fight, cut as its own Short."""

    id = "plan"
    GROUP: ClassVar = {"story": "cinematic", "combat": "action", "boss": "boss",
             "unexpected": "funny", "lore": "cinematic", "discovery": "cinematic",
             "reaction": "funny", "death": "funny", "comeback": "story",
             "kill": "boss", "parry": "action", "combo": "action", "fullfight": "boss",
             "versus": "action", "crowd": "action", "lines": "funny"}  # fmt: skip

    def __init__(self, clips: Any, queries: Any, research: Any) -> None:
        self._clips, self._queries, self._research = clips, queries, research

    def _videos(self, game: str) -> list[dict[str, Any]]:
        with contextlib.suppress(Exception):  # research only ranks; it never blocks
            return list(self._research.videos(game)) if game else []
        return []

    def formats(self, s: Stream) -> list[Format]:
        if not s.moments:
            return []
        at = {m.candidate.id: m.candidate for m in s.moments}
        vids = self._videos(s.game)
        found: dict[str, Format] = {}
        for p in self._clips.plans(s.project_id, s.game, scan=False):
            spec = PLAN_FORMATS[p.format]
            words = [w.capitalize() for w in re.findall(r"[A-Za-z]{4,}", p.title)]
            pull = float(appeal(p.names, words, vids)["lift"])
            first = next((at[m] for m in p.moments if m in at), None)
            spans = p.segments or ([p.beat] if p.beat else [])
            idea = Idea(p.key, p.title, p.reason,
                        round(sum(r.end_s - r.start_s for r in spans), 1),
                        at_s=self._picture(p, first),
                        score=min(1.0, (p.score + 2 * pull) / 16),
                        versions=list(p.variants))  # fmt: skip
            f = found.setdefault(p.format, Format(
                p.format, self.GROUP.get(p.format, "action"), spec.label,
                spec.structure[:1].upper() + spec.structure[1:] + ".", []))  # fmt: skip
            f.ideas.append(idea)
        for f in found.values():
            f.ideas.sort(key=lambda i: -i.score)
            have = list(dict.fromkeys(v for i in f.ideas for v in i.versions))
            if len(have) > 1:
                f.options = [_choice("version", "Version",
                                     [(v, VARIANTS[v].label) for v in have], have[0])]  # fmt: skip
        return list(found.values())

    @staticmethod
    def _picture(p: Any, first: Any) -> float:
        """A frame from the footage itself: a peak can lie past the cut, on a title screen."""
        if p.events:  # just before the kill
            return max(round(float(p.events[-1]["src_s"]) - 3.0, 1), 0.0)
        r = p.segments[-1] if p.segments else p.beat
        if first is not None and (r is None or r.start_s <= first.peak_s <= r.end_s):
            return round(float(first.peak_s), 1)
        return round(float(r.start_s + r.end_s) / 2, 1) if r else 0.0

    def _find(self, p: Pick, game: str, scan: bool) -> tuple[Any, str]:
        """The planned Short that was picked, and the version to cut."""
        plan = next((x for x in self._clips.plans(p.project_id, game, scan=scan) if x.key == p.idea
                     and x.format == p.format.split(":", 1)[1]), None)  # fmt: skip
        if plan is None:
            raise NotFoundError("this moment is gone; the stream was analysed again")
        v = str(p.options.get("version") or "")
        return plan, v if v in plan.variants else plan.variants[0]

    def preview(self, s: Stream, p: Pick) -> Preview:
        plan, v = self._find(p, s.game, scan=False)
        cuts = self._clips.plan_ranges(p.project_id, plan, v, None)
        deaths = [float(e["src_s"]) for e in plan.events if e.get("role") == "death"]
        kills = [float(e["src_s"]) for e in plan.events if e.get("role") == "kill"]
        parts = []
        for r in cuts:
            what = ("Death" if any(r.start_s <= t <= r.end_s for t in deaths) else
                    "The win" if any(r.start_s <= t <= r.end_s for t in kills) else "")  # fmt: skip
            parts.append(Part(r.start_s, r.end_s, what))
        note = "Titles, music and effects come when you make it."
        if plan.split:
            note = "The parry from your other game plays under this one. " + note
        return Preview(parts, note)

    def make(self, p: Pick, step: Step) -> Made:
        name = self._queries.project(p.project_id).name
        game = detect_game(name) or ""
        plan, v = self._find(p, game, scan=True)
        step("cutting the moment and writing its title")
        top = sorted(self._videos(game), key=lambda x: -(x.get("metrics") or {}).get("views", 0))
        titles = ("Titles of the most-viewed Shorts of this game (match their voice, not words):\n"
                  + "\n".join(f"- {x['title']}" for x in top[:15])) if top else ""  # fmt: skip
        named = str(p.options.get("game") or "") or None
        clip = self._clips.make_plan(p.project_id, plan, v, named, titles)
        return Made([clip], folder=f"stories/{plan.format}")


class ResearchedSource:
    """Formats measured on YouTube for this game, from the moments that fit them."""

    id = "top"
    GROUP: ClassVar = {"lore": "cinematic", "quote": "cinematic", "discovery": "cinematic",
             "unexpected": "funny", "fail": "funny", "boss": "boss"}  # fmt: skip

    def __init__(self, trending: Any, voiceover: Any) -> None:
        self._trending, self._voice = trending, voiceover

    def formats(self, s: Stream) -> list[Format]:
        if not s.game or not s.moments:
            return []
        try:
            plan = self._trending.plan(s.project_id, s.game, ai=False)
        except SphuraError:
            return []  # not researched for this game yet
        st = self._voice.status()
        ready = [(v["id"], v["label"]) for v in st["voices"] if v["ready"]]
        voice = [_choice("voice", "Commentary", [("", "None"), *ready], "")] if ready else []
        out = []
        for f in plan["formats"]:
            mine = [m for m in plan["moments"] if m["format"] == f["id"]][:6]
            if not f["makeable"] or not mine:
                continue
            views = (f["evidence"] or {}).get("median_views")
            out.append(Format(
                f["id"], self.GROUP.get(f["id"], "action"), f"{f['label']}, as top Shorts do it",
                f["edit"], [Idea(m["candidate_id"], m["title"] or f["label"], m["what"][:160],
                                 min(f["length_s"], m["end_s"] - m["start_s"]),
                                 at_s=(m["start_s"] + m["end_s"]) / 2, score=m["score"] / 100)
                            for m in mine], voice,
                f"Half of these get over {int(views):,} views" if views else ""))  # fmt: skip
        return out

    def preview(self, s: Stream, p: Pick) -> Preview:
        return _moments_parts([m for m in s.moments if m.candidate.id == p.idea],
                              "The whole moment. The Short is cut from it.")  # fmt: skip

    def make(self, p: Pick, step: Step) -> Made:
        fid = p.format.split(":", 1)[1]
        game = detect_game(self._trending.name_of(p.project_id)) or ""
        step("cutting the moment and writing its title")
        made = self._trending.make(p.project_id, game, [{"candidate_id": p.idea, "format": fid}])
        clips = [c for _, cs in made for c in cs]
        voice = str(p.options.get("voice") or "")
        for c in clips if voice else []:
            step("writing and recording the commentary")
            script = self._voice.script_for_clip(c.id, voice)
            if script.get("lines"):
                self._voice.apply(c, voice, script["lines"])
        return Made(clips, folder=f"trending/{fid}")


class StyleSource:
    """The three classic styles over the stream's best moments."""

    id = "style"
    STYLES: ClassVar = {
        "hype": ("action", "Hype edits", "Cold open, zooms, slow motion and sound effects."),
        "cinematic": ("cinematic", "Cinematic edits", "Dark grade, cuts on the beat."),
        "meme": ("funny", "Meme captions", "White caption bar: the setup, then the punchline."),
    }

    def __init__(self, clips: Any) -> None:
        self._clips = clips

    def formats(self, s: Stream) -> list[Format]:
        good = [m for m in s.moments if m.tier in (HighlightTier.TOP, HighlightTier.STRONG)]
        pool = good or s.moments
        if not pool:
            return []
        n = [(str(i), str(i)) for i in range(1, min(8, len(s.moments)) + 1)]
        options = [_choice("count", "How many", n, str(min(3, len(pool), len(n)))), LENGTH,
                   _tick("maybe", "Weaker moments too", not good),
                   _tick("plain", "No effects"), _tick("bar", "Caption bar")]  # fmt: skip
        out = []
        for k, (group, name, about) in self.STYLES.items():
            opts = [o for o in options if not (k == "meme" and o["id"] == "bar")]
            best = _moment_idea(pool[0], "best")
            out.append(Format(k, group, name, about, [Idea(
                "best", "Your best moments", f"Starts with “{best.title}”.",
                at_s=best.at_s, score=0.35)], opts))  # fmt: skip
        return out

    def preview(self, s: Stream, p: Pick) -> Preview:
        if p.idea != "best":
            return _moments_parts([m for m in s.moments if m.candidate.id == p.idea], "")
        n = int(p.options.get("count") or 3)
        use = self._clips.select(s.project_id, n, bool(p.options.get("maybe")))
        return _moments_parts(use, EACH, True)

    def make(self, p: Pick, step: Step) -> Made:
        style, o = p.format.split(":", 1)[1], p.options
        step("picking moments and writing titles")
        only = [p.idea] if p.idea != "best" else None
        length = float(o["length"]) if o.get("length") else None
        clips = self._clips.generate(
            p.project_id, int(o.get("count") or 3), None, bool(o.get("maybe")),
            AspectRatio.VERTICAL, None, not o.get("plain"), style, str(o.get("game") or "") or None,
            length, True if o.get("bar") else None, only=only,
        )  # fmt: skip
        if not clips:
            raise SphuraError("No moment is strong enough. Tick “Weaker moments too” to use them.")
        return Made(clips, folder=style)


class AutoSource:
    """The import workflow's own choice: a balanced few across formats."""

    id = "auto"

    def __init__(self, workflow: Any, queries: Any, clips: Any) -> None:
        self._workflow, self._queries, self._clips = workflow, queries, clips

    def formats(self, s: Stream) -> list[Format]:
        good = [m for m in s.moments if m.tier in (HighlightTier.TOP, HighlightTier.STRONG)]
        if not good:
            return []
        return [Format("mix", "action", "Best moments, mixed",
                       "SPHURA picks the strongest moments and the style that suits each.",
                       [Idea("mix", "Let SPHURA choose", at_s=round(good[0].candidate.peak_s, 1),
                             score=0.3)],
                       [_choice("count", "How many", [(str(i), str(i)) for i in range(1, 7)],
                                "3")])]  # fmt: skip

    def preview(self, s: Stream, p: Pick) -> Preview:
        use = self._clips.select(s.project_id, int(p.options.get("count") or 3))
        return _moments_parts(use, EACH, True)

    def make(self, p: Pick, step: Step) -> Made:
        a = next((a for a in self._queries.assets(p.project_id) if a.media_info), None)
        if a is None or not Path(a.source_uri).is_file():
            raise SphuraError("The recording was moved or deleted")
        n = int(p.options.get("count") or 3)
        name = self._queries.project(p.project_id).name
        self._workflow.start_run(a.source_uri, name, options={"top": n, "count": n})
        return Made(note="Choosing the moments. They appear below as they finish.", rendered=True)


class BossMontageSource:
    """The boss-only montage, which has its own arranging screen."""

    id = "montage"

    def __init__(self, reels: Any) -> None:
        self._reels = reels

    @staticmethod
    def _seen(s: Stream) -> list[Any]:
        return [m for m in s.moments if m.candidate.judgement
                and any(t.startswith("boss") for t in m.candidate.judgement.tags)]  # fmt: skip

    def formats(self, s: Stream) -> list[Format]:
        b = s.bible
        seen = self._seen(s)
        if b is None or (len(b.fights) < 2 and len(seen) < 2):
            return []
        at = seen[0].candidate.peak_s if seen else b.fights[0].start_s
        return [Format("boss", "boss", "Boss montage",
                       "Entrances, parry chains and finishers from every boss fight. You arrange "
                       "it before it renders.",
                       [Idea("boss", "All boss fights in one video", duration_s=60,
                             at_s=round(at, 1), score=0.5)])]  # fmt: skip

    def preview(self, s: Stream, p: Pick) -> Preview:
        return _moments_parts(self._seen(s), "The boss moments it chooses from. You trim and order "
                              "the final ones on the next screen.")  # fmt: skip

    def make(self, p: Pick, step: Step) -> Made:
        step("finding the boss fights")
        r = self._reels.create_boss(p.project_id)
        while self._reels.get(r["id"])["status"] == "picking":
            time.sleep(0.5)
        return Made(reel_id=str(r["id"]))


class LoreSource:
    """Approved Lore Studio scripts told with this stream's footage."""

    id = "lore"

    def __init__(self, scripts: Any, voiceover: Any) -> None:
        self._scripts, self._voice = scripts, voiceover

    def formats(self, s: Stream) -> list[Format]:
        ready = self._scripts.approved(s.project_id)
        st = self._voice.status()
        voices = [(v["id"], v["label"]) for v in st["voices"] if v["ready"]]
        if not ready or not voices:
            return []
        have = {v for v, _ in voices}
        usual = st["default"] if st["default"] in have else voices[0][0]
        return [Format("script", "cinematic", "Lore Short",
                       "Your approved script, voiced and cut to the scenes it talks about.",
                       [Idea(x["id"], x["title"], duration_s=x["seconds"],
                             said=[g["text"] for g in x["segments"]], score=0.8) for x in ready],
                       [_choice("voice", "Voice", voices, usual)])]  # fmt: skip

    def preview(self, s: Stream, p: Pick) -> Preview:
        x = next((x for x in self._scripts.approved(s.project_id) if x["id"] == p.idea), None)
        if x is None:
            raise NotFoundError("that script is gone")
        parts = [Part(sc["start_s"], sc["end_s"], g["text"], project_id=sc.get("project_id") or "")
                 for g in x["segments"] for i in g.get("scenes") or []
                 if (sc := x["scenes"].get(i)) and sc["end_s"] > sc["start_s"]]  # fmt: skip
        return Preview(parts, "The scenes behind each line. They are cut to the narration.")

    def make(self, p: Pick, step: Step) -> Made:
        voice = str(p.options.get("voice") or self._voice.status()["default"])
        self._scripts.make_short(p.idea, voice)
        while (sh := self._scripts.get(p.idea)["short"])["status"] == "working":
            step(sh.get("step") or "making the lore Short")
            time.sleep(0.5)
        if sh["status"] != "ready":
            raise SphuraError(sh.get("error") or "the lore Short failed")
        return Made([self._scripts.clip(sh["clip_id"])], rendered=True)


class PromptSource:
    """A video described in the creator's own words. It has no cards: the prompt is the idea."""

    id = "film"

    def __init__(self, films: Any) -> None:
        self._films = films

    def formats(self, s: Stream) -> list[Format]:
        return []

    def preview(self, s: Stream, p: Pick) -> Preview:
        plan = self._films.plan(p.project_id, p.options, p.seed, lambda _: None)
        parts = [Part(q.a, q.b, text, q.slow, q.take.src)
                 for q, text in zip(plan.pieces, self._films.describe(plan), strict=True)]  # fmt: skip  # noqa: E501
        note = f"{plan.t.logline} {' '.join(w.rstrip('.') + '.' for w in plan.t.why)}".strip()
        if not plan.by_ai:
            note += " Written without the AI: start Ollama for an edit written from your words."
        return Preview(parts, note, plan.t.title)

    def make(self, p: Pick, step: Step) -> Made:
        return Made([self._films.make(p.project_id, p.options, p.seed, step)], folder="Films")


class SaidSource:
    """The streamer's own lines with what the game did to him (see application.reactions)."""

    id = "said"

    def __init__(self, reactions: Any) -> None:
        self._reactions = reactions

    def formats(self, s: Stream) -> list[Format]:
        ideas = [Idea(m.id, f"\u201c{polite(m.quote)}\u201d", m.hook, m.b - m.a,
                      at_s=round(m.turn, 1), score=min(m.score / 4, 1.0))
                 for m in self._reactions.moments(s.project_id)[:8]]  # fmt: skip
        return [Format("moment", "funny", "Your reactions",
                       "What you said and what the game did right after, ending on your face.",
                       ideas)]  # fmt: skip

    def preview(self, s: Stream, p: Pick) -> Preview:
        m = self._reactions.moment(s.project_id, p.idea)
        return Preview([Part(m.a, m.b, polite(m.quote))], "Silences are cut out when it is made.")

    def make(self, p: Pick, step: Step) -> Made:
        return Made([self._reactions.make(p.project_id, p.idea, step)], folder="Reactions")


def all_sources(
    *, radar: Any, studio: Any, clips: Any, queries: Any, research: Any, trending: Any,
    voiceover: Any, workflow: Any, reels: Any, lore_scripts: Any, films: Any, reactions: Any,
) -> list[Source]:  # fmt: skip
    return [
        TrendSource(radar, studio),
        RecipeSource(studio),
        PlanSource(clips, queries, research),
        ResearchedSource(trending, voiceover),
        StyleSource(clips),
        AutoSource(workflow, queries, clips),
        BossMontageSource(reels),
        LoreSource(lore_scripts, voiceover),
        PromptSource(films),
        SaidSource(reactions),
    ]


def export_folder(stream_name: str, folder: str, style: str) -> Path:
    return shorts_folder(stream_name).joinpath(*(folder or style).split("/"))
