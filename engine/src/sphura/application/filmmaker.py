"""One creative prompt to a finished Short: SPHURA picks the footage, finds the story in it,
cuts it, frames it, writes its score and hands over an ordinary Clip for the timeline editor.

The parts that think are in `pipeline.film` (story), `pipeline.cinescore` (music) and
`pipeline.filmlook` (picture); `filmgather` watches the footage. This service joins them."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sphura.application.filmgather import (
    WINS,
    Battle,
    Reel,
    Watcher,
    battles,
    believe,
    choose,
    order_key,
    series,
    words_of,
)
from sphura.domain.errors import NotFoundError, SphuraError
from sphura.domain.models import Clip, TextOverlay, new_id
from sphura.pipeline import cinescore, film, filmlook
from sphura.pipeline.film import TONES, Brief, Material, Piece, Treatment
from sphura.pipeline.stage_layout import StageLayout
from sphura.pipeline.story import build
from sphura.pipeline.tracks import choose_mix_track
from sphura.ports.ai import LLMProvider

log = logging.getLogger(__name__)
SCORE = "Score for this Short"  # the audio track's name; a new score replaces it
SCORE_DB, LEVEL_DB = -5.0, 1.0  # the score against the game; the whole mix
LOUD = {"game": -21.0, "face": -23.0, "release": -16.0, "black": -60.0}  # each part's level
HANDLE_S = 4.0  # footage kept around a shot taken from another recording, for trimming
MOST_REELS = 6
SHOWN_OFTEN = 3  # moments with the boss's name on screen before a stream counts as his
Step = Callable[[str], None]


class Plan:
    """A film before it is cut: what you preview is what gets made."""

    def __init__(
        self,
        brief: Brief,
        reels: list[Reel],
        m: Material,
        t: Treatment,
        pieces: list[Piece],
        seed: int,
        by_ai: bool,
    ) -> None:
        self.brief, self.reels, self.m, self.t = brief, reels, m, t
        self.pieces, self.seed, self.by_ai = pieces, seed, by_ai

    @property
    def seconds(self) -> float:
        return sum(p.dur for p in self.pieces)


class FilmService:
    def __init__(
        self,
        queries: Any,
        assets: Any,
        studio: Any,
        clips: Any,
        clip_repo: Any,
        stages: Any,
        watcher: Watcher,
        llm: LLMProvider | None,
        ingest: Any,
        stitcher: Any,
        analysis: Any,
        root: Path,
    ) -> None:
        self._queries, self._assets, self._studio, self._clips = queries, assets, studio, clips
        self._repo, self._stages, self._watch, self._llm = clip_repo, stages, watcher, llm
        self._ingest, self._stitch, self._analysis, self._root = ingest, stitcher, analysis, root
        self._plans: dict[str, Plan] = {}
        self._streams: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ which footage

    def _analysed(self, project_id: str) -> bool:
        try:
            return bool(self._queries.highlights(project_id))
        except NotFoundError:
            return False

    def streams(self, project_id: str, o: dict[str, Any]) -> list[str]:
        """The recordings a request uses, in story order: the ones you ticked, or the ones that
        fit its words and the part that continues this stream."""
        names = {p.id: p.name for p in self._queries.list_projects(1000)}
        ticked = [s for s in o.get("streams") or [] if s in names]
        if ticked:
            return sorted(dict.fromkeys(ticked), key=lambda s: order_key(names[s]))[:MOST_REELS]
        key = json.dumps([project_id, o.get("prompt")])
        if key not in self._streams:
            self._streams[key] = self._fitting(project_id, str(o.get("prompt") or ""), names)
        return self._streams[key]

    def _fitting(self, project_id: str, prompt: str, names: dict[str, str]) -> list[str]:
        """This stream always, then the streams that show the bosses the words name, or whose
        title names what they ask for, then the part this one goes on in. Best ones first."""
        want = words_of(prompt)
        said = " ".join(re.findall(r"[a-z]+", prompt.lower()))
        found = {project_id: 1000.0}
        mine = order_key(names.get(project_id, ""))
        for pid, name in names.items():
            if pid == project_id or name.startswith(("Film \u00b7", "Lore \u00b7")):
                continue
            k = order_key(name)
            next_to = (
                k[0] == mine[0]
                and bool(mine[0])
                and len(k[1]) == len(mine[1]) > 0
                and k[1][:-1] == mine[1][:-1]
                and abs(k[1][-1] - mine[1][-1]) <= 1
            )
            if not self._analysed(pid):
                continue
            named = want & (words_of(name) - words_of(series(names.get(project_id, ""))))
            shown = self._shows(pid, said)
            if shown >= SHOWN_OFTEN:
                found[pid] = 100.0 + shown
            elif next_to and self._joined(project_id, pid, mine[1] < k[1]):
                found[pid] = 90.0
            elif named and not self._shows(project_id, said):
                found[pid] = float(len(named))  # nothing here shows it by name: go by titles
        best = sorted(found, key=lambda s: -found[s])[:MOST_REELS]
        return sorted(best, key=lambda s: order_key(names.get(s, "")))

    def _joined(self, here: str, there: str, after: bool) -> bool:
        """Whether a fight left open in one stream goes on in the next."""
        first, second = (here, there) if after else (there, here)
        try:
            if not (self._studio.ready(first) and self._studio.ready(second)):
                return False
            a, b = self._studio.bible(first), self._studio.bible(second)
        except NotFoundError:
            return False
        return bool(a.arcs and not a.arcs[-1].won and (b.arcs or b.of("kill")))

    def _shows(self, project_id: str, said: str) -> int:
        """In how many moments of a stream a name the request spells out is on screen."""
        n = 0
        for r in self._queries.highlights(project_id):
            j = r.candidate.judgement
            tidy = [" ".join(re.findall(r"[a-z]+", x.lower())) for x in (j.names if j else ())]
            n += any(len(x) > 3 and words_of(x) and f" {x} " in f" {said} " for x in tidy)
        return n

    def waiting_for(self, project_id: str, o: dict[str, Any]) -> tuple[str, str] | None:
        """(stream, "analysis" | "fights") that must be read before this film can be made."""
        for s in self.streams(project_id, o):
            if not self._analysed(s):
                return s, "analysis"
            if not self._studio.ready(s):
                return s, "fights"
        return None

    def analyse(self, project_id: str) -> Any:
        return self._analysis.start(project_id)

    def _reel(self, project_id: str) -> Reel:
        try:
            b = self._studio.bible(project_id)
        except NotFoundError:  # no moments worth judging, but still footage
            a = self._assets.list_for_project(project_id)[0]
            b = build(a.id, a.media_info.duration_s, True, "", [], [], [], [])
        asset = self._assets.get(b.asset_id)
        if not Path(asset.source_uri).is_file():
            raise SphuraError(
                f"The recording {Path(asset.source_uri).name} can't be found. Reconnect its drive, "
                "or import the file once from where it is now"
            )
        return Reel(
            project_id,
            self._queries.project(project_id).name,
            asset,
            b,
            self._stages.of(b.asset_id),
        )

    def _judged(self, r: Reel) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self._studio.judged(r.project_id, r.asset.id)
        return found

    # ------------------------------------------------------------ the plan

    @staticmethod
    def _key(project_id: str, o: dict[str, Any], seed: int) -> str:
        return hashlib.sha1(json.dumps([project_id, o, seed], sort_keys=True).encode()).hexdigest()

    def plan(self, project_id: str, o: dict[str, Any], seed: int, step: Step) -> Plan:
        key = self._key(project_id, o, seed)
        with self._lock:
            if key in self._plans:
                return self._plans[key]
        made = self._plan(project_id, o, seed, step)
        with self._lock:
            self._plans[key] = made
            while len(self._plans) > 24:
                self._plans.pop(next(iter(self._plans)))
        return made

    def _plan(self, project_id: str, o: dict[str, Any], seed: int, step: Step) -> Plan:
        prompt = str(o.get("prompt") or "").strip()
        if len(prompt) < 4:
            raise SphuraError("Describe the video you want first")
        before = self._before(o.get("from_clip"))
        change = str(o.get("change") or "")
        b = film.read_brief(prompt, o, change)
        if before and change:
            b.before = before["treatment"]
        wait = self.waiting_for(project_id, o)
        if wait is not None:
            name = self._queries.project(wait[0]).name
            raise SphuraError(
                f"SPHURA has to read \u201c{name}\u201d first. Press Create and it does "
                "that before it cuts the video"
            )
        step("choosing the footage")
        reels = [self._reel(s) for s in self.streams(project_id, o)]
        found = battles(reels)
        if self._llm is not None:
            step("reading your idea")
            try:
                b = film.ask_brief(
                    self._llm, b, list(dict.fromkeys(x.boss for x in found if x.boss))
                )
            except Exception as e:  # the words themselves still say a lot
                log.warning("the AI couldn't read the request: %s", e)
        if str(o.get("tone") or "") in TONES:
            b.tone = str(o["tone"])
        tone = TONES[b.tone]
        told = believe(found, reels, b)
        x: Battle | None = choose(found, b)
        m = self._watch.gather(reels, x, b, not tone.serious and not b.best, self._judged, step)
        if len(m.takes) < 3:
            raise SphuraError("There are too few usable moments in this footage for a video")
        m = film.keep_best(m) if b.best else m
        m = film.keep_count_out(m, b.prompt)
        t, by_ai = self._treat(m, b, seed, step)
        if b.best and not m.best:
            t.why.insert(0, "Too few good moments without the deaths, so they are in it")
        if told and x is not None and x.win is not None:
            t.why.append(
                "The game shows no win screen here, so your word counts: the first fight "
                "that ends without a death is the win"
            )
        if x is not None and x.win is None and WINS.search(b.prompt.lower()):
            t.why.insert(0, "SPHURA found no win in these streams, so the video has none")
        idle = [r.name for r in reels if all(q.src != r.project_id for q in m.takes)]
        if idle and len(reels) > 1 and not m.best:
            t.why.insert(0, f"Nothing usable for this story was found in {', '.join(idle)}")
        beat = 60.0 / cinescore.tempo(tone.palette, seed)
        pieces = film.cut(t, m, b, beat)
        if len(pieces) < 3:
            raise SphuraError("This footage doesn't hold together as that video. Try other words")
        used = {p.take.src for p in pieces if p.take}
        return Plan(b, [r for r in reels if r.project_id in used], m, t, pieces, seed, by_ai)

    def _treat(self, m: Material, b: Brief, seed: int, step: Step) -> tuple[Treatment, bool]:
        rng = random.Random(f"{b.prompt}:{b.change}:{seed}")
        b.take = seed
        if self._llm is not None:
            for _ in range(2):
                try:
                    t = film.write(self._llm, m, b, rng, step)
                except Exception as e:
                    log.warning("the AI couldn't write the edit: %s", e)
                    t = None
                if t is not None:
                    return t, True
        if b.before and b.change:
            t = film.alter(Treatment.from_dict(b.before), m, b)
        else:
            t = film.draft(m, b, rng)
        if t is None:
            raise SphuraError("This footage doesn't have the moments for that video")
        return t, False

    def _before(self, clip_id: Any) -> dict[str, Any] | None:
        clip = self._repo.get(str(clip_id)) if clip_id else None
        got = clip.publish.get("film") if clip else None
        return got if isinstance(got, dict) else None

    # ------------------------------------------------------------ making it

    def make(self, project_id: str, o: dict[str, Any], seed: int, step: Step) -> Clip:
        b = film.read_brief(str(o.get("prompt") or ""), o, str(o.get("change") or ""))
        if b.narrator:
            return self._narrated(project_id, b, seed, step)
        p = self.plan(project_id, o, seed, step)
        old = self._before(o.get("from_clip")) or {}
        fid = new_id()
        step("cutting it together")
        main = max(
            p.reels,
            key=lambda r: sum(q.dur for q in p.pieces if q.take and q.take.src == r.project_id),
        )
        parts, overlays, effects = self._assemble(p)
        pid, aid = main.project_id, main.asset.id
        if len(p.reels) > 1:
            step("bringing the recordings together")
            pid, aid = self._join(p, parts, main, fid, old.get("project"))
        for q in parts:
            q.pop("src", None)
        info = {
            "id": fid,
            "prompt": p.brief.prompt,
            "brief": p.brief.to_dict(),
            "treatment": p.t.to_dict(),
            "why": p.t.why,
            "logline": p.t.logline,
            "streams": [r.project_id for r in p.reels],
            "home": project_id,
            "seed": seed,
            "palette": TONES[p.brief.tone].palette,
            "by_ai": p.by_ai,
            "project": pid if len(p.reels) > 1 else old.get("project"),
        }
        game = self._queries.game_profile(main.project_id).name
        clip: Clip = self._clips.film(
            pid, aid, p.t.title, game, parts, overlays, effects, None, info
        )
        if p.brief.music:
            step("writing its score")
            clip = self.score(clip)
        if not p.by_ai:
            clip.publish["film"]["note"] = (
                "The AI's edit didn't match the footage, so SPHURA wrote this one itself"
                if p.brief.dropped
                else "Written without the AI. Start Ollama for an edit written from your words"
            )
            clip.publish["film"]["dropped"] = p.brief.dropped
        clip.publish["level"] = LEVEL_DB
        clip.publish["description"] = p.t.logline
        self._repo.save(clip)
        return clip

    def _narrated(self, project_id: str, b: Brief, seed: int, step: Step) -> Clip:
        """A video told by the narrator: the script writer already does that well."""
        idea = {
            "name": "The creator's own idea",
            "mechanic": f"{b.prompt} {b.change}".strip(),
            "why": "",
            "id": "prompt",
        }
        key = "film:" + hashlib.sha1(idea["mechanic"].encode()).hexdigest()[:10]
        clip: Clip = self._queries.clip(self._studio.make_script(project_id, key, idea, seed, step))
        clip.publish["film"] = {
            "id": new_id(),
            "prompt": b.prompt,
            "brief": b.to_dict(),
            "narrated": True,
            "streams": [project_id],
            "seed": seed,
        }
        self._repo.save(clip)
        return clip

    def _assemble(
        self, p: Plan
    ) -> tuple[list[dict[str, Any]], list[TextOverlay], list[dict[str, Any]]]:
        """Shots, words and effects on the timeline of the finished video."""
        reel = {r.project_id: r for r in p.reels}
        tone = TONES[p.brief.tone]
        parts: list[dict[str, Any]] = []
        overlays: list[TextOverlay] = []
        fx: list[dict[str, Any]] = []
        count = p.m.falls >= 3 and not p.m.many
        t = pre = 0.0  # on the finished video; before slow motion
        shown = ""
        for n, q in enumerate(p.pieces):
            assert q.take is not None
            r = reel[q.take.src]
            k: StageLayout = r.layout
            held = reel[q.held[0]].layout if q.held and q.held[0] in reel else None
            scene: dict[str, Any] = {
                "role": q.role,
                "layers": filmlook.layers(q, k, held, p.brief.cam),
            }
            if q.held and held is not None:
                scene["held_from"] = q.held[0]
            if q.hit is not None:
                scene["hit"] = q.hit
            if q.take.up:
                scene["up"] = True
            y, px = filmlook.spot(q, k)
            if q.text:
                scene["line"] = q.a + q.text_from
                on = 0.45 if q.role == "release" and not shown else q.text_from
                calm = q.text == shown or (n == 0) or q.scene == "black"
                overlays.append(filmlook.words(q.text, q.by, t + on, t + q.dur, y, px, calm))
            shown = q.text
            if p.brief.count:
                overlays += filmlook.counters(q, k, t, t + q.dur, count)
            kind = "face" if q.scene == "face" else q.scene
            loud = self._watch.loudness(r, q.a, q.b)
            gain = 0.0 if loud is None else min(max(LOUD[kind] - loud, -20.0), 11.0)
            parts.append(
                {
                    "a": q.a,
                    "b": q.b,
                    "src": r.project_id,
                    "gain_db": gain,
                    "mute": q.scene == "black",
                    "scene": scene,
                }
            )
            slow = p.brief.slow is True and q.role in ("climax", "almost") and q.hit is not None
            if slow and q.hit is not None:
                at = pre + q.hit - q.a
                fx.append(
                    {
                        "type": "speed",
                        "start_s": round(max(pre, at - 0.35), 3),
                        "end_s": round(min(at + 0.25, pre + q.b - q.a), 3),
                        "factor": 0.5,
                    }
                )
                t += min(at + 0.25, pre + q.b - q.a) - max(pre, at - 0.35)
            t += q.dur
            pre += q.b - q.a
        if tone.serious and p.pieces[-1].role != "climax":
            parts[-1]["tout"] = {"type": "fade_out", "dur": 0.35}
        return parts, overlays, fx

    def _join(
        self, p: Plan, parts: list[dict[str, Any]], main: Reel, fid: str, project: str | None
    ) -> tuple[str, str]:
        """One recording made of every stretch that is used, with room to trim, so the edit opens
        in the timeline like any other. Parts are moved onto it."""
        reel = {r.project_id: r for r in p.reels}
        spans: dict[str, list[list[float]]] = {}
        for q in parts:
            r, end = reel[q["src"]], reel[q["src"]].asset.media_info.duration_s
            spans.setdefault(r.project_id, []).append(
                [max(0.0, q["a"] - HANDLE_S), min(end, q["b"] + HANDLE_S)]
            )
        rows: list[tuple[str, float, float]] = []
        for r in p.reels:
            merged: list[list[float]] = []
            for a, b in sorted(spans.get(r.project_id, [])):
                if merged and a <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            rows += [(r.project_id, a, b) for a, b in merged]
        v = main.asset.media_info.primary_video
        fps = min(max(r.asset.media_info.primary_video.fps or 30.0 for r in p.reels), 60.0)
        cut = []
        for pid, a, b in rows:
            info = reel[pid].asset.media_info
            mix = choose_mix_track(info.audio)
            cut.append((reel[pid].asset.source_uri, a, b, mix.index if mix else None))
        out = self._root / "footage" / f"{fid}.mp4"
        self._stitch(cut, out, v.display_width, v.display_height, fps)
        name = f"Film \u00b7 {p.t.title}"
        try:
            got = self._ingest.ingest_local_file(out, project_id=project, project_name=name)
        except NotFoundError:
            got = self._ingest.ingest_local_file(out, project_name=name)
        starts, t = [], 0.0
        for pid, a, b in rows:
            starts.append((pid, a, b, t))
            t += b - a

        def moved(pid: str, at: float) -> float:
            for s, a, b, t0 in starts:
                if s == pid and a - 0.01 <= at <= b + 0.01:
                    return round(t0 + at - a, 3)
            raise SphuraError("a shot fell outside the gathered footage")

        for q in parts:
            pid, sc = q["src"], q["scene"]
            shape = reel[pid].asset.media_info.primary_video
            for ly in sc["layers"]:
                if "hold_s" in ly:
                    src = sc.get("held_from", pid)
                    ly["hold_s"] = moved(src, ly["hold_s"])
                    was = reel[src].asset.media_info.primary_video
                    ly["src"] = _padded(ly["src"], was, v)
                else:
                    ly["src"] = _padded(ly["src"], shape, v)
            for key in ("hit", "line"):
                if key in sc:
                    sc[key] = moved(pid, sc[key])
            d = q["b"] - q["a"]
            q["a"] = moved(pid, q["a"])
            q["b"] = q["a"] + d
        return got.project.id, got.asset.id

    # ------------------------------------------------------------ its music

    def score(self, clip: Clip) -> Clip:
        """Writes the music to the cut as it is now, also after you changed it by hand."""
        info = clip.publish.get("film")
        if not isinstance(info, dict) or info.get("narrated"):
            raise SphuraError("Only a Short made from a prompt has its own score")
        cues, t = [], 0.0
        rs = clip.segments
        for i, s in enumerate(rs):
            sc = (clip.segment_audio[i].get("scene") if i < len(clip.segment_audio) else None) or {}
            t0 = clip.to_output_time(t)
            t += s.duration_s
            t1 = clip.to_output_time(t) if i < len(rs) - 1 else clip.output_duration_s

            def at(
                key: str, s: Any = s, sc: Any = sc, t0: float = t0, t1: float = t1
            ) -> float | None:
                v = sc.get(key)
                if v is None or not s.start_s - 0.05 <= v <= s.end_s + 0.05:
                    return None
                return float(t0 + (v - s.start_s) / max(s.duration_s, 0.01) * (t1 - t0))

            cues.append(
                cinescore.Cue(
                    sc.get("role") or "other", t0, t1, at("hit"), at("line"), bool(sc.get("up"))
                )
            )
        total = clip.output_duration_s
        x = cinescore.compose(
            cues, total, info.get("palette") or "cinematic", int(info.get("seed") or 0)
        )
        path = self._root / "scores" / f"{info['id']}_{new_id()[:6]}.wav"
        cinescore.write_wav(path, x)
        done: Clip = self._clips.rescore(
            clip,
            {
                "path": str(path),
                "name": SCORE,
                "start_s": 0.0,
                "src_in_s": 0.0,
                "src_out_s": total,
                "duration_s": total,
                "gain_db": SCORE_DB,
                "duck": False,
            },
        )
        return done

    def describe(self, p: Plan) -> list[str]:
        """What each beat does, for the preview."""
        out = []
        for q in p.pieces:
            what = {
                "game": "",
                "face": "your reaction",
                "release": "your reaction",
                "black": "black screen",
            }[q.scene]
            seen = q.take.text.split(";")[0] if q.take and q.scene == "game" else what
            out.append(f"\u201c{q.text}\u201d" if q.text else seen.capitalize())
        return out


def _padded(src: list[float], was: Any, now: Any) -> list[float]:
    """An area of a frame after that frame was fitted into another size."""
    k = min(now.display_width / was.display_width, now.display_height / was.display_height)
    w = was.display_width * k / now.display_width
    h = was.display_height * k / now.display_height
    x, y = (1 - w) / 2, (1 - h) / 2
    return [
        round(x + src[0] * w, 4),
        round(y + src[1] * h, 4),
        round(src[2] * w, 4),
        round(src[3] * h, 4),
    ]
