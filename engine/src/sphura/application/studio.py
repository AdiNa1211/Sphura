"""The creative studio: turns a recording's story into edits that are made things.

It builds the story bible from what analysis already stored, asks the recipes (and the LLM
director) what the recording can become, and compiles the chosen idea into an ordinary Clip
that opens in the timeline editor."""

from __future__ import annotations

import json
import logging
import random
import threading
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np

from sphura.application.clips import ClipService
from sphura.application.events import EventService
from sphura.application.queries import QueryService
from sphura.application.voiceover import VoiceoverService
from sphura.domain.errors import NotFoundError, SphuraError
from sphura.domain.models import Clip
from sphura.pipeline import (
    boss,
    concepts,
    craft,
    direction,
    director,
    footage,
    grammar,
    scriptwriter,
    soundplan,
    story,
    trend_forms,
)
from sphura.pipeline.screenplay import Screenplay
from sphura.ports.ai import LLMProvider
from sphura.ports.repositories import MediaAssetRepository

log = logging.getLogger(__name__)
SEE = 12  # frames shown to the script writer at once: what the local model reads well
SURE_SPEECH = 0.6  # below this the transcript is often a guess at game noise

class StudioService:
    def __init__(
        self,
        queries: QueryService,
        assets: MediaAssetRepository,
        events: EventService,
        clips: ClipService,
        llm: LLMProvider | None,
        budget: Callable[[str], int] | None = None,
        voice: VoiceoverService | None = None,
        sounds: Path | None = None,
    ) -> None:
        self._sounds = sounds
        self._budget = budget
        self._voice = voice
        self._queries = queries
        self._assets = assets
        self._events = events
        self._clips = clips
        self._llm = llm
        # Written scripts by (stream, trend, seed): what you previewed is what gets made
        self._scripts: dict[tuple[str, str, int], scriptwriter.Script] = {}
        self._looks: dict[tuple[str, int], str] = {}  # (recording, second): what is in the picture
        self._writing = threading.Lock()

    def bible(self, project_id: str, asset_id: str | None = None) -> story.Bible:
        pool = [
            a for a in self._assets.list_for_project(project_id)
            if a.media_info is not None and a.media_info.video
        ]  # fmt: skip
        asset = next((a for a in pool if a.id == asset_id), None) if asset_id else None
        found = self._events.cached(project_id)
        if asset is None:
            died = found[0] if found else {}
            asset = max(pool, key=lambda a: len(died.get(a.id, [])), default=None)
        if asset is None or asset.media_info is None:
            raise NotFoundError("this project has no video to build a story from")
        v = asset.media_info.primary_video
        dur = asset.media_info.duration_s
        deaths = found[0].get(asset.id, []) if found else []
        kills = found[1].get(asset.id, []) if found else []
        parries = found[2].get(asset.id, []) if found else []
        ranked, moments = self._judged(project_id, asset.id)
        kills = [k for k in kills if not boss._cutscene_bar(ranked, asset.id, k.start_s, k.end_s)]
        fights, cut, banners = self._fights(project_id, asset.id)
        game = self._queries.game_profile(project_id).name
        speech = self._speech(project_id)
        live = None
        mo = None
        dim = None
        cuts = None
        hop = 0.5
        try:
            tl = self._queries.signals(project_id)
            f = tl.features
            live = footage.live_mask(f["still"], f["brightness"], f["motion"])
            hop = tl.hop_s
            mo = f["motion"] / max(float(np.median(f["motion"])), 1e-6)
            dim = f["brightness"] / max(float(np.median(f["brightness"])), 1e-6)
            if "cut" in f:
                cuts = f["cut"] / max(float(np.median(f["cut"])), 1e-6)
        except (NotFoundError, KeyError):
            pass
        tall = v.display_height > v.display_width
        return story.build(asset.id, dur, tall, game, deaths, kills, parries, moments,
                           live=live, hop_s=hop, motion=mo, fights=fights,
                           banners=banners, dim=dim, speech=speech, cut_fights=cut,
                           cuts=cuts)  # fmt: skip

    def _judged(self, project_id: str, asset_id: str) -> tuple[list[Any], list[dict[str, Any]]]:
        """What the AI judge saw in each moment of one recording."""
        try:
            ranked = self._queries.highlights(project_id)
        except NotFoundError:
            return [], []
        moments = []
        for r in ranked:
            c, j = r.candidate, r.candidate.judgement
            if c.asset_id != asset_id or j is None:
                continue
            moments.append({"a": c.range.start_s, "b": c.range.end_s, "peak": c.peak_s,
                            "category": j.category.value if j.category else "",
                            "tags": j.tags, "names": j.names, "quality": j.quality,
                            "what": j.what_happens})  # fmt: skip
        return ranked, moments

    def judged(self, project_id: str, asset_id: str) -> list[dict[str, Any]]:
        return self._judged(project_id, asset_id)[1]

    # ------------------------------------------------------------ original scripts

    def material(self, project_id: str, b: story.Bible) -> scriptwriter.Material:
        _, moments = self._judged(project_id, b.asset_id)
        return scriptwriter.gather(b, moments, random.Random(f"{b.asset_id}:material"))

    def script(
        self, project_id: str, key: str, trend: dict[str, Any] | None, seed: int,
        step: Callable[[str], None] = lambda _: None,
    ) -> tuple[scriptwriter.Script, scriptwriter.Material, story.Bible]:  # fmt: skip
        """An original script for this footage (about a minute with a local model), kept so the
        preview and the Short are the same."""
        if self._llm is None:
            raise SphuraError("Start Ollama to write original scripts")
        b = self.bible(project_id)
        m = self.material(project_id, b)
        k = (project_id, key, seed)
        with self._writing:
            s = self._scripts.get(k)
            if s is None:
                rng = random.Random(f"{b.asset_id}:{key}:{seed}")
                self._look(b, m, step)
                try:
                    s = scriptwriter.compose(self._llm, m, trend, self._told(), rng, step)
                except scriptwriter.NoFit as e:
                    raise SphuraError(f"SPHURA passed on this one: {e}") from e
                if s is None:
                    raise SphuraError("No script was good enough this time. Try again")
                self._scripts[k] = s
        return s, m, b

    def _look(
        self, b: story.Bible, m: scriptwriter.Material, step: Callable[[str], None]
    ) -> None:
        """Lets the AI see the clips, a dozen at a time at most, so a script starts from what is
        in the picture. Without frames the script still has the facts."""
        def at(t: scriptwriter.Take) -> float:
            return max(0.0, t.at - (1.5 if t.kind == "death" else 0.0))

        want = [t for t in m.takes if t.kind != "parries" and (b.asset_id, int(t.at)) not in
                self._looks]  # fmt: skip
        order = {"funny": 0, "win": 0, "moment": 1, "death": 2, "fight": 2, "walk": 3}
        want = sorted(want, key=lambda t: order.get(t.kind, 4))[:SEE]
        if want and self._llm is not None and not any(a == b.asset_id for a, _ in self._looks):
            step("watching the clips")
            frames = self._clips.stills(b.asset_id, [at(t) for t in want])
            try:
                seen = scriptwriter.look(self._llm, want, frames) if frames else {}
            except Exception as e:
                log.warning("couldn't look at the clips: %s", e)
                seen = {}
            for t in want:
                if t.id in seen:
                    self._looks[(b.asset_id, int(t.at))] = seen[t.id]
        for t in m.takes:
            t.seen = self._looks.get((b.asset_id, int(t.at)), "")

    def written(self, project_id: str, key: str, seed: int) -> scriptwriter.Script | None:
        return self._scripts.get((project_id, key, seed))

    def _told(self) -> list[dict[str, Any]]:
        """Scripts already written or made, newest first, so nothing is told twice."""
        made = [
            (p.created_at, c.publish["script"]) for p in self._queries.list_projects(1000)
            for c, _ in self._queries.all_clips(p.id) if c.publish.get("script")
        ]  # fmt: skip
        out = [s.to_dict() for s in reversed(self._scripts.values())]
        titles = {s["title"] for s in out}
        made.sort(key=lambda x: x[0], reverse=True)
        return out + [s for _, s in made if s.get("title") not in titles]

    def script_play(self, project_id: str, key: str, trend: dict[str, Any] | None,
                    seed: int) -> Screenplay:  # fmt: skip
        """The script cut to estimated line lengths, to watch before it is made."""
        s, m, b = self.script(project_id, key, trend, seed)
        scenes, about = scriptwriter.stage(s, m)
        sp = trend_forms.finish(key, scenes, about, b, seed)
        if sp is None:
            raise SphuraError("The script came out too long. Try again")
        return sp

    def make_script(
        self, project_id: str, key: str, trend: dict[str, Any] | None, seed: int,
        step: Callable[[str], None] = lambda _: None,
    ) -> str:  # fmt: skip
        s, m, b = self.script(project_id, key, trend, seed, step)

        def write(speak: trend_forms.Durations | None) -> Screenplay | None:
            scenes, about = scriptwriter.stage(s, m)
            return trend_forms.finish(key, scenes, about, b, seed, speak, self._theme(trend))

        return self._tell(project_id, b, write, step, s.to_dict())

    def _theme(self, trend: dict[str, Any] | None) -> dict[str, Any] | None:
        """The music the user added for a trend. The chant stays with SPHURA's own version."""
        kit = self._kit(str((trend or {}).get("form") or "")) if trend else None
        return {**kit, "chants": {}} if kit else None

    def _speech(self, project_id: str) -> list[tuple[float, float, str]]:
        try:
            t = self._queries.transcript(project_id)
        except NotFoundError:
            return []
        said = [s for s in t.segments if s.text.strip() and s.confidence >= SURE_SPEECH]
        return [(s.start_s, s.end_s, s.text.strip()) for s in said]

    def _fights(
        self, project_id: str, asset_id: str
    ) -> tuple[list[Any], list[Any], list[tuple[float, float]]]:
        """The fights of a recording, the ones scanned only in part, and
        the defeat banner at the end of each (none while the
        fight scan is still running: the story is then built without them)."""
        # Only what was found before: reading a stream never starts a scan
        ready = self._events.ready(project_id)
        found = (self._events.fights(project_id) if ready else None) or {}
        every = found.get(asset_id, [])
        whole = [f for f in every if not f.cut]
        part = [f for f in every if f.cut]
        return whole, part, self._events.banners_saved(project_id, asset_id)

    @property
    def has_ai(self) -> bool:
        return self._llm is not None

    def clip(self, clip_id: str) -> Clip:
        return self._queries.clip(clip_id)

    def scan(self, project_id: str) -> None:
        """Start (or continue) the background check for deaths, fights and wins."""
        self._events.fights(project_id)

    def scan_progress(self, project_id: str) -> dict[str, Any] | None:
        return self._events.progress(project_id)

    def scanning(self, project_id: str) -> str | None:
        return self._events.scanning(project_id)

    def banners(self, asset_id: str, a: float, b: float) -> list[tuple[float, float]]:
        return self._events.banners(asset_id, a, b)

    def ready(self, project_id: str) -> bool:
        return self._events.ready(project_id)

    def make(self, project_id: str, key: str, seed: int = 0) -> str:
        b = self.bible(project_id)
        sp: Screenplay | None
        if key == "wildcard":
            sp = director.direct(self._llm, b, seed)
        else:
            sp = next((s for s in concepts.propose(b, seed, b.duration_s) if s.key == key), None)
        if sp is None:
            raise NotFoundError("this recording does not support that idea (yet)")
        return self._cut(project_id, b, sp).id

    def trend_ideas(
        self, project_id: str, seed: int = 0, bible: story.Bible | None = None
    ) -> dict[str, Any]:
        """What each trend form would be with this recording (lengths estimated)."""
        b = bible or self.bible(project_id)
        found = {k: trend_forms.write(k, b, seed) for k in trend_forms.FORMS}
        return {"ideas": {k: sp for k, sp in found.items() if sp is not None},
                "verified": b.verified, "scanning": self._events.scanning(project_id),
                "deaths": len(b.of("death"))}  # fmt: skip

    def make_trend(
        self, project_id: str, form: str, seed: int = 0, brief: str = "",
        step: Callable[[str], None] = lambda _: None,
    ) -> str:  # fmt: skip
        """A trend form as an editable Short. The narrator speaks first, so every shot is cut
        to the real length of its line. form "ai": the AI director follows `brief`."""
        step("reading the story of this stream")
        b = self.bible(project_id)
        if form == "ai":
            sp = director.direct(self._llm, b, seed, brief)
            if sp is None:
                raise NotFoundError("The AI couldn't turn this trend into an edit of this stream")
            return self._cut(project_id, b, sp).id
        kit = self._kit(form)
        return self._tell(project_id, b, lambda speak: trend_forms.write(form, b, seed, speak, kit),
                          step)  # fmt: skip

    def _tell(
        self, project_id: str, b: story.Bible,
        write: Callable[[trend_forms.Durations | None], Screenplay | None],
        step: Callable[[str], None], script: dict[str, Any] | None = None,
    ) -> str:  # fmt: skip
        """A narrated edit: record the lines, cut the shots to them, lay the voice on top."""
        voice = self._narrator(write(None))

        def speak(lines: list[str]) -> list[float]:
            if self._voice is None or not voice or not any(lines):
                return trend_forms.estimate(lines)
            step("recording the narrator")
            said = [{"text": t} for t in lines if t]
            took = iter(self._voice.durations(said, voice, None))
            return [next(took) if t else 0.0 for t in lines]

        sp = write(speak)
        if sp is None:
            raise NotFoundError("this recording does not have the moments for that trend")
        step("cutting the shots to the words")
        clip = self._cut(project_id, b, sp, script)
        if sp.lines and self._voice is not None and voice:
            lines = [{"text": x.text} for x in sp.lines]
            self._voice.apply(clip, voice, lines, [x.at for x in sp.lines])
        return clip.id

    def _kit(self, form: str) -> dict[str, Any] | None:
        """The user's own sounds for a format: <data>/trend_sounds/<form>/kit.json."""
        if self._sounds is None:
            return None
        folder = self._sounds / trend_forms.KITS.get(form, form)
        try:
            kit: dict[str, Any] = json.loads((folder / "kit.json").read_text(encoding="utf-8"))
            theme = [(kit, "theme")] if kit.get("theme") else []
            for f, key in [*theme, *((c, "file") for c in kit["chants"].values())]:
                f[key] = str(folder / f[key])
                if not Path(f[key]).is_file():
                    return None
            return kit
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _narrator(self, sp: Screenplay | None) -> str:
        """The installed voice that suits the edit; "" when no voice is installed."""
        if self._voice is None or sp is None or not sp.voice:
            return ""
        ready = {v["id"] for v in self._voice.status()["voices"] if v["ready"]}
        want = {"story": ("qwen_story", "en_george"), "town": ("en_town",)}.get(
            sp.voice, ("qwen_gamer", "en_michael")
        )
        return next((v for v in (*want, "en_michael") if v in ready), "")

    def _cut(
        self, project_id: str, b: story.Bible, sp: Screenplay, script: dict[str, Any] | None = None
    ) -> Clip:
        why = grammar.refuse(sp)
        if why:
            raise NotFoundError(why)
        polished = craft.polish(sp, b)
        per_10s = self._budget(project_id) if self._budget else grammar.BUDGET_PER_10S
        notes = grammar.treat(sp, per_10s)
        sp.why += polished + soundplan.plan(sp)
        d = direction.build(sp, b.game, notes)
        return self._clips.studio_short(project_id, b.asset_id, sp, b.game, asdict(d), script)
