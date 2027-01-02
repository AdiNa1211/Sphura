from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import logging
import math
import re
import shutil
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sphura.application.events import Found
from sphura.application.queries import QueryService
from sphura.application.superres import clean as clean_super_res
from sphura.config import selection_v2
from sphura.domain.clip_codec import clip_to_dict
from sphura.domain.errors import (
    ConflictError,
    InvalidMediaError,
    NotFoundError,
    SphuraError,
    ToolchainError,
)
from sphura.domain.models import (
    AspectRatio,
    Clip,
    CropKeyframe,
    EditingMode,
    HighlightTier,
    Job,
    JobType,
    MediaAsset,
    TextOverlay,
    TimeRange,
    new_id,
)
from sphura.pipeline import (
    enhance,
    fxspec,
    keyframes,
    looks,
    reframe,
    scenes,
    sfx,
    textlook,
    transitions,
)
from sphura.pipeline.candidates import FINALE
from sphura.pipeline.captions import CAPTION_PRESETS, apply_known, caption_preset
from sphura.pipeline.clips import build_clip, cut_dead_time, dead_air_ok, snap_to_sentences
from sphura.pipeline.copywriter import COPY_VERSION, on_screen_text, render_txt, write_copy
from sphura.pipeline.direction import view as direction_view
from sphura.pipeline.effects import (
    STYLE_VERSION,
    MusicTrack,
    align_to_beats,
    beat_sync_cuts,
    dialogue_ranges,
    key_moment,
    plan_effects,
    plan_music,
)
from sphura.pipeline.effects import _anchor as effects_anchor
from sphura.pipeline.effects import _to_clip as effects_to_clip
from sphura.pipeline.events import GAME_ROWS_VERTICAL
from sphura.pipeline.fx_context import (
    LABELS,
    TOGGLES,
    classify,
    filter_off,
    fx_off_of,
    teaser_safe,
)
from sphura.pipeline.music_brief import build as build_brief
from sphura.pipeline.music_picker import library_key, pick_music
from sphura.pipeline.music_prompt import write_music_prompt
from sphura.pipeline.planner import FORMATS as PLAN_FORMATS
from sphura.pipeline.planner import (
    PLAN_VERSION,
    VARIANTS,
    Cut,
    Plan,
    beat_plans,
    budget,
    moment_beat,
    subtitle_lines,
    tune_music,
)
from sphura.pipeline.planner import cut as cut_plan
from sphura.pipeline.playbooks import TITLE_STYLE, overlap, playbook_plans
from sphura.pipeline.preferences import TasteModel
from sphura.pipeline.ranking import RankedHighlight, shortlist, shortlist_explained, tier_reason
from sphura.pipeline.reframe import plan_reframe
from sphura.pipeline.score import MOODS, ScorePlan, base_bpm, compose, fit_bpm, mood_for
from sphura.pipeline.score import write_wav as write_score
from sphura.pipeline.screenplay import Screenplay
from sphura.pipeline.screenplay import compile_into as compile_screenplay
from sphura.pipeline.song_match import match as match_songs
from sphura.pipeline.song_match import rank_library
from sphura.pipeline.song_match import to_dict as song_dict
from sphura.pipeline.sounds import from_events as sounds_from_events
from sphura.pipeline.sounds import sanitize as sanitize_sounds
from sphura.pipeline.styles import (
    CUT_VERSION,
    ensure_span,
    fit_length,
    geometry,
    style_aspect,
    tighten,
    trim_for_style,
    window_after,
)
from sphura.pipeline.tracks import choose_mix_track
from sphura.pipeline.viral import ViralTargets, plan_factor, tail_after_key
from sphura.pipeline.wav import WavFile
from sphura.ports.ai import ImageInput, LLMProvider
from sphura.ports.media import MediaDecoder, PeopleDetector, VideoRenderer
from sphura.ports.queue import JobContext, JobQueue
from sphura.ports.repositories import ClipRepository, MediaAssetRepository
from sphura.ports.storage import StorageProvider


def shorts_folder(project_name: str) -> Path:
    """Where a stream's Shorts are exported: Videos/SPHURA/<date> <stream name>."""
    return (
        Path.home() / "Videos" / "SPHURA" / f"{datetime.now():%Y-%m-%d} {slugify(project_name, 60)}"
    )


def slugify(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:limit].rstrip("-") or "clip"


AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}


def _worthy(
    r: RankedHighlight,
    taste: TasteModel | None,
    reviewed: bool,
    include_maybe: bool,
) -> bool:
    """A moment worth posting: TOP/STRONG (or any tier with include_maybe) and not
    rejected by the taste model. `select` and `generate` share this so a workflow run
    and the manual Make Shorts button pick the same moments."""
    if taste is not None and taste.rejected(r.candidate):
        return False
    return include_maybe or not reviewed or r.tier in (HighlightTier.TOP, HighlightTier.STRONG)


def why_not_worthy(
    r: RankedHighlight,
    taste: TasteModel | None,
    reviewed: bool,
    include_maybe: bool,
) -> str:
    """The other half of `_worthy` (plan 5.9): why a moment never reached the run."""
    if taste is not None and taste.rejected(r.candidate):
        return "you rejected this moment in the Review Queue"
    if not include_maybe and reviewed and r.tier not in (HighlightTier.TOP, HighlightTier.STRONG):
        j = r.candidate.judgement
        return tier_reason(j, r.score, r.tier)
    return "not selected"


OVERLAY_STYLES = ("hook", "caps", "plain", "bar")

if TYPE_CHECKING:
    from sphura.infrastructure.ai.acestep import AceStep

log = logging.getLogger(__name__)


class ClipService:
    def __init__(
        self,
        queries: QueryService,
        clips: ClipRepository,
        queue: JobQueue,
        assets: MediaAssetRepository,
        storage: StorageProvider,
        music: Callable[[], list[MusicTrack]] = list,
        llm: LLMProvider | None = None,
        sample: Callable[[str, list[float]], list[bytes]] | None = None,
        ai_music: AceStep | None = None,
        analyze: Callable[..., MusicTrack] | None = None,
        envelope: Callable[[Path, float, float, float], list[float]] | None = None,
        caption_y: Callable[[Clip], float] | None = None,
        events: Callable[[str], Found] | None = None,
        events_cached: Callable[[str], Found | None] | None = None,
    ) -> None:
        self._events_cached = events_cached
        self._caption_y = caption_y
        self._events = events
        self._envelope = envelope
        self._queries = queries
        self._clips = clips
        self._queue = queue
        self._assets = assets
        self._storage = storage
        self._music = music
        self._llm = llm
        self._sample = sample
        self._ai = ai_music
        self._analyze = analyze
        self._recent_moods: dict[str, list[str]] = {}  # per project: vary music between clips
        self._ctx: tuple[Any, Any] = (None, None)  # (judgement, transcript) of the clip in hand
        self.on_replan: Callable[[Clip], Any] | None = None  # set by the container (voice-over)
        self.viral: Callable[[str], ViralTargets | None] | None = None  # set by the container
        self.stage: Callable[[str], dict[str, Any] | None] | None = None  # set by the container
        self._pace: ViralTargets | None = None  # reference-Short targets while one Short is planned

    def select(
        self, project_id: str, top: int = 4, include_maybe: bool = False
    ) -> list[RankedHighlight]:
        """The moments one run should cut (plan 5.7): `generate`'s pick returned without
        building clips, so the caller can give each moment a single best-fit style.
        `top` is the maximum number of unique moments, not a per-style count."""
        return self.select_explained(project_id, top, include_maybe)[0]

    def select_explained(
        self, project_id: str, top: int = 4, include_maybe: bool = False
    ) -> tuple[list[RankedHighlight], dict[str, str]]:
        """`select` plus a why-line per moment of the video (plan 5.9): why the chosen
        ones were cut, and why every other one was not (tier gate, your reject vote,
        duplicate arc, category/format cap, floor, run already full)."""
        everything = self._queries.highlights(project_id)
        reviewed = any(r.tier is not None for r in everything)
        taste = self._queries.taste()
        worthy: list[RankedHighlight] = []
        reasons: dict[str, str] = {}
        for r in everything:
            if _worthy(r, taste, reviewed, include_maybe):
                worthy.append(r)
            else:
                reasons[r.candidate.id] = why_not_worthy(r, taste, reviewed, include_maybe)
        # One moment per arc, at most two per category/format, nothing below the floor
        chosen, picked = shortlist_explained(worthy, top)
        reasons.update(picked)
        return chosen, reasons

    def generate(
        self,
        project_id: str,
        top: int,
        mode: EditingMode | None = None,
        include_maybe: bool = False,
        aspect: AspectRatio = AspectRatio.VERTICAL,
        layout: str | None = None,
        effects: bool = True,
        style: str = "hype",
        game: str | None = None,
        length_s: float | None = None,
        caption_bar: bool | None = None,
        only: list[str] | None = None,
        hints: dict[str, dict[str, Any]] | None = None,
    ) -> list[Clip]:
        """Edit lists for up to `top` moments worth posting (TOP/STRONG tiers; or any, with
        include_maybe). Existing clips for the same moment are kept, so edits survive.
        `only`: exactly these moments, in this order. `hints`: per moment copy guidance."""
        everything = self._queries.highlights(project_id, mode)
        self._clips.delete_except(project_id, {r.candidate.id for r in everything})
        hints = hints or {}
        reviewed = any(r.tier is not None for r in everything)
        taste = self._queries.taste()
        worthy = [r for r in everything if _worthy(r, taste, reviewed, include_maybe)]
        # One moment per arc, at most two per category/format, nothing below the floor
        ranked = shortlist(worthy, top)
        if only is not None:
            by_id = {r.candidate.id: r for r in everything}
            ranked = [by_id[c] for c in only if c in by_id]
        tl = self._optional(self._queries.signals, project_id)
        transcript = self._optional(self._queries.transcript, project_id)
        tracks = self._music() if effects else []
        out: list[Clip] = []
        aspect = style_aspect(style, aspect)
        for r in ranked:
            # One clip per (moment, style): switching styles never overwrites another's edit
            fmt = ((hints.get(r.candidate.id) or {}).get("trend") or {}).get("format")
            clip = self._clips.find_by_candidate(r.candidate.id, style, fmt) or build_clip(
                r, tl, transcript
            )
            clip.rank = r.rank
            wav = self._wav(clip)
            new_style = clip.style != style
            # A different length re-cuts the moment, unless it was cut by hand in the editor
            relength = (
                clip.publish.get("length_s") != length_s
                or clip.publish.get("cut_version") != CUT_VERSION  # cut by older rules
            ) and not clip.publish.get("cuts_edited")
            if new_style or relength:
                # Each style/length cuts the moment differently: start from the full moment
                base = build_clip(r, tl, transcript)
                clip.style = style
                j = r.candidate.judgement
                payoff = j.payoff_s if (j and j.payoff_seen and j.payoff_s is not None) else None
                key = key_moment(base, r.candidate.peak_s, tl, wav)
                # The judged payoff is the moment: meme/cinematic cut around it; hype
                # keeps its cold-open impact key but still has to show the outcome.
                centred = payoff is not None and style in ("meme", "cinematic")
                if centred and payoff is not None:
                    key = payoff
                finale = FINALE in r.candidate.drivers and bool(base.segments)
                media = None
                if length_s or payoff is not None:
                    asset = self._assets.get(clip.asset_id)
                    media = asset.media_info if asset else None
                if length_s:
                    if payoff is None and finale:  # finales pay off at the end
                        key = max(s.end_s for s in base.segments) - length_s * 0.3
                    src = media.duration_s if media else 1e9
                    clip.segments = fit_length(base.segments, key, style, length_s, src)
                else:
                    if payoff is None and finale:
                        key = max(key, max(s.end_s for s in base.segments) - window_after(style))
                    clip.segments = trim_for_style(base.segments, key, style)
                    if selection_v2() and (beat := moment_beat(r.candidate, transcript)):
                        # One continuous beat for a story/lore moment (plan phase 5):
                        # only the exchange's pieces stay. ensure_span below widens the
                        # judged payoff back in if the beat somehow misses it.
                        inside = [
                            TimeRange(max(s.start_s, beat.start_s), min(s.end_s, beat.end_s))
                            for s in clip.segments
                            if s.end_s > beat.start_s and s.start_s < beat.end_s
                        ]
                        if inside:
                            clip.segments = inside
                if dead_air_ok(j, style):  # story, cutscene and dialogue beats keep context
                    hook_s = j.hook_s if j is not None else None
                    clip.segments = tighten(
                        clip.segments, style, key, hook_s, payoff, _speech(transcript),
                        min_s=min(12.0, 0.75 * sum(s.duration_s for s in clip.segments)),
                    )  # fmt: skip
                max_s = media.duration_s if media else None
                clip.segments = snap_to_sentences(clip.segments, transcript, max_s=max_s)
                clip.segments = ensure_span(clip.segments, payoff, max_s=max_s)
                clip.overlays, clip.effects, clip.crop_path = base.overlays, [], []
                if new_style:
                    clip.publish = {}
            hint = hints.get(r.candidate.id) or {}
            trend = hint.get("trend")
            if trend and not clip.publish.get("trend"):
                clip.publish = {}  # new format Short: its own copy, not the plain one's
            stale = (
                clip.publish.get("version") != COPY_VERSION
                or (clip.publish.get("game") or None) != game
                or (trend or {}).get("format") != (clip.publish.get("trend") or {}).get("format")
            )
            if not clip.publish.get("edited") and (stale or not clip.publish):
                clip.publish = write_copy(
                    self._llm,
                    r.candidate.judgement,
                    game,
                    self._frames(clip, r.candidate.peak_s),
                    _dialogue(transcript, clip),
                    hint.get("copy"),
                )
                if trend:
                    clip.publish["trend"] = trend
                    extra = [
                        h for h in hint.get("hashtags", []) if h not in clip.publish["hashtags"]
                    ]
                    clip.publish["hashtags"] = " ".join(
                        clip.publish["hashtags"].split()[:5] + extra[:3]
                    )
                self._caption(clip)
            clip.publish = {**clip.publish, "length_s": length_s, "cut_version": CUT_VERSION}
            if clip.aspect != aspect:
                clip.aspect = aspect
                clip.crop_path = []  # a different window shape needs a new camera path
            if layout is not None and layout != clip.layout:
                clip.layout = layout
                clip.crop_path = []
            if caption_bar is not None and style != "meme":
                self._set_bar(clip, caption_bar)
            if effects:
                self._ctx = (r.candidate.judgement, transcript)
                self._style(clip, r.candidate.peak_s, tl, tracks, wav)
                self._caption(clip)  # timings follow the planned key hit
            elif clip.effects:
                clip.effects = []
                clip.crop_path = []
            self._clips.save(clip)
            out.append(clip)
        return out

    def plans(self, project_id: str, game: str, scan: bool = True) -> list[Plan]:
        """Proposed Shorts: the best stories and standout moments, each with a format.
        scan=False only uses deaths, wins and parries that were found before."""
        moments = [r.candidate for r in self._queries.highlights(project_id)]
        tl = self._optional(self._queries.signals, project_id)
        transcript = self._optional(self._queries.transcript, project_id)
        # A game with its own entry keeps it; any other game gets its genre's defaults
        bias = game or self._queries.game_profile(project_id).key
        found = beat_plans(moments, transcript, tl, bias)
        # A playbook is the more specific idea: it replaces a generic plan on the same beat
        events = self._events if scan else self._events_cached
        deaths, kills, parries = (events(project_id) if events else None) or ({}, {}, {})
        others = [
            (p.id, f[2])
            for p in self._queries.list_projects()
            if p.id != project_id and self._events_cached and (f := self._events_cached(p.id))
        ]  # only scans already done: other games' parries for the split-screen Short
        special = playbook_plans(moments, transcript, tl, bias, deaths, kills, parries,
                                 others=[(i, d) for i, d in others])  # fmt: skip
        found = [p for p in found if not any(
            p.beat and q.beat and overlap(p.beat, q.beat) > 0.3 for q in special)]  # fmt: skip
        return self._viral_rank(found + special, moments, tl, game)

    def _viral_rank(self, plans: list[Plan], moments: list[Any], tl: Any, game: str) -> list[Plan]:
        """Nudge each idea by how much it looks like the best Shorts of the game (at most
        15 %, scaled by how many references there are). Nothing is dropped."""
        t = self.viral(game) if self.viral else None
        if t is None:
            return plans
        by_id = {m.id: m.range for m in moments}
        for p in plans:
            spans = p.segments or (
                [p.beat] if p.beat else [by_id[i] for i in p.moments if i in by_id]
            )
            if not spans:
                continue
            dur = sum(r.end_s - r.start_s for r in spans)
            factor, fit = plan_factor(
                t, dur, tl, min(r.start_s for r in spans), max(r.end_s for r in spans)
            )
            p.score *= factor
            if fit >= 0.65:
                p.reason = (
                    f"{p.reason}; matches top {game} Shorts"
                    if p.reason
                    else f"Matches top {game} Shorts"
                )
        return plans

    def plan_ranges(
        self, project_id: str, plan: Plan, variant: str, game: str | None
    ) -> list[TimeRange]:
        """The exact cuts `make_plan` would use, without making anything."""
        moments = {r.candidate.id: r.candidate for r in self._queries.highlights(project_id)}
        tl = self._optional(self._queries.signals, project_id)
        c = cut_plan(plan, variant, {m: moments[m] for m in plan.moments if m in moments},
                     tl, self._optional(self._queries.transcript, project_id))  # fmt: skip
        return self._shape_tail(c, self.viral(game) if self.viral and game else None).segments

    def make_plan(
        self, project_id: str, plan: Plan, variant: str, game: str | None, titles: str = ""
    ) -> Clip:
        """One variant of a planned Short: cut from the plan's moments, then effects,
        music and captions decided by the variant (see pipeline.planner)."""
        v = VARIANTS[variant]
        ranked = {r.candidate.id: r for r in self._queries.highlights(project_id)}
        moments = {m: ranked[m].candidate for m in plan.moments if m in ranked}
        if not moments:
            raise NotFoundError("the moments of this Short are gone; re-run the analysis")
        first = ranked[next(m for m in plan.moments if m in moments)]
        tl = self._optional(self._queries.signals, project_id)
        transcript = self._optional(self._queries.transcript, project_id)
        self._pace = self.viral(game) if self.viral and game else None
        c = self._shape_tail(cut_plan(plan, variant, moments, tl, transcript), self._pace)
        key = f"{plan.key}:{variant}"
        src = self._assets.get(first.candidate.asset_id)
        v0 = src.media_info.primary_video if src and src.media_info else None
        long_form = (
            plan.format == "fullfight" and v0 is not None and (v0.display_width > v0.display_height)
        )  # a landscape recording stays landscape
        old = self._clips.find_by_candidate(first.candidate.id, None, None, key)
        clip = Clip(
            project_id=project_id,
            asset_id=first.candidate.asset_id,
            title=plan.title,
            segments=c.segments,
            aspect=AspectRatio.LANDSCAPE if long_form else AspectRatio.VERTICAL,
            layout="crop",
            style=v.style,
            candidate_id=first.candidate.id,
            rank=first.rank,
        )
        if old is not None:
            clip.id = old.id
        # Copy follows the payoff moment: it's what the Short builds to
        inside = [m for m in moments.values() if m.range.start_s <= c.key_s <= m.range.end_s]
        judgement = (inside or list(moments.values()))[-1].judgement
        fmt = PLAN_FORMATS[plan.format]
        hint = (
            f"This Short is one {plan.kind or fmt.label} beat. The title is a take on the "
            "moment, the way the most-viewed Shorts of this game title theirs, not a "
            "description of it. Name who is on screen when known. Never say 'the player'. "
            "Don't give away the payoff in the hook."
            + (
                f"\nTitle style for this idea: {TITLE_STYLE[plan.format]}"
                if plan.format in TITLE_STYLE
                else ""
            )
            + (f"\n{titles}" if titles else "")
        )
        keep_sounds = old is not None and old.publish.get("sounds_edited")
        if old is not None and old.publish.get("edited"):
            clip.publish = dict(old.publish)
        else:
            clip.publish = write_copy(self._llm, judgement, game, self._frames(clip, c.key_s),
                                      _dialogue(transcript, clip), hint)  # fmt: skip
        if plan.link and not (old is not None and old.publish.get("edited")):
            desc = str(clip.publish.get("description") or "").strip()
            clip.publish = {
                **clip.publish,
                "description": f"{desc}\n\nFull fight: {plan.link}".strip(),
            }
        read = [x for m in moments.values() if m.judgement for x in m.judgement.dialogue]
        if plan.events and old is not None and keep_sounds:
            clip.publish = {**clip.publish, "sounds": old.publish.get("sounds") or [],
                            "sounds_edited": True}  # fmt: skip
        elif plan.events:
            clip.publish = {**clip.publish, "sounds": sounds_from_events(plan.events)}
        clip.publish = {
            **clip.publish,
            "plan": {"key": key, "story": plan.key, "variant": variant, "label": v.label,
                     "format": plan.format, "format_label": fmt.label, "reason": plan.reason,
                     "about": v.about, "structure": c.structure, "version": PLAN_VERSION},
            "music": {"choice": "none"} if v.music == "none" else
            (old.publish.get("music") if old else None) or {"choice": "none"},
        }  # fmt: skip
        if plan.split:
            clip.publish = {**clip.publish, "split": self._split({**plan.split, "on": True,
                                                                  "ratio": 0.5})}  # fmt: skip
        self._ctx = (judgement, transcript)
        wav = self._wav(clip)
        if variant == "C":
            clip.effects = [{"type": "style", "version": STYLE_VERSION}]
        else:
            self._plan(clip, c.key_s, tl, wav)
        self._pace = None
        clip.effects = budget(clip.effects, variant, judgement)
        if old is not None:  # an approved narration survives a re-cut
            clip.effects += [e for e in old.effects if e["type"] == "voiceover"]
        tracks = self._music() if v.music != "none" else []
        self._apply_music(clip, tracks)
        clip.audio.game_gain = 1.0  # the game (and its dialogue) always comes through
        # After music: syncing cuts to the beat can move them
        subs = subtitle_lines(clip.render_segments(), transcript, read)
        for i, e in enumerate(clip.effects):
            if e["type"] == "music":
                clip.effects[i] = tune_music(e, variant, bool(subs))
        clip.effects.append({"type": "subs", "lines": _out_lines(clip, subs), **self._subs_y(clip)})
        clip.overlays = self._plan_text(clip, variant)
        if (old is None or not old.publish.get("canvas")) and _tall(src):
            clip.publish = {**clip.publish, "canvas": self._canvas(clip.asset_id)}
        self._clips.save(clip)
        return clip

    def boss_short(
        self,
        project_id: str,
        asset_id: str,
        title: str,
        game: str,
        spans: list[TimeRange],
        kill_s: float | None,
        fast: int = 0,
    ) -> Clip:
        """A boss montage as an ordinary Short, so every part opens in the timeline editor.
        The first `fast` spans (the deaths) play whole and sped up into a few seconds."""
        tl = self._optional(self._queries.signals, project_id)
        transcript = self._optional(self._queries.transcript, project_id)
        segs = list(spans[:fast]) + [
            s for span in spans[fast:] for s in cut_dead_time(span, tl, transcript, None)
        ]
        clip = Clip(
            project_id=project_id,
            asset_id=asset_id,
            title=title,
            segments=segs,
            aspect=AspectRatio.VERTICAL,
            layout="crop",
            style="hype",
        )
        if fast:
            total = sum(s.duration_s for s in spans[:fast])
            k = round(min(max(total / DEATHS_OUT_S, 2.0), 10.0), 2)
            t = 0.0
            for s in spans[:fast]:
                clip.effects.append({"type": "speed", "start_s": round(t, 3),
                                     "end_s": round(t + s.duration_s, 3), "factor": k})  # fmt: skip
                t += s.duration_s
        copy = write_copy(None, None, game or None)
        clip.publish = {**copy, "title": title, "boss": True}
        if _tall(self._assets.get(asset_id)):
            clip.publish["canvas"] = self._canvas(asset_id)
        if kill_s is not None:
            clip.publish["sounds"] = sounds_from_events([{"role": "kill", "src_s": kill_s}])
        subs = subtitle_lines(clip.render_segments(), transcript, [])
        clip.effects.append({"type": "subs", "lines": _out_lines(clip, subs), **self._subs_y(clip)})
        self._clips.save(clip)
        return clip

    def studio_short(
        self,
        project_id: str,
        asset_id: str,
        sp: Screenplay,
        game: str,
        direction: dict[str, Any] | None = None,
        script: dict[str, Any] | None = None,
    ) -> Clip:
        """A creative edit (see pipeline.concepts) as an ordinary Clip: parts, effects and text
        all editable in the timeline."""
        asset = self._assets.get(asset_id)
        tall = _tall(asset)
        wide = bool(asset and asset.media_info and not tall)
        clip = Clip(
            project_id=project_id,
            asset_id=asset_id,
            title=sp.title or sp.name,
            segments=[],
            aspect=AspectRatio.LANDSCAPE if sp.format == "video" and wide else AspectRatio.VERTICAL,
            layout="crop",
            style="hype",
        )
        compile_screenplay(clip, sp)
        transcript = self._optional(self._queries.transcript, project_id)
        copy = write_copy(None, None, game or None)
        clip.publish = {**copy, "title": sp.title or sp.name, "studio": sp.card()}
        if sp.lines:
            clip.publish["narr_bites"] = True
        if sp.sounds:
            found = [{"path": s.path, "name": s.name, "start_s": s.at, "src_out_s": s.dur_s,
                      "duration_s": s.file_s, "gain_db": s.gain_db, "duck": False, "over": True,
                      "fade_out_s": s.fade_out_s} for s in sp.sounds]  # fmt: skip
            clip.audio_tracks = self._clean_tracks(found, clip.output_duration_s)
        if sp.fx_off is not None:  # shown (and changeable) under the editor's Effects tab
            clip.publish["fx_off"] = list(sp.fx_off)
        if direction:
            clip.publish["direction"] = direction
        if script:  # kept so that later scripts tell something else
            clip.publish["script"] = script
        if tall and clip.aspect == AspectRatio.VERTICAL:
            clip.publish["canvas"] = self._canvas(asset_id)
        if not sp.lines:  # a narrated edit shows the narrator's words, not chatter under them
            subs = subtitle_lines(clip.render_segments(), transcript, [])
            clip.effects.append(
                {"type": "subs", "lines": _out_lines(clip, subs), **self._subs_y(clip)}
            )
        self._clips.save(clip)
        return clip

    def _canvas(self, asset_id: str) -> dict[str, Any]:
        """How a tall stream is laid out for Shorts: the usual way, or the way it needs."""
        try:
            return (self.stage(asset_id) if self.stage else None) or STREAM_CANVAS
        except (SphuraError, OSError):
            log.warning("the layout of %s couldn't be read", asset_id, exc_info=True)
            return STREAM_CANVAS

    def film(
        self, project_id: str, asset_id: str, title: str, game: str, parts: list[dict[str, Any]],
        overlays: list[TextOverlay], effects: list[dict[str, Any]], track: dict[str, Any] | None,
        film: dict[str, Any], old: Clip | None = None,
    ) -> Clip:  # fmt: skip
        """An edit written from a prompt (see application.filmmaker) as an ordinary Clip. parts:
        {"a", "b", "gain_db", "scene"}, each with its own framing."""
        clip = old or Clip(project_id=project_id, asset_id=asset_id, title=title, segments=[],
                           aspect=AspectRatio.VERTICAL, layout="crop", style="cinematic")  # fmt: skip  # noqa: E501
        clip.segments = [TimeRange(round(p["a"], 3), round(p["b"], 3)) for p in parts]
        clip.segment_audio = [_clean_audio(p) for p in parts]
        clip.effects = [{"type": "style", "version": STYLE_VERSION}, *effects]
        clip.overlays = overlays
        copy = write_copy(None, None, game or None)
        clip.publish = {**copy, "title": title, "film": film, "fx_off": [],
                        "sounds": [], "sounds_edited": True}  # fmt: skip
        if track:
            clip.audio_tracks = self._clean_tracks([track], clip.output_duration_s)
        self._clips.save(clip)
        return clip

    def rescore(self, clip: Clip, track: dict[str, Any]) -> Clip:
        """Swaps the score SPHURA wrote for this edit; other audio tracks stay."""
        rest = [t for t in clip.audio_tracks if t.get("name") != track["name"]]
        clip.audio_tracks = self._clean_tracks([track, *rest], clip.output_duration_s)
        self._clips.save(clip)
        return clip

    def open_video(self, asset_id: str, title: str, fresh: bool = False) -> tuple[Clip, bool]:
        """A video you opened in the editor, whole and uncut. Opening it again returns the
        same edit (unless `fresh`); the source file is never written to."""
        asset = self._assets.get(asset_id)
        info = asset.media_info if asset else None
        if asset is None or info is None or not info.video:
            raise InvalidMediaError("this file has no video to edit")
        if info.duration_s < 0.3:
            raise InvalidMediaError("this video is too short to edit")
        if not fresh:
            same = [
                c for c in self._clips.list_for_project(asset.project_id)
                if c.asset_id == asset.id and c.publish.get("opened")
            ]  # fmt: skip
            if same:
                return same[-1], True
        v = info.primary_video
        wide = v.display_width >= v.display_height
        clip = Clip(
            project_id=asset.project_id,
            asset_id=asset.id,
            title=title,
            segments=[TimeRange(0.0, info.duration_s)],
            aspect=AspectRatio.LANDSCAPE if wide else AspectRatio.VERTICAL,
            layout="fit",
            style="hype",
        )  # fmt: skip
        clip.publish = {"opened": True, "title": title, "description": "", "hashtags": []}
        self._clips.save(clip)
        return clip, False

    def choose(self, clip_id: str) -> Clip:
        """Marks this version of a planned Short as the one to post; its siblings stay."""
        clip = self._get(clip_id)
        story = (clip.publish.get("plan") or {}).get("story")
        if not story:
            raise SphuraError("only planned Shorts have versions to choose from")
        for c in self._clips.list_for_project(clip.project_id):
            if (c.publish.get("plan") or {}).get("story") == story:
                c.publish = {**c.publish, "chosen": c.id == clip_id}
                self._clips.save(c)
        return clip

    @staticmethod
    def _plan_text(clip: Clip, variant: str) -> list[TextOverlay]:
        """Only the edit (B) gets a hook line; the clean and cinematic cuts let the scene
        speak, like the top Shorts of these games. Never spoils the payoff."""
        total = clip.output_duration_s
        if variant == "B":
            text = str(clip.publish.get("reaction") or clip.publish.get("hype") or "").strip()
            return [TextOverlay(text, 0.0, min(2.5, total), "hook")] if text else []
        return []

    def render(
        self, clips: list[Clip], export_dir: Path | None = None, deliver: bool = False
    ) -> list[Job]:
        """Renders for review. The file goes to export_dir when the Short is approved, or now
        with deliver=True. A copy that is already there is replaced."""
        if export_dir is not None:
            for c in clips:  # remembered so a single re-render lands in the same folder
                c.publish = {**c.publish, "export_dir": str(export_dir)}
                self._clips.save(c)
        return [
            self._queue.enqueue(
                Job(
                    type=JobType.RENDER,
                    project_id=c.project_id,
                    payload={
                        "clip_id": c.id,
                        "export_dir": str(export_dir) if export_dir else None,
                        "deliver": deliver,
                    },
                )
            )
            for c in clips
        ]

    def _style(
        self,
        clip: Clip,
        peak_s: float,
        tl: Any,
        tracks: list[MusicTrack],
        wav: WavFile | None,
    ) -> None:
        """(Re)plan the edit when missing or made by an older style; keep music in step
        with the music folder."""
        version = next((e.get("version") for e in clip.effects if e["type"] == "style"), 0)
        if version != STYLE_VERSION:
            self._plan(clip, peak_s, tl, wav)
        self._apply_music(clip, tracks)

    def _subs_y(self, clip: Clip) -> dict[str, float]:
        """Where dialogue captions sit when the game's HUD is in the usual spot."""
        return {"y": self._caption_y(clip)} if self._caption_y else {}

    def _keep_subs_y(self, clip: Clip) -> None:
        """Captions saved by an older editor lost their height and fell onto the banner."""
        e = next((e for e in clip.effects if e["type"] == "subs"), None)
        if e is not None and e.get("edited") and "y" not in e:
            with contextlib.suppress(ToolchainError, OSError):  # unreadable now: next save
                e.update(self._subs_y(clip))

    def _resub(self, clip: Clip, old: dict[str, Any]) -> dict[str, Any]:
        who = {ln["text"]: ln.get("speaker", "") for ln in old.get("lines") or []}
        lines = subtitle_lines(clip.render_segments(), self._ctx[1], [])
        return {"type": "subs", **self._subs_y(clip), "lines": [
            {**ln, "speaker": who.get(ln["text"], ln.get("speaker", ""))}
            for ln in _out_lines(clip, lines)]}  # fmt: skip

    def _shape_tail(self, c: Cut, pace: ViralTargets | None) -> Cut:
        """End soon after the payoff when the reference Shorts do: a long tail loses viewers."""
        last = c.segments[-1] if c.segments else None
        if last is None or not last.start_s <= c.key_s <= last.end_s:
            return c
        keep = tail_after_key(pace, last.end_s - c.key_s)
        if keep is None:
            return c
        end = c.key_s + keep
        if end - last.start_s < 1.0:
            return c
        c.segments = [*c.segments[:-1], TimeRange(last.start_s, end)]
        return c

    def _plan(self, clip: Clip, peak_s: float, tl: Any, wav: WavFile | None) -> None:
        """Effects for the moment's kind, minus the ones switched off in the editor."""
        kind = classify(self._ctx[0])
        fx = plan_effects(clip, peak_s, tl, wav, kind, teaser_safe(self._ctx[0]), self._pace)
        voice = [e for e in clip.effects if e["type"] == "voiceover"]  # narration stays
        subs = next((e for e in clip.effects if e["type"] == "subs"), None)
        off = fx_off_of(clip.publish)
        lore = (
            [] if "detail" in off else _follow_cut(clip, [e for e in clip.effects if e.get("lore")])
        )
        fx = filter_off(fx, off)
        clip.effects = _keep_user_fx(clip, _keep_user_speed(clip, fx)) + lore + voice
        if subs is not None:  # captions you edited stay; planned ones follow the new cut
            clip.effects.append(subs if subs.get("edited") else self._resub(clip, subs))
        clip.crop_path = []  # the teaser adds footage the camera must cover

    def _apply_music(self, clip: Clip, tracks: list[MusicTrack], reroll: bool = False) -> None:
        """Music per the clip's choice (publish["music"]): none (the default), a track path
        the user picked, or "score" when they ask for a new SPHURA score. Nothing is applied
        or composed on its own; "auto" (older clips) keeps what is already there. Whatever
        plays, the edit is synced to it: cuts on the beat grid, the key hit on a beat."""
        pref = clip.publish.get("music") or {}
        choice = pref.get("choice", "none")
        if choice == "auto":
            return
        volume = pref.get("volume_db")
        current = next((e for e in clip.effects if e["type"] == "music"), None)
        gen = (current or {}).get("generated") or {}
        prev_mood = str(gen.get("mood") or "")
        # Recompose scores from the old 3-style composer, and synth scores once AI music is on
        old_score = bool(gen) and (
            "label" not in gen or (not gen.get("ai") and self.ai_music_ready())
        )
        if (
            current
            and not reroll
            and not old_score
            and Path(current["path"]).is_file()
            and current.get("choice", "auto") == choice
            and (volume is None or current.get("gain_db") == volume)
        ):
            # Same track: still pick up license/credit info edited since it was chosen
            same = next((t for t in tracks if t.path == current["path"]), None)
            if same is not None:
                current["credit"] = same.credit
            return
        if current:
            clip.effects.remove(current)
        clip.audio.game_gain = 1.0
        judgement, transcript = self._ctx
        if choice == "none":
            # Only a suggestion for the user to accept; nothing is applied
            ai = clip.publish.get("music_ai")
            if (
                tracks
                and clip.style != "meme"
                and (not ai or ai.get("library") != library_key(tracks))
            ):
                ai = pick_music(self._llm, judgement, clip.style, clip.output_duration_s, tracks)
                clip.publish = {**clip.publish, "music_ai": ai}
            return
        if choice == "score":
            self._score(clip, choice, judgement, transcript, prev_mood if reroll else "")
            return
        track = {t.path: t for t in tracks}.get(choice)
        if track is None:
            return
        beat_sync_cuts(clip, track.beat_s)
        m = plan_music(clip, tracks, track)
        if m is None:
            return
        self._finish_music(clip, m, track, choice, transcript)

    def _finish_music(
        self, clip: Clip, m: dict[str, Any], track: MusicTrack, choice: str, transcript: Any
    ) -> None:
        if clip.style == "cinematic":  # music-led: louder, the game sits under it
            m.update(gain_db=-7.0, duck=False, dip=None)
            # A Short from a prompt has its game sound levelled part by part already
            clip.audio.game_gain = 1.0 if clip.publish.get("film") else 0.45
        elif clip.style == "meme":
            m.update(gain_db=-16.0, dip=None)
        volume = (clip.publish.get("music") or {}).get("volume_db")
        if volume is not None:
            m["gain_db"] = float(volume)
        m["choice"] = choice
        m["credit"] = track.credit
        if transcript is not None:  # music makes room for dialogue
            spoken = [(s.start_s, s.end_s) for s in transcript.segments if s.text.strip()]
            m["dialogue"] = dialogue_ranges(clip, spoken)
        align_to_beats(clip, m, track)
        clip.effects.append(m)

    def ai_music_ready(self) -> bool:
        return self._ai is not None and self._analyze is not None and self._ai.ready()

    def _ai_track(
        self, clip: Clip, choice: str, judgement: Any, transcript: Any, mood: str, seed: int
    ) -> bool:
        """Generate music for this clip with the local AI model; False = use the synth."""
        assert self._ai is not None and self._analyze is not None
        label = MOODS[mood].label
        prompt = write_music_prompt(
            self._llm, judgement, clip.publish.get("game"), mood, label, seed
        )
        bpm = round(base_bpm(mood, seed))
        path = self._storage.artifact_path(
            clip.project_id, "music", f"{clip.id}_ai_{seed % 1_000_000}.wav"
        )
        self._ai.generate(prompt, clip.output_duration_s + 12, bpm, seed, path)
        track = self._analyze(path, source="SPHURA AI music (ACE-Step)",
                              license="MIT: free to use, including monetised videos")  # fmt: skip
        beat_sync_cuts(clip, track.beat_s or 60 / bpm)
        m = plan_music(clip, [], track)
        if m is None:
            return False
        tempo = 60 / track.beat_s if track.beat_s else float(bpm)
        for k in (2.0, 0.5):  # detector locked onto half or double beats: report the real tempo
            if abs(tempo / bpm - k) < 0.12:
                tempo /= k
        m["generated"] = {"mood": mood, "label": label, "bpm": round(tempo), "ai": True,
                          "prompt": prompt}  # fmt: skip
        self._finish_music(clip, m, track, choice, transcript)
        return True

    def _score(
        self, clip: Clip, choice: str, judgement: Any, transcript: Any, prev: str = "",
        force_mood: str = "",
    ) -> None:  # fmt: skip
        category = judgement.category.value if judgement and judgement.category else None
        # Picking the score again composes a new one: different seed, not the same style
        seed = _seed(clip.id + prev)
        recent = self._recent_moods.setdefault(clip.project_id, [])
        avoid = (*recent[-2:], prev) if prev else tuple(recent[-2:])
        mood = force_mood or mood_for(
            category, tuple(judgement.tags) if judgement else (), clip.style, seed, avoid
        )
        recent.append(mood)
        if self.ai_music_ready():
            try:
                if self._ai_track(clip, choice, judgement, transcript, mood, seed):
                    return
            except SphuraError as e:
                log.warning("AI music failed, using the built-in score: %s", e)
        pieces = clip.speed_pieces()
        anchor = effects_anchor(clip)

        def times() -> tuple[float, float]:
            a = clip.to_output_time(anchor) if anchor is not None else 0.0
            back = clip.to_output_time(pieces[-1][1]) if pieces else a
            return a, back

        a_out, back = times()
        bpm = fit_bpm(mood, a_out, back, seed)
        beat_sync_cuts(clip, 60 / bpm)
        pieces = clip.speed_pieces()
        anchor = effects_anchor(clip)
        a_out, back = times()
        dur = clip.output_duration_s
        path = self._storage.artifact_path(clip.project_id, "music", f"{clip.id}_score.wav")
        write_score(path, compose(ScorePlan(dur, bpm, a_out, back, mood, seed)))
        beat = 60 / bpm
        track = MusicTrack(str(path), dur + 1, back, 0.5, beat, a_out % beat)
        m = plan_music(clip, [], track)
        if m is None:
            return
        m.update(
            offset_s=0.0,
            choice=choice,
            credit="",
            generated={"mood": mood, "label": MOODS[mood].label, "bpm": round(bpm)},
        )
        if clip.style == "cinematic":
            m.update(gain_db=-7.0, duck=False, dip=None)
            clip.audio.game_gain = 0.45
        elif clip.style == "meme":
            m.update(gain_db=-16.0, dip=None)
        volume = (clip.publish.get("music") or {}).get("volume_db")
        if volume is not None:
            m["gain_db"] = float(volume)
        if transcript is not None:
            spoken = [(s.start_s, s.end_s) for s in transcript.segments if s.text.strip()]
            m["dialogue"] = dialogue_ranges(clip, spoken)
        align_to_beats(clip, m, track)  # snap accents onto the score's beats
        m["offset_s"] = 0.0  # the score is written on the clip's own timeline
        clip.effects.append(m)

    def reel_mood(self, judgement: Any, seed: int) -> tuple[str, float]:
        """Mood and tempo for a highlight reel, known before the cuts are snapped to it."""
        category = judgement.category.value if judgement and judgement.category else None
        tags = tuple(judgement.tags) if judgement else ()
        mood = mood_for(category, tags, "hype", seed)
        return mood, base_bpm(mood, seed)

    def reel_music(
        self, dest: Path, duration_s: float, mood: str, bpm: float, seed: int,
        accent_s: float, judgement: Any, game: str | None,
    ) -> dict[str, Any]:  # fmt: skip
        """A full-length soundtrack for a reel: the local AI model when it's installed,
        else the built-in composer (its big hit placed on the reel's climax)."""
        label = MOODS[mood].label
        if self.ai_music_ready():
            assert self._ai is not None and self._analyze is not None
            try:
                prompt = write_music_prompt(self._llm, judgement, game, mood, label, seed)
                self._ai.generate(prompt, duration_s + 4, round(bpm), seed, dest)
                track = self._analyze(dest)
                tempo = 60 / track.beat_s if track.beat_s else bpm
                for k in (2.0, 0.5):  # half- or double-time lock of the beat detector
                    if abs(tempo / bpm - k) < 0.12:
                        tempo /= k
                return {"path": str(dest), "bpm": tempo, "beat0_s": track.beat0_s,
                        "label": label, "mood": mood, "ai": True}  # fmt: skip
            except Exception as e:  # never lose the reel over the music
                log.warning("AI music for the reel failed, using the built-in score: %s", e)
        write_score(dest, compose(ScorePlan(duration_s + 1, bpm, accent_s, accent_s, mood, seed)))
        return {"path": str(dest), "bpm": bpm, "beat0_s": accent_s % (60 / bpm),
                "label": label, "mood": mood, "ai": False}  # fmt: skip

    def wav_for(self, project_id: str, asset_id: str) -> WavFile | None:
        """The analysis audio of a video (for effect timing), if it's still on disk."""
        return self._wav(Clip(project_id=project_id, asset_id=asset_id, title="", segments=[]))

    def song_recommendations(self, clip_id: str, safe_only: bool = True) -> dict[str, Any]:
        """Real, licence-checked songs that suit this Short. Nothing is applied or downloaded."""
        clip = self._clips.get(clip_id)
        if clip is None:
            raise NotFoundError("clip not found")
        moment = next(
            (r.candidate for r in self._queries.highlights(clip.project_id, None)
             if r.candidate.id == clip.candidate_id),
            None,
        )  # fmt: skip
        judgement = moment.judgement if moment else None
        music = next((e for e in clip.effects if e["type"] == "music"), None) or {}
        spoken = [(float(a), float(b)) for a, b in music.get("dialogue", [])]
        anchor = effects_anchor(clip)
        key_hit = clip.to_output_time(anchor) if anchor is not None else None
        brief = build_brief(clip, judgement, spoken, key_hit)
        what = (judgement.what_happens if judgement else "") or clip.title
        recs = match_songs(
            brief, self._music(), clip.publish.get("game"), what, self._llm, safe_only
        )  # fmt: skip
        return {
            "brief": brief.summary,
            "safe_only": safe_only,
            "songs": [song_dict(r) for r in recs],
            "mine": rank_library(brief, self._music()),
        }

    def set_music(self, clip_id: str, choice: str, volume_db: float | None = None) -> Clip:
        """choice: "none", "score" or the path of a track in the music folder."""
        clip = self._get(clip_id)
        tracks = self._music()
        if choice not in ("auto", "none", "score") and not any(t.path == choice for t in tracks):
            raise NotFoundError("that track isn't in your music folder")
        clip.publish = {**clip.publish, "music": {"choice": choice, "volume_db": volume_db}}
        moment = next(
            (r.candidate for r in self._queries.highlights(clip.project_id, None)
             if r.candidate.id == clip.candidate_id),
            None,
        )  # fmt: skip
        self._ctx = (
            moment.judgement if moment else None,
            self._optional(self._queries.transcript, clip.project_id),
        )
        self._apply_music(clip, tracks, reroll=choice == "score")
        self._clips.save(clip)
        return clip

    @staticmethod
    def _caption(clip: Clip) -> None:
        """On-screen text per style: setup then punchline in the meme caption bar, an
        all-caps opener for cinematic, the pop-in hook for hype. Text placed by hand in
        the timeline editor is left alone."""
        if clip.publish.get("overlays_edited"):
            return
        text = on_screen_text(clip.publish, clip.style).strip()
        total = clip.output_duration_s or clip.duration_s
        if clip.style == "meme" or clip.publish.get("caption_bar"):
            text = text or on_screen_text(clip.publish, "meme").strip()
            setup = str(clip.publish.get("setup", "")).strip()
            punch = str(clip.publish.get("punchline", "")).strip()
            anchor = effects_anchor(clip)
            k = clip.to_output_time(anchor) if anchor is not None else total * 0.65
            if "text" not in clip.publish and setup and punch and 1.5 < k < total - 0.5:
                end = max(total, 60.0)
                clip.overlays = [
                    TextOverlay(setup, 0.0, round(k - 0.1, 2), "bar"),
                    TextOverlay(punch, round(k, 2), end, "bar"),
                ]
                return
            # One line for the whole meme; the bar needs words, so fall back to the title
            text = text or str(clip.publish.get("title", ""))
            clip.overlays = [TextOverlay(text, 0.0, max(total, 60.0), "bar")] if text else []
        elif not text:
            clip.overlays = []
        elif clip.style == "cinematic":
            clip.overlays = [TextOverlay(text.upper(), 0.2, min(2.8, total), "caps")]
        else:
            clip.overlays = [TextOverlay(text, 0.0, min(3.0, total), "hook")]

    def propose_copy(self, clip_id: str) -> dict[str, Any]:
        """New title, description and hashtags written from the edited cut (its dialogue as
        it is now). Nothing is saved: the editor shows it next to the current copy."""
        clip = self._get(clip_id)
        moment = next((r.candidate for r in self._queries.highlights(clip.project_id, None)
                       if r.candidate.id == clip.candidate_id), None)  # fmt: skip
        if moment is None or self._llm is None:
            raise SphuraError("Writing copy needs the AI judge (Ollama) and an analysed moment")
        transcript = self._optional(self._queries.transcript, clip.project_id)
        game = clip.publish.get("game") or None
        new = write_copy(self._llm, moment.judgement, game, self._frames(clip, moment.peak_s),
                         _dialogue(transcript, clip))  # fmt: skip
        keys = ("youtube_title", "description", "hashtags")
        return {"current": {k: clip.publish.get(k, "") for k in keys},
                "proposed": {k: new.get(k, "") for k in keys}}  # fmt: skip

    def apply_copy(self, clip_id: str, copy: dict[str, Any]) -> Clip:
        clip = self._get(clip_id)
        keep = {k: str(copy[k]).strip() for k in ("youtube_title", "description", "hashtags")
                if isinstance(copy.get(k), str)}  # fmt: skip
        clip.publish = {**clip.publish, **keep, "edited": True}
        self._clips.save(clip)
        return clip

    def edit_text(
        self,
        clip_id: str,
        text: str | None = None,
        title: str | None = None,
        description: str | None = None,
    ) -> Clip:
        """User edits to on-screen text and post copy; marked so they're never rewritten.
        Re-render afterwards to see the change."""
        clip = self._clips.get(clip_id)
        if clip is None:
            raise NotFoundError("clip not found")
        p = dict(clip.publish)
        if text is not None:
            p["text"] = text.strip()
        if title is not None:
            p["youtube_title"] = title.strip()
        if description is not None:
            p["description"] = description.strip()
        p["edited"] = True
        clip.publish = p
        self._caption(clip)
        self._clips.save(clip)
        return clip

    # ---------- timeline editor ----------

    def title(self, clip_id: str) -> str | None:
        clip = self._clips.get(clip_id)
        return clip.title if clip else None

    def editor_state(self, clip_id: str) -> dict[str, Any]:
        clip = self._get(clip_id)
        asset = self._assets.get(clip.asset_id)
        if asset is None or asset.media_info is None:
            raise InvalidMediaError("source video details missing")
        v = asset.media_info.primary_video
        g = geometry(clip, v.display_width, v.display_height)
        kind = next((e["kind"] for e in clip.effects if e["type"] == "context"), "action")
        music = next((e for e in clip.effects if e["type"] == "music"), None)
        gen = (music or {}).get("generated") or {}
        return {
            "id": clip.id, "project_id": clip.project_id, "title": clip.title,
            "narr_bites": bool(clip.publish.get("narr_bites")),
            "style": clip.style, "aspect": clip.aspect.value, "export_dir": self._export_dir(clip),
            "out_w": g.out_w, "out_h": g.out_h, "bar_h": g.bar_h,
            "src_aspect": round(v.display_width / v.display_height, 4), "video_h": g.video_h,
            "source_duration": asset.media_info.duration_s,
            "segments": [[s.start_s, s.end_s] for s in clip.segments],
            "segments_out": _segments_out(clip),
            "teaser_out": round(clip.to_output_time(_teaser_len(clip)), 3),
            "duration": round(clip.output_duration_s, 3),
            "overlays": [{"text": o.text, "start_s": o.start_s, "end_s": o.end_s,
                          "style": o.style, "y": o.y, "size": o.size, "color": o.color,
                          "owner": o.owner, "look": o.look}
                         for o in clip.overlays],
            "fx_off": fx_off_of(clip.publish),
            "fx_kind": kind, "fx_label": LABELS.get(kind, ""),
            "toggles": [t for t in TOGGLES if t != "detail" or clip.publish.get("lore_script")],
            "caption_bar": bool(clip.publish.get("caption_bar")),
            "music": gen.get("label") or (Path(music["path"]).stem if music else None),
            "version": clip.version, "max_s": _max_s(clip),
            "opened": bool(clip.publish.get("opened")),
            "draft_fresh": self._draft_key(clip) == draft_key(clip),
            "source_missing": not Path(asset.source_uri).is_file(),
            "source_path": asset.source_uri,
            "asset_id": asset.id,
            "teaser_s": round(_teaser_len(clip), 3),
            "teaser_src": next(([e["start_s"], e["end_s"]] for e in clip.effects
                                if e["type"] == "cold_open"), None),
            "speed": [{"start_s": e["start_s"], "end_s": e["end_s"], "factor": e["factor"],
                       "type": e["type"], "owner": e.get("owner", "ai"),
                       "freeze": bool(e.get("freeze")),
                       "src_s": _src_at(clip, e["start_s"])}
                      for e in sorted(clip.effects, key=lambda e: e.get("start_s", 0.0))
                      if e["type"] in SPEED_TYPES],
            "fx": sorted((b for e in clip.effects if (b := fxspec.to_block(e))),
                         key=lambda b: (b["start_s"], b["type"])),
            "fx_spec": fxspec.spec(),
            "tr_spec": transitions.spec(),
            "text_spec": textlook.spec(),
            "super_res": clean_super_res(clip.publish.get("super_res")),
            "color": looks.clean(clip.publish.get("color")),
            "color_spec": looks.spec(),
            "enhance": enhance.clean(clip.publish.get("enhance")),
            "enhance_spec": enhance.spec(),
            "motion": keyframes.clean(clip.publish.get("motion")),
            "motion_spec": keyframes.spec(),
            "captions_y": next((e.get("y") for e in clip.effects if e["type"] == "subs"), None),
            "seg_audio": [_part_audio(clip, i) for i in range(len(clip.segments))],
            "tracks": [self._track_view(t) for t in clip.audio_tracks],
            "markers": list(clip.publish.get("markers") or []),
            "captions": [{"start": ln["start"], "end": ln["end"], "speaker": ln.get("speaker", ""),
                          "text": ln["text"], "words": ln.get("words") or []}
                         for ln in _subs(clip)],
            "narration": [{"i": i, "start": ln["start"], "end": ln["end"],
                           "text": str(ln.get("caption") or ln.get("text") or "")}
                          for i, ln in enumerate(_voice_lines(clip))
                          if not ln.get("dropped") and "start" in ln],
            "caption_style": caption_preset(clip.caption_style),
            "layout": clip.layout,
            "export_preset": str(clip.publish.get("export_preset") or "1080p60"),
            "mix": _mix(clip.publish.get("mix")),
            "sounds": list(clip.publish.get("sounds") or []),
            "direction": direction_view(clip.publish.get("direction")),
            "sound_kinds": {
                "death": sfx.DEATH_SOUNDS, "kill": sfx.KILL_SOUNDS,
                "custom": {**sfx.DEATH_SOUNDS, **sfx.KILL_SOUNDS},
            },
            "sound_len": {k: round(sfx.length_s(k), 2) for k in sfx.SOUNDS},
            "cover": _cover(clip.publish.get("cam_cover")),
            "canvas": _canvas(clip.publish.get("canvas")),
            "split": _split_view(clip.publish.get("split")),
            "stickers": [
                {k: v for k, v in s.items() if k != "path"}
                | {"url": f"/v1/stickers/{s.get('sticker_id')}/file"}
                for s in clip.publish.get("stickers") or []
            ],
            "screens": {
                k: {kk: vv for kk, vv in v.items() if kk != "path"}
                | {"video": f"/v1/screens/{v.get('id')}/video"}
                for k, v in (clip.publish.get("screens") or {}).items()
            },
            "quiet": list(clip.publish.get("quiet") or []),
            "replan_note": clip.publish.get("replan_note") or "",
            "voice": _voice_view(clip),
            "caption_styles": {k: v[0] for k, v in CAPTION_PRESETS.items()},
        }  # fmt: skip

    def _draft_info(self, clip: Clip) -> tuple[Path, str | None]:
        """The latest preview file and the edit it shows. A preview that was playing while
        the next one finished is saved under another name; the sidecar says which is newest."""
        side = self._storage.artifact_path(clip.project_id, "drafts", f"{clip.id}.json")
        try:
            info = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        name = info.get("file") if isinstance(info, dict) else None
        path = side.with_name(str(name)) if name else side.with_suffix(".mp4")
        key = info.get("key") if isinstance(info, dict) and path.is_file() else None
        return path, None if key is None else str(key)

    def draft_file(self, clip: Clip) -> Path:
        """The current preview file of a clip (whether or not it exists yet)."""
        return self._draft_info(clip)[0]

    def _draft_key(self, clip: Clip) -> str | None:
        return self._draft_info(clip)[1]

    def editor_audio(
        self, clip_id: str, segments: list[list[float]] | None = None
    ) -> dict[str, Any]:
        """Waveforms for the editor's audio tracks: game audio per part (on the Short's
        timeline, slow-mo included) and the music as it plays. Unsaved cuts map 1:1."""
        clip = self._get(clip_id)
        frame, wav = 0.05, self._wav(clip)
        saved = segments is None or [[float(a), float(b)] for a, b in segments] == [
            [s.start_s, s.end_s] for s in clip.segments
        ]
        ranges = (
            clip.segments if saved else [TimeRange(float(a), float(b)) for a, b in segments or []]
        )

        def game(src: TimeRange, pre_s: float | None) -> list[float]:
            if wav is None:
                return []
            step = frame / 4
            r = wav.rms_frames(src.start_s, src.end_s, step)
            if pre_s is None:  # unsaved cuts: drawn 1:1 like the editor does
                quads = r[: len(r) // 4 * 4].reshape(-1, 4)
                return [float(v) for v in quads.max(axis=1)] if len(quads) else []
            out0 = clip.to_output_time(pre_s)
            n = max(1, int((clip.to_output_time(pre_s + src.duration_s) - out0) / frame))
            env = [-1.0] * n
            for k, v in enumerate(r):
                j = min(n - 1, int((clip.to_output_time(pre_s + k * step) - out0) / frame))
                env[j] = max(env[j], float(v))
            for j in range(n):  # slow motion stretches the audio: fill the gaps it leaves
                if env[j] < 0:
                    env[j] = env[j - 1] if j else 0.0
            return env

        teaser = next((e for e in clip.effects if e["type"] == "cold_open"), None)
        tease = TimeRange(teaser["start_s"], teaser["end_s"]) if teaser else None
        pre = tease.duration_s if tease else 0.0
        parts = []
        for seg in ranges:
            parts.append(game(seg, pre if saved else None))
            pre += seg.duration_s
        tease_env = game(tease, 0.0) if tease and saved else (game(tease, None) if tease else [])
        peak = max([v for e in [*parts, tease_env] for v in e] or [0.0]) or 1.0

        def norm(e: list[float]) -> list[float]:  # square root: closer to how loud it sounds
            return [round(min(1.0, v / peak) ** 0.5, 3) for v in e]

        return {
            "frame_s": frame,
            "teaser": norm(tease_env),
            "parts": [norm(e) for e in parts],
            "music": self._music_track(clip, frame),
            "tracks": self._track_waves(clip),
        }

    @staticmethod
    def _track_view(t: dict[str, Any]) -> dict[str, Any]:
        """One imported audio piece as the editor sees it (path kept for relinking)."""
        return {
            "id": t["id"], "name": t.get("name", ""), "path": t.get("path", ""),
            "start_s": t.get("start_s", 0.0), "src_in_s": t.get("src_in_s", 0.0),
            "src_out_s": t.get("src_out_s", 0.0), "gain_db": t.get("gain_db", 0.0),
            "fade_in_s": t.get("fade_in_s", 0.0), "fade_out_s": t.get("fade_out_s", 0.0),
            "mute": bool(t.get("mute")), "duck": bool(t.get("duck", True)),
            "duration_s": t.get("duration_s", 0.0), "over": bool(t.get("over")),
        }  # fmt: skip

    def import_audio(
        self,
        clip_id: str,
        name: str,
        data: bytes | None = None,
        path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Save an imported song/sound and return the piece the editor adds to the
        timeline. A library file is read in place; an upload gets its own copy under the
        project's audio artifacts, so removing the Short never touches the original."""
        clip = self._get(clip_id)
        safe = Path(str(name or "audio.mp3")).name.strip() or "audio.mp3"
        if Path(safe).suffix.lower() not in AUDIO_EXT:
            kinds = ", ".join(sorted(AUDIO_EXT))
            raise SphuraError(f"{safe}: not a supported audio file ({kinds})")
        src = Path(path) if path is not None else None
        if src is not None:
            if not src.is_file():
                raise NotFoundError("that audio file was moved or deleted")
            stored = src
        else:
            if not data:
                raise SphuraError("no audio was sent")
            dest = self._storage.artifact_path(
                clip.project_id, "audio", f"{clip.id[:8]}-{new_id()[:8]}-{safe}"
            )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            stored = dest
        duration = 0.0
        if self._analyze is not None:
            with contextlib.suppress(Exception):
                duration = float(self._analyze(stored).length_s)
        if duration <= 0.05:
            raise SphuraError("SPHURA couldn't read that audio file")
        return self._track_view({
            "id": new_id(), "name": safe[:120], "path": str(stored),
            "start_s": 0.0, "src_in_s": 0.0, "src_out_s": round(duration, 3),
            "gain_db": 0.0, "fade_in_s": 0.0, "fade_out_s": 0.0,
            "mute": False, "duck": True, "duration_s": round(duration, 3),
        })

    def _track_waves(self, clip: Clip) -> list[dict[str, Any]]:
        """Peak envelopes of every imported track, over its whole file, so the timeline
        can draw any trim without asking the server again."""
        if self._envelope is None or not clip.audio_tracks:
            return []
        out: list[dict[str, Any]] = []
        cache: dict[str, list[float]] = {}
        for t in clip.audio_tracks[:12]:
            path = str(t.get("path") or "")
            dur = float(t.get("duration_s") or 0.0)
            env = cache.get(path)
            if env is None and dur > 0.1 and Path(path).is_file():
                with contextlib.suppress(Exception):  # a waveform is optional
                    env = self._envelope(Path(path), 0.0, dur, 0.1)
                cache[path] = env or []
            env = env or []
            peak = max(env or [0.0]) or 1.0
            out.append({
                "id": t["id"], "duration_s": round(dur, 3), "frame_s": 0.1,
                "env": [round((v / peak) ** 0.5, 3) for v in env],
            })  # fmt: skip
        return out

    def _clean_tracks(self, tracks: list[dict[str, Any]], total: float) -> list[dict[str, Any]]:
        """Imported audio pieces: real files, inside the source, on this Short's timeline."""
        out: list[dict[str, Any]] = []
        for t in tracks[:12]:
            path = Path(str(t.get("path") or ""))
            if not path.is_file():
                continue
            try:
                dur = float(t.get("duration_s") or 0.0)
            except (TypeError, ValueError):
                dur = 0.0
            if dur <= 0.05 and self._analyze is not None:
                with contextlib.suppress(Exception):
                    dur = float(self._analyze(path).length_s)
            if dur <= 0.05:
                continue
            try:
                a = min(max(float(t.get("src_in_s") or 0.0), 0.0), max(dur - 0.2, 0.0))
                b = min(max(float(t.get("src_out_s") or dur), a + 0.2), dur)
                start = max(0.0, float(t.get("start_s") or 0.0))
                gain = min(max(float(t.get("gain_db") or 0.0), -40.0), 12.0)
                fi = min(max(float(t.get("fade_in_s") or 0.0), 0.0), 10.0)
                fo = min(max(float(t.get("fade_out_s") or 0.0), 0.0), 10.0)
            except (TypeError, ValueError):
                continue
            if b - a < 0.2 or start >= max(total - 0.1, 0.0):
                continue
            out.append({
                "id": str(t.get("id") or new_id()), "path": str(path),
                "name": str(t.get("name") or path.stem)[:120],
                "start_s": round(start, 3), "src_in_s": round(a, 3),
                "src_out_s": round(b, 3), "gain_db": round(gain, 1),
                "fade_in_s": round(fi, 2), "fade_out_s": round(fo, 2),
                "mute": bool(t.get("mute")), "duck": bool(t.get("duck", True)),
                "duration_s": round(dur, 3), "over": bool(t.get("over")),
            })  # fmt: skip
        return out

    def _music_track(self, clip: Clip, frame: float) -> dict[str, Any] | None:
        m = next((e for e in clip.effects if e["type"] == "music"), None)
        if m is None or not Path(m["path"]).is_file():
            return None
        path, gen = Path(m["path"]), m.get("generated") or {}
        dur, t0 = clip.output_duration_s, float(m.get("in_s", 0.0))
        env: list[float] = []
        if self._envelope is not None:
            with contextlib.suppress(Exception):  # a waveform is nice to have, never required
                env = self._envelope(path, m["offset_s"] + t0, dur - t0, frame)
        peak = max(env or [0.0]) or 1.0
        track = next((t for t in self._music() if t.path == m["path"]), None)
        if track is None and self._analyze is not None:
            with contextlib.suppress(Exception):
                track = self._analyze(path)
        bpm = gen.get("bpm") or (round(60 / track.beat_s) if track and track.beat_s else None)
        beats: list[float] = []
        if track and track.beat_s > 0 and bpm:  # beat marks, spaced by the tempo shown
            step = 60 / float(bpm)
            k = math.ceil((m["offset_s"] + t0 - track.beat0_s) / step)
            while (t := track.beat0_s + k * step - m["offset_s"]) < dur:
                beats.append(round(t, 3))
                k += 1
        return {
            "name": gen.get("label") or path.stem,
            "kind": "ai" if gen.get("ai") else "score" if gen else "track",
            "mood": gen.get("mood"), "bpm": bpm,
            "in_s": round(t0, 3), "gain_db": m.get("gain_db"), "duck": m.get("duck", True),
            "path": m["path"], "offset_s": m.get("offset_s", 0.0),
            "dip": m.get("dip"), "credit": m.get("credit", ""),
            "env": [round((v / peak) ** 0.5, 3) for v in env], "beats": beats,
        }  # fmt: skip

    def _split(self, c: dict[str, Any]) -> dict[str, Any]:
        """A second video shown under the Short: which recording, from where. The file's path
        is kept with it so the renderer needs no lookup. Off, or an unknown video, is off."""
        asset = self._assets.get(str(c.get("asset_id") or ""))
        if not c.get("on") or asset is None or asset.media_info is None:
            return {"on": False}
        total = asset.media_info.duration_s
        try:
            a, b = float(c.get("start_s") or 0), float(c.get("end_s") or 0)
        except (TypeError, ValueError):
            return {"on": False}
        a = min(max(a, 0.0), max(total - 1.0, 0.0))
        b = min(max(b, a + 1.0), total)
        return {**_split_view({**c, "start_s": a, "end_s": b}), "on": b > a,
                "rows": _game_rows(asset),
                "name": asset.original_name, "path": asset.source_uri}  # fmt: skip

    def apply_edit(
        self, clip_id: str, segments: list[list[float]] | None,
        overlays: list[dict[str, Any]] | None, fx_off: list[str] | None,
        caption_bar: bool | None = None, plan: bool = True, base_version: int | None = None,
        speed: list[dict[str, Any]] | None = None,
        segment_audio: list[dict[str, Any]] | None = None,
        markers: list[dict[str, Any]] | None = None,
        captions: list[dict[str, Any]] | None = None,
        tracks: list[dict[str, Any]] | None = None,
        narration: list[dict[str, Any]] | None = None,
        caption_style: str | None = None,
        export_preset: str | None = None,
        mix: dict[str, Any] | None = None,
        quiet: list[dict[str, Any]] | None = None,
        fx: list[dict[str, Any]] | None = None,
        cover: dict[str, Any] | None = None,
        canvas: dict[str, Any] | None = None,
        split: dict[str, Any] | None = None,
        stickers: list[dict[str, Any]] | None = None,
        screens: dict[str, Any] | None = None,
        color: dict[str, Any] | None = None,
        enhance_: dict[str, Any] | None = None,
        motion: dict[str, Any] | None = None,
        sounds: list[dict[str, Any]] | None = None,
        super_res: dict[str, Any] | None = None,
    ) -> Clip:  # fmt: skip
        """Save a timeline edit. New cuts or effect switches re-plan the effects and
        re-sync the music; text placed by hand is kept from then on. plan=False (editor
        autosave) stores the edit and leaves the re-plan to the next render."""
        clip = self._get(clip_id)
        if base_version is not None and base_version != clip.version:
            raise ConflictError("This Short was changed in another tab or window")
        asset = self._assets.get(clip.asset_id)
        src_len = asset.media_info.duration_s if asset and asset.media_info else 1e9
        # Speed times refer to the cut the effects were planned for, so they go first
        replan = speed is not None and self._set_speed(clip, speed)
        if fx is not None:  # effect blocks: stored as they are, no re-plan needed
            self._set_fx(clip, fx)
        if segments is not None:
            segs = [TimeRange(max(0.0, float(a)), min(src_len, float(b))) for a, b in segments]
            segs = [s for s in segs if s.end_s - s.start_s >= 0.3]
            if not segs:
                raise SphuraError("Keep at least one part of the clip (0.3 s or longer)")
            if sum(s.duration_s for s in segs) > _max_s(clip):
                raise SphuraError(f"The video can be at most {_max_s(clip) // 60:.0f} minutes long")
            cut = whole_cuts([(s.start_s, s.end_s) for s in segs])[0] != whole_cuts(
                [(s.start_s, s.end_s) for s in clip.segments]
            )[0]
            if len(segs) != len(clip.segments) and segment_audio is None:
                clip.segment_audio = []  # an older page: per-part volume no longer lines up
            clip.segments = segs
            if cut:
                replan = True
                clip.publish = {**clip.publish, "cuts_edited": True}
        if segment_audio is not None:
            parts = [_clean_audio(a) for a in segment_audio[: len(clip.segments)]]
            parts += [_clean_audio({})] * (len(clip.segments) - len(parts))
            clip.segment_audio = parts if any(_clean_audio({}) != a for a in parts) else []
        if tracks is not None:
            end = (clip.publish.get("screens") or {}).get("end") or {}
            clip.audio_tracks = self._clean_tracks(
                tracks, clip.output_duration_s + float(end.get("duration_s") or 0.0)
            )
        if markers is not None:
            clip.publish = {**clip.publish, "markers": [
                {"src_s": round(min(max(float(m["src_s"]), 0.0), src_len), 3),
                 "label": str(m.get("label") or "")[:40]}
                for m in markers[:50] if m.get("src_s") is not None
            ]}  # fmt: skip
        if fx_off is not None:
            off = sorted({f for f in fx_off if f in TOGGLES})
            replan = replan or off != sorted(fx_off_of(clip.publish))
            clip.publish = {**clip.publish, "fx_off": off}
        if replan:
            clip.publish = {**clip.publish, "replan_pending": True}
        replanned = plan and self._replan(clip)
        bar_was = bool(clip.publish.get("caption_bar"))
        if caption_bar is not None and clip.style != "meme":
            self._set_bar(clip, caption_bar)
        if overlays is not None:
            total = clip.output_duration_s
            clip.overlays = [
                TextOverlay(
                    str(o.get("text", "")).strip()[:200],
                    round(max(0.0, float(o["start_s"])), 3),
                    round(min(total, float(o["end_s"])), 3),
                    str(o.get("style", "plain")) if o.get("style") in OVERLAY_STYLES else "plain",
                    None if o.get("y") is None else min(max(float(o["y"]), 0.0), 1.0),
                    min(max(float(o.get("size") or 1.0), 0.4), 3.0),
                    str(o.get("color") or "")[:7],
                    "user" if o.get("owner") == "user" else "ai",
                    look=textlook.clean(o.get("look")),
                )
                for o in overlays
                if str(o.get("text", "")).strip() and float(o["end_s"]) > float(o["start_s"])
            ]
            clip.publish = {**clip.publish, "overlays_edited": True}
        elif replanned:
            self._caption(clip)  # timings follow the re-planned key hit
        bar_now = bool(clip.publish.get("caption_bar"))
        if bar_now and not bar_was and not any(o.style == "bar" for o in clip.overlays):
            # Switched on: fill the new bar (setup, then punchline) and keep the user's text
            mine = [o for o in clip.overlays if o.style not in ("hook", "caps")]
            edited = clip.publish.pop("overlays_edited", None)
            self._caption(clip)
            clip.overlays = [*clip.overlays, *mine]
            if edited:
                clip.publish["overlays_edited"] = True
        elif bar_was and not bar_now:
            clip.overlays = [o for o in clip.overlays if o.style != "bar"]
        if quiet is not None:  # narration-free moments, in recording time so they survive cuts
            ok = [z for z in quiet[:50] if float(z["src_b"]) - float(z["src_a"]) >= 0.2]
            zones = [{"src_a": round(float(z["src_a"]), 2), "src_b": round(float(z["src_b"]), 2)}
                     for z in ok]  # fmt: skip
            clip.publish = {**clip.publish, "quiet": zones}
        if mix is not None:
            clip.publish = {**clip.publish, "mix": _mix(mix)}
        if export_preset in ("1080p60", "1080p30", "720p"):
            clip.publish = {**clip.publish, "export_preset": export_preset}
        if cover is not None:
            clip.publish = {**clip.publish, "cam_cover": _cover(cover)}
        if canvas is not None:
            clip.publish = {**clip.publish, "canvas": _canvas(canvas)}
        if split is not None:
            clip.publish = {**clip.publish, "split": self._split(split)}
        if stickers is not None:
            clip.publish = {**clip.publish, "stickers": stickers}
        if screens is not None:
            clip.publish = {**clip.publish, "screens": screens}
        if sounds is not None:
            clip.publish = {**clip.publish, "sounds_edited": True,
                            "sounds": sanitize_sounds(sounds, src_len)}  # fmt: skip
        for key, val, fix in (("color", color, looks.clean), ("enhance", enhance_, enhance.clean),
                              ("motion", motion, keyframes.clean),
                              ("super_res", super_res, clean_super_res)):  # fmt: skip
            if val is not None:
                got = fix(val)
                clip.publish = {k: v for k, v in clip.publish.items() if k != key}
                if got:  # nothing set: the key goes, so older exports stay fresh
                    clip.publish[key] = got
        if captions is not None or narration is not None or caption_style is not None:
            _set_captions(clip, captions, narration, caption_style)
        self._keep_subs_y(clip)
        clip.version += 1
        self._clips.save(clip)
        return clip

    def retranscribe(self, clip_id: str, part: int, whisper: Any,
                     terms: list[dict[str, Any]]) -> list[dict[str, Any]]:  # fmt: skip
        """Dialogue captions for one part, heard again (game names fixed from the dictionary).
        Times are on the Short's timeline; the editor swaps them in as one undoable step."""
        clip = self._get(clip_id)
        if not 0 <= part < len(clip.segments):
            raise NotFoundError("no such part")
        wav = self._wav(clip)
        if wav is None:
            raise SphuraError("The recording's audio isn't available: re-run the analysis")
        seg = clip.segments[part]
        pre = _teaser_len(clip) + sum(x.duration_s for x in clip.segments[:part])
        heard = whisper.transcribe(wav.read(seg.start_s, seg.end_s), wav.sample_rate, None,
                                   seg.start_s, lambda f: None)  # fmt: skip
        old = _subs(clip)
        out = []
        for h in heard:
            a, b = max(h.start_s, seg.start_s), min(h.end_s, seg.end_s)
            text = apply_known(h.text.strip(), terms)
            if b - a < 0.2 or not text:
                continue
            o0 = round(clip.to_output_time(pre + a - seg.start_s), 2)
            o1 = round(clip.to_output_time(pre + b - seg.start_s), 2)
            near = [ln for ln in old if ln["start"] < o1 and ln["end"] > o0]
            who = next((ln["speaker"] for ln in near if ln.get("speaker")), "")
            out.append({"start": o0, "end": o1, "speaker": who, "text": text})
        return out

    @staticmethod
    def _set_speed(clip: Clip, pieces: list[dict[str, Any]]) -> bool:
        """Store the editor's speed changes; True when they differ from what's planned.
        Removed AI pieces are remembered so the next re-plan doesn't bring them back."""
        total = _teaser_len(clip) + clip.duration_s
        new: list[dict[str, Any]] = []
        for p in sorted(pieces, key=lambda p: float(p["start_s"])):
            a = max(0.0, float(p["start_s"]), new[-1]["end_s"] if new else 0.0)
            b = min(total, float(p["end_s"]))
            mine = p.get("owner") == "user"
            if b - a < 0.01:
                continue
            # Your speeds are 0.25-2x; SPHURA's own (e.g. a near-freeze) pass through as planned
            lo, hi = (0.25, 2.0) if mine else (0.01, 4.0)
            e = {"type": p.get("type") if p.get("type") in SPEED_TYPES else "speed",
                 "start_s": round(a, 3), "end_s": round(b, 3),
                 "factor": round(min(max(float(p["factor"]), lo), hi), 4)}  # fmt: skip
            if not mine:  # keep what the planner stored with it (e.g. freeze)
                at = (e["start_s"], e["end_s"])
                same = [o for o in clip.effects if o["type"] in SPEED_TYPES
                        and (o["start_s"], o["end_s"]) == at]  # fmt: skip
                extra = (
                    {k: v for k, v in same[0].items() if k not in ("owner", "src_s")}
                    if same
                    else {}
                )
                e = {**extra, **e}
            if mine:
                e["owner"] = "user"
                e["src_s"] = None if p.get("src_s") is None else round(float(p["src_s"]), 3)
            new.append(e)
        old = [e for e in clip.effects if e["type"] in SPEED_TYPES]

        def sig(es: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
            return sorted((e["start_s"], e["end_s"], e["factor"], e.get("owner", "ai")) for e in es)

        if sig(old) == sig(new):
            return False
        kept = {(e["start_s"], e["end_s"]) for e in new}
        removed = list(clip.publish.get("speed_removed") or [])
        for e in old:
            src = _src_at(clip, e["start_s"])
            if (
                e.get("owner", "ai") == "ai"
                and (e["start_s"], e["end_s"]) not in kept
                and src is not None
            ):
                removed.append(src)
        clip.effects = [e for e in clip.effects if e["type"] not in SPEED_TYPES] + new
        back = [_src_at(clip, e["start_s"]) for e in new if "owner" not in e]  # e.g. an undo
        removed = [
            r for r in removed if all(b is None or abs(b - r) >= SPEED_MATCH_S for b in back)
        ]
        clip.publish = {**clip.publish, "speed_removed": removed[-50:]}
        return True

    @staticmethod
    def _set_fx(clip: Clip, blocks: list[dict[str, Any]]) -> bool:
        """Store the effect blocks from the editor; True when they differ from what's stored.
        Planned effects you removed or changed are remembered, so a re-plan doesn't bring
        them back; yours follow their moment of the recording."""
        total = _teaser_len(clip) + clip.duration_s
        old_ai = [e for e in clip.effects if fxspec.to_block(e) and e.get("owner") != "user"]
        taken: set[int] = set()
        new: list[dict[str, Any]] = []
        for b in blocks[:300]:
            e = fxspec.from_block(b, total)
            if e is None:
                continue
            blk = fxspec.to_block(e)
            if blk is None:
                continue
            if e.get("owner") == "user":
                whole = fxspec.KINDS[e["type"]].shape == fxspec.WHOLE
                e["src_s"] = None if whole else _src_at(clip, blk["start_s"])
            else:  # an untouched planned effect keeps everything the planner stored with it
                at = next((i for i, o in enumerate(old_ai) if i not in taken
                           and _same_fx(o, e)), None)  # fmt: skip
                if at is not None:
                    taken.add(at)
                    e = old_ai[at]
            new.append(e)

        def sig(es: list[dict[str, Any]]) -> list[str]:
            return sorted(json.dumps(fxspec.to_block(e), sort_keys=True) for e in es)

        old = [e for e in clip.effects if fxspec.to_block(e)]
        if sig(old) == sig(new):
            return False
        removed = list(clip.publish.get("fx_removed") or [])
        for i, o in enumerate(old_ai):
            if i not in taken:
                removed.append(_fx_mark(clip, o))
        back = [_fx_mark(clip, e) for e in new if "owner" not in e]  # e.g. an undo
        removed = [r for r in removed if not any(_fx_near(r, b) for b in back)]
        clip.effects = [e for e in clip.effects if not fxspec.to_block(e)] + new
        clip.publish = {**clip.publish, "fx_removed": removed[-100:]}
        return True

    def flush_plan(self, clip_id: str) -> None:
        """Run a re-plan that editor autosaves left pending, before anything renders."""
        clip = self._get(clip_id)
        if clip.publish.get("replan_pending"):
            self._replan(clip)
            if not clip.publish.get("overlays_edited"):
                self._caption(clip)
            self._clips.save(clip)

    def _replan(self, clip: Clip) -> bool:
        if not clip.publish.get("replan_pending"):
            return False
        if clip.publish.get("opened"):  # your own video: no auto-planned effects
            clip.publish = {k: v for k, v in clip.publish.items() if k != "replan_pending"}
            return False
        if clip.publish.get("film"):  # made from a prompt: its edit is written, never planned over
            kept_fx = [e for e in clip.effects if e.get("owner") != "user"]
            clip.effects = _keep_user_fx(clip, _keep_user_speed(clip, kept_fx))
            clip.publish = {k: v for k, v in clip.publish.items() if k != "replan_pending"}
            return False
        moment = next(
            (r.candidate for r in self._queries.highlights(clip.project_id, None)
             if r.candidate.id == clip.candidate_id),
            None,
        )  # fmt: skip
        self._ctx = (
            moment.judgement if moment else None,
            self._optional(self._queries.transcript, clip.project_id),
        )
        peak = moment.peak_s if moment else clip.segments[0].start_s
        tl = self._optional(self._queries.signals, clip.project_id)
        old_music = next((e for e in clip.effects if e["type"] == "music"), None)
        before = _fx_counts(clip.effects)
        self._plan(clip, peak, tl, self._wav(clip))
        kept = self._keep_music(clip, old_music)
        if not kept:
            self._apply_music(clip, self._music())
        note = _what_changed(before, _fx_counts(clip.effects), kept)
        clip.publish = {k: v for k, v in clip.publish.items() if k != "replan_pending"}
        clip.publish["replan_note"] = note
        if self.on_replan is not None:
            self.on_replan(clip)  # narration of Lore Shorts follows the new cut
        return True

    @staticmethod
    def _set_bar(clip: Clip, on: bool) -> None:
        if bool(clip.publish.get("caption_bar")) != on:
            clip.publish = {**clip.publish, "caption_bar": on}
            clip.crop_path = []  # the footage area changes shape: re-frame the camera

    def _keep_music(self, clip: Clip, old: dict[str, Any] | None) -> bool:
        """After an edit, re-sync the same generated track instead of making a new one."""
        gen = (old or {}).get("generated") or {}
        if not old or not gen or not Path(old["path"]).is_file():
            return False
        choice = (clip.publish.get("music") or {}).get("choice", "auto")
        _, transcript = self._ctx
        if gen.get("ai") and self._analyze is not None:
            track = self._analyze(Path(old["path"]))
            if track.length_s < clip.output_duration_s + 1:
                return False  # the edit made the Short longer than the track
            beat_sync_cuts(clip, track.beat_s or 0.5)
            m = plan_music(clip, [], track)
            if m is None:
                return False
            m["generated"] = gen
            self._finish_music(clip, m, track, choice, transcript)
            return True
        if gen.get("mood") in MOODS:  # built-in score: recompose in the same style
            self._score(clip, choice, self._ctx[0], transcript, force_mood=str(gen["mood"]))
            return True
        return False

    def draft(self, clip_id: str, full: bool = False, solo: str | None = None) -> Job:
        """Quick preview render without burned-in text (the editor draws text live).
        solo: "game", "music" or "voice" plays only that track in this preview."""
        self.flush_plan(clip_id)
        clip = self._get(clip_id)
        solo = solo if solo in ("game", "music", "voice") else None
        return self._queue.enqueue(
            Job(type=JobType.RENDER, project_id=clip.project_id,
                payload={"clip_id": clip.id, "draft": True, "full": full, "solo": solo})
        )  # fmt: skip

    def draft_path(self, clip_id: str) -> Path:
        return self._draft_info(self._get(clip_id))[0]

    def frame_slot(self, clip_id: str, t: float, width: int = 160) -> tuple[Path, str, float]:
        """Cache file, source and snapped time of a filmstrip frame (every 0.5 s of the
        recording, shared by all Shorts of the stream); wider ones for framing."""
        clip = self._get(clip_id)
        asset = self._assets.get(clip.asset_id)
        if asset is None:
            raise NotFoundError("source video not found")
        half = max(0, round(t * 2))
        name = f"strip_{half}.jpg" if width == 160 else f"strip_{half}_w{width}.jpg"
        path = self._storage.artifact_path(clip.project_id, "thumbs", name)
        return path, asset.source_uri, half / 2

    def game_stream(self, clip_id: str) -> int | None:
        """The recording's audio stream that exports use as the game sound."""
        asset = self._assets.get(self._get(clip_id).asset_id)
        mix = choose_mix_track(asset.media_info.audio) if asset and asset.media_info else None
        return mix.index if mix else None

    def source_path(self, clip_id: str) -> Path:
        clip = self._get(clip_id)
        asset = self._assets.get(clip.asset_id)
        if asset is None:
            raise NotFoundError("source video not found")
        return Path(asset.source_uri)

    def get(self, clip_id: str) -> Clip:
        return self._get(clip_id)

    def deliver(self, clip_id: str) -> str | None:
        """Copy a rendered Short, with its title and description, to its export folder."""
        clip = self._get(clip_id)
        out = self._clips.output_of(clip_id)
        src = self._assets.get(clip.asset_id)
        if not out or not Path(out).is_file() or src is None:
            return None
        return _deliver(clip, Path(out), self._export_dir(clip), src.source_uri)

    def delete(self, clip_id: str) -> None:
        """Drops the Short and its files: the render, its exported copy and the editor drafts."""
        clip = self._get(clip_id)
        gone: list[Path] = []
        if out := self._clips.output_of(clip_id):
            render = Path(out)
            copy = Path(self._export_dir(clip)).expanduser() / render.name
            src = self._assets.get(clip.asset_id)
            if src is not None and _is_source(copy, src.source_uri):
                copy = copy.with_name(f"{copy.stem}_edit.mp4")  # the original stays
            gone += [render, render.with_name(render.name + ".key"), copy, copy.with_suffix(".txt")]
        draft = self._storage.artifact_path(clip.project_id, "drafts", f"{clip_id}.mp4")
        gone += draft.parent.glob(f"{clip_id}*")
        for f in gone:
            with contextlib.suppress(OSError):  # missing, or still open in a player
                f.unlink()
        self._clips.delete(clip_id)

    def _get(self, clip_id: str) -> Clip:
        clip = self._clips.get(clip_id)
        if clip is None:
            raise NotFoundError("clip not found")
        if clip.publish.get("film") and _unplan(clip):
            clip.version += 1  # an open editor page must not write the old effects back
            self._clips.save(clip)
        return clip

    def _export_dir(self, clip: Clip) -> str:
        folder = clip.publish.get("export_dir")
        if not folder:  # made before export folders were remembered: use the usual one
            folder = str(shorts_folder(self._queries.project(clip.project_id).name) / clip.style)
        return str(folder)

    def set_export_dir(self, clip_id: str, folder: str) -> str:
        """Where this Short's exports go from now on."""
        clip = self._clips.get(clip_id)
        if clip is None:
            raise NotFoundError("clip not found")
        path = Path(folder).expanduser()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise InvalidMediaError(f"can't use that folder: {e.strerror or e}") from e
        clip.publish = {**clip.publish, "export_dir": str(path)}
        self._clips.save(clip)
        return str(path)

    def sync_screen(self, screen: dict[str, Any]) -> int:
        """A start/end screen was changed (length, text, style): every Short using it gets
        the new details, so its timeline, export freshness and publish agree with the file.
        Returns how many Shorts changed. Versions are kept: an open editor saves on top."""
        n = 0
        for clip in self._clips.with_text(str(screen["id"])):
            got = dict(clip.publish.get("screens") or {})
            slot = got.get(screen["kind"])
            if not isinstance(slot, dict) or slot.get("id") != screen["id"]:
                continue
            new = {**slot, "duration_s": screen["duration_s"], "rev": int(screen.get("rev", 0)),
                   "title": str(screen.get("title", "")).replace("*", "")}  # fmt: skip
            if new != slot:
                clip.publish = {**clip.publish, "screens": {**got, screen["kind"]: new}}
                self._clips.save(clip)
                n += 1
        return n

    def job(self, job_id: str) -> Job:
        return self._queries.job(job_id)

    def rerender(self, clip_id: str, deliver: bool = False) -> Job:
        self.flush_plan(clip_id)
        clip = self._clips.get(clip_id)
        if clip is None:
            raise NotFoundError("clip not found")
        return self.render([clip], Path(self._export_dir(clip)), deliver)[0]

    def screen_context(self, clip_id: str) -> dict[str, Any]:
        """What the start/end screen writer knows about a Short: its moment, names, game
        and a frame of the footage to build the background from."""
        clip = self._get(clip_id)
        rows = self._optional(lambda pid: self._queries.highlights(pid, None), clip.project_id)
        j = next((r.candidate.judgement for r in rows or []
                  if r.candidate.id == clip.candidate_id), None)  # fmt: skip
        asset = self._assets.get(clip.asset_id)
        segs = clip.segments
        split = clip.publish.get("split") or {}
        other = self._assets.get(str(split.get("asset_id") or "")) if split.get("on") else None
        key = segs[len(segs) // 2] if segs else None

        def at(seg: Any, f: float) -> float:
            return float(seg.start_s + seg.duration_s * f)

        # The start screen shows the viral moment: the highlight's peak (or the cold open's
        # climax), a beat before and after it, then the middle of the Short
        peak = next((float(r.candidate.peak_s) for r in rows or []
                     if r.candidate.id == clip.candidate_id), None)  # fmt: skip
        cold = next((e for e in clip.effects if e["type"] == "cold_open"), None)
        if peak is None and cold:
            peak = (float(cold["start_s"]) + float(cold["end_s"])) / 2
        stills = [at(key, 0.4), at(segs[0], 0.2), at(segs[-1], 0.65), at(key, 0.8)] if key else []
        if key and peak is not None and any(s.start_s <= peak <= s.end_s for s in segs):
            stills = [peak, max(0.0, peak - 0.5), peak + 0.5, *stills[:1]]
        end_stills = (
            [max(0.0, segs[-1].end_s - 0.3), at(segs[-1], 0.5), at(segs[0], 0.5)] if key else []
        )
        return {
            "title": clip.publish.get("youtube_title") or clip.title,
            "game": clip.publish.get("game") or "",
            "what": (j.what_happens if j else "") or clip.title,
            "names": list(j.names) if j else [],
            "compare": [_label(asset), str(split.get("name") or "") or _label(other)]
            if other
            else [],
            "frames": (self._frames(clip, key.start_s + key.duration_s / 2) if key else [])
            + (
                self.frames_at(other.id, float(split.get("start_s") or 0.0) + 1.0)[1:2]
                if other
                else []
            ),
            "source_uri": asset.source_uri if asset else "",
            "stills": stills,
            "end_stills": end_stills,
            "other_uri": other.source_uri if other else "",
            "other_s": float(split.get("start_s") or 0.0) + 1.0,
            "hook": (j.hook if j else "") or "",
        }

    def _frames(self, clip: Clip, peak_s: float) -> list[ImageInput]:
        return self.frames_at(clip.asset_id, peak_s)

    def frames_at(self, asset_id: str, peak_s: float) -> list[ImageInput]:
        """Three frames (build-up, the hit, aftermath) for the AI to look at."""
        asset = self._assets.get(asset_id)
        if self._sample is None or asset is None:
            return []
        times = [max(0.0, peak_s - 2.0), peak_s, peak_s + 1.5]
        try:
            jpegs = self._sample(asset.source_uri, times)
        except Exception:
            return []
        labels = ("Just before", "The key moment", "Right after")
        return [ImageInput(t, j, lab) for t, j, lab in zip(times, jpegs, labels, strict=False)]

    def stills(self, asset_id: str, times: list[float]) -> list[ImageInput]:
        """One frame at each time; empty when the recording can't be read."""
        asset = self._assets.get(asset_id)
        if self._sample is None or asset is None:
            return []
        try:
            jpegs = self._sample(asset.source_uri, times)
        except Exception:
            return []
        if len(jpegs) != len(times):
            return []
        return [ImageInput(t, j, "one clip") for t, j in zip(times, jpegs, strict=True)]

    def _wav(self, clip: Clip) -> WavFile | None:
        return self.sound_of(clip.project_id, clip.asset_id)

    def sound_of(self, project_id: str, asset_id: str) -> WavFile | None:
        """The mixed sound of a recording, as the analysis saved it."""
        asset = self._assets.get(asset_id)
        mix = choose_mix_track(asset.media_info.audio) if asset and asset.media_info else None
        if mix is None:
            return None
        path = self._storage.artifact_path(project_id, "proxy", f"audio_s{mix.index}.wav")
        try:
            return WavFile(path) if path.is_file() else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _optional(fn: Any, project_id: str) -> Any:
        try:
            return fn(project_id)
        except NotFoundError:
            return None


class RenderHandler:
    def __init__(
        self,
        clips: ClipRepository,
        assets: MediaAssetRepository,
        storage: StorageProvider,
        renderer: VideoRenderer,
        decoder: MediaDecoder,
        people: PeopleDetector | None = None,
        upscale: Callable[[Clip, MediaAsset, Callable[[float], None]], Any] | None = None,
    ) -> None:
        self._upscale = upscale  # AI super-resolution; None or no result = as recorded
        self._clips = clips
        self._assets = assets
        self._storage = storage
        self._renderer = renderer
        self._decoder = decoder
        self._people = people
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def __call__(self, ctx: JobContext) -> dict[str, Any]:
        # One render per clip at a time; a queued re-render then picks up the latest edit
        with self._lock_for(ctx.job.payload["clip_id"]):
            return self._render(ctx)

    def _lock_for(self, clip_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(clip_id, threading.Lock())

    def _draft_shows(self, clip: Clip, key: str) -> bool:
        """True when the saved preview is of exactly this edit."""
        side = self._storage.artifact_path(clip.project_id, "drafts", f"{clip.id}.json")
        try:
            info = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(info, dict) and info.get("key") == key

    def _draft_reusable(self, clip: Clip, vkey: str, full: bool) -> Path | None:
        """The current preview file when its picture matches vkey (same quality), else None."""
        side = self._storage.artifact_path(clip.project_id, "drafts", f"{clip.id}.json")
        try:
            info = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(info, dict) or info.get("vkey") != vkey or bool(info.get("full")) != full:
            return None
        path = side.with_name(str(info.get("file") or ""))
        return path if info.get("file") and path.is_file() else None

    def _reframe_plan(
        self, clip: Clip, asset: MediaAsset, display_aspect: float, target_aspect: float
    ) -> reframe.ReframePlan:
        """The camera path for these footage stretches, planned once: the same stretches (a
        re-render, another version of the Short) reuse it instead of decoding and detecting
        people again."""
        key = hashlib.sha1(
            json.dumps(
                [asset.id, asset.source_uri, reframe.VERSION, round(display_aspect, 4),
                 round(target_aspect, 4), [(x.start_s, x.end_s) for x in clip.render_segments()]]
            ).encode()
        ).hexdigest()  # fmt: skip
        file = self._storage.artifact_path(clip.project_id, "analysis", "reframe_cache.json")
        try:
            cache: dict[str, Any] = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        if (hit := cache.get(key)) is not None:
            try:
                return reframe.ReframePlan(
                    [CropKeyframe(*k) for k in hit["kf"]],
                    hit["layout"],
                    hit["coverage"],
                    hit["jitter"],
                )
            except (TypeError, KeyError, ValueError):
                pass
        plan = plan_reframe(
            clip, asset.source_uri, self._decoder, display_aspect, target_aspect, self._people
        )
        cache[key] = {
            "kf": [[k.t_s, k.cx, k.cy, k.zoom] for k in plan.keyframes],
            "layout": plan.layout, "coverage": plan.coverage, "jitter": plan.jitter,
        }  # fmt: skip
        if len(cache) > 400:  # old entries first
            cache = dict(list(cache.items())[-300:])
        with contextlib.suppress(OSError):
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache), encoding="utf-8")
            tmp.replace(file)
        return plan

    def _render(self, ctx: JobContext) -> dict[str, Any]:
        clip = self._clips.get(ctx.job.payload["clip_id"])
        if clip is None:
            raise NotFoundError("clip not found")
        asset = self._assets.get(clip.asset_id)
        if asset is None or asset.media_info is None:
            raise InvalidMediaError("source video details missing; re-run ingest")
        mix = choose_mix_track(asset.media_info.audio)
        suffix = (
            ""
            if clip.aspect == AspectRatio.LANDSCAPE
            else "_" + clip.aspect.value.replace(":", "x")
        )
        plan = clip.publish.get("plan") or {}
        if plan.get("variant"):  # versions of one planned Short must not overwrite each other
            suffix += f"_{plan['variant']}-{slugify(str(plan.get('label', '')), 12)}"
        elif clip.style != "hype":
            suffix += f"_{clip.style}"
        if int(clip.publish.get("take") or 1) > 1:  # another take of the same edit
            suffix += f"_v{clip.publish['take']}"
        name = f"{clip.rank or 0:02d}_{slugify(clip.title)}{suffix}.mp4"
        out = self._storage.artifact_path(clip.project_id, "renders", name)

        stale = clip.crop_version != reframe.VERSION
        if stale and clip.crop_path:
            clip.crop_path = []
            clip.layout = "auto"  # let the new planner choose crop vs fit again
        if clip.aspect != AspectRatio.LANDSCAPE and not clip.crop_path and clip.layout != "fit":
            ctx.report("reframe", 0.0, clip.title)
            v = asset.media_info.primary_video
            g = geometry(clip, v.display_width, v.display_height)
            plan = self._reframe_plan(
                clip, asset, v.display_width / v.display_height, g.video_aspect
            )
            clip.crop_path = plan.keyframes
            clip.crop_version = reframe.VERSION
            if clip.layout == "auto":
                clip.layout = plan.layout
            # The camera path is part of the editable EDL. Save it onto the latest version:
            # the editor may have autosaved edits while this render was starting
            latest = self._clips.get(clip.id) or clip
            latest.crop_path, latest.crop_version = clip.crop_path, clip.crop_version
            latest.layout = clip.layout
            self._clips.save(latest)

        sp = clip.publish.get("split")
        s2 = self._assets.get(str(sp.get("asset_id") or "")) if isinstance(sp, dict) else None
        if isinstance(sp, dict) and sp.get("on") and "rows" not in sp and s2 and s2.media_info:
            # Shorts made before this: hide the second video's face camera too
            clip.publish = {**clip.publish, "split": {**sp, "rows": _game_rows(s2)}}
        if ctx.job.payload.get("draft"):
            preview = copy.copy(clip)
            preview.overlays = []  # the editor shows text and captions live on top
            preview.effects = _no_captions(clip.effects)
            if solo := ctx.job.payload.get("solo"):  # listen to one track; never the export
                um = dict(clip.publish.get("mix") or {})
                um.update({f"{k}_off": 1.0 for k in ("game", "music", "voice") if k != solo})
                preview.publish = {**clip.publish, "mix": um}
            draft = self._storage.artifact_path(clip.project_id, "drafts", f"{clip.id}.mp4")
            ctx.report("render", 0.0, clip.title)
            full = bool(ctx.job.payload.get("full"))
            vkey = draft_video_key(clip)
            prev = self._draft_reusable(clip, vkey, full)
            remux = getattr(self._renderer, "remux_audio", None)
            tag = f"|solo:{solo}" if solo else ""
            if prev is not None and self._draft_shows(clip, draft_key(clip) + tag):
                ctx.report("render", 1.0, clip.title)  # the preview already shows this edit
                return {"clip_id": clip.id, "path": str(prev), "draft": True,
                        "duration_s": round(clip.output_duration_s, 2)}  # fmt: skip
            done = None
            if prev is not None and remux:  # only the sound changed: keep the picture
                try:
                    done = remux(
                        preview, asset.source_uri, asset.media_info, mix.index if mix else None,
                        prev, draft, lambda f: ctx.report("render", f, clip.title), not full,
                    )  # fmt: skip
                except ToolchainError as e:
                    log.warning("audio-only preview failed, rendering it fully: %s", e)
            if done is None:
                done = self._renderer.render(
                    preview, asset.source_uri, asset.media_info, mix.index if mix else None,
                    draft, lambda f: ctx.report("render", f, clip.title), draft=not full,
                )  # fmt: skip
            # Which edit this draft shows (and which file): the editor treats older ones as stale
            draft.with_suffix(".json").write_text(
                json.dumps(
                    {
                        "key": draft_key(clip) + (f"|solo:{solo}" if solo else ""),
                        "file": done.path.name,
                        "solo": solo,
                        "vkey": vkey,
                        "full": full,
                    }
                )
            )
            for other in draft.parent.glob(f"{clip.id}*.mp4"):
                if other != done.path:
                    with contextlib.suppress(OSError):  # still open in a player: next time
                        other.unlink()
            return {"clip_id": clip.id, "path": str(done.path), "draft": True,
                    "duration_s": round(done.duration_s, 2)}  # fmt: skip

        sr = None
        if self._upscale and (clip.publish.get("super_res") or {}).get("on"):
            sr = self._upscale(clip, asset, lambda f: ctx.report("upscale", f, clip.title))
        show = clip
        if sr is not None:  # its own size replaces the size half of the quality preset
            show = copy.copy(clip)
            show.publish = {**clip.publish, "export_preset": "1080p60"}
        ctx.report("render", 0.0, clip.title)
        result = self._renderer.render(
            show,
            asset.source_uri,
            asset.media_info,
            mix.index if mix else None,
            out,
            lambda f: ctx.report("render", f, clip.title),
            **({"sr": sr} if sr is not None else {}),
        )
        old = self._clips.output_of(clip.id)
        self._clips.set_output(clip.id, str(result.path))
        saved = self._clips.get(clip.id) or clip  # as stored after reframing
        with contextlib.suppress(OSError):  # lets Publish tell whether the export is current
            result.path.with_name(result.path.name + ".key").write_text(
                json.dumps({"key": final_key(saved)}), encoding="utf-8"
            )
        if old and Path(old) != result.path and Path(old).parent == out.parent:
            with contextlib.suppress(OSError):  # a render saved aside while the file was open
                Path(old).unlink()
        exported = None
        if export_dir := ctx.job.payload.get("export_dir"):
            there = (Path(export_dir).expanduser() / name).exists()
            if there or ctx.job.payload.get("deliver", True):
                exported = _deliver(clip, result.path, export_dir, asset.source_uri, name)
        return {
            "clip_id": clip.id,
            "path": str(result.path),
            "exported": exported,
            "encoder": result.encoder,
            "duration_s": round(result.duration_s, 2),
            "aspect": clip.aspect.value,
            "layout": clip.layout,
        }


def _deliver(
    clip: Clip, render: Path, folder: str, source_uri: str, name: str | None = None
) -> str:
    """Copies a finished render to the export folder, with a .txt to paste on YouTube."""
    name = name or render.name
    dest = Path(folder).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    if _is_source(dest / name, source_uri):  # never overwrite your original
        name = f"{Path(name).stem}_edit.mp4"
    out = Path(shutil.copy2(render, dest / name))
    if clip.publish:
        music = next((e for e in clip.effects if e["type"] == "music"), {})
        out.with_suffix(".txt").write_text(
            render_txt(clip.publish, music.get("credit", "")), encoding="utf-8"
        )
    return str(out)


SPEED_TYPES = ("speed", "slowmo")
SPEED_MATCH_S = 0.1  # a removed speed piece is matched by its start; pieces can be 0.2 s apart
DEATHS_OUT_S = 4.5  # a boss montage shows all the deaths in about this long, fast-forwarded
# A tall stream re-framed for Shorts: the game fills the top (stream header and sub-goal bar
# cropped off) and a wide face-cam strip sits below it.
STREAM_CANVAS: dict[str, Any] = {"on": True, "layers": [
    {"src": [0.1, 0.065, 0.8, 0.585], "dst": [0.0, 0.0, 1.0, 0.7]},
    {"src": [0.1, 0.745, 0.8, 0.255], "dst": [0.0, 0.7, 1.0, 0.3]},
]}  # fmt: skip


def _src_at(clip: Clip, pre_s: float) -> float | None:
    """Recording time at a point of the pre-speed timeline (None inside the cold open)."""
    lead = _teaser_len(clip)
    if pre_s < lead - 1e-6 or not clip.segments:
        return None
    return round(clip.to_source_time(pre_s - lead), 3)


def _clean_audio(a: dict[str, Any]) -> dict[str, Any]:
    """Per-part settings: game audio volume and mute, plus framing (auto unless set)."""
    gain = round(min(max(float(a.get("gain_db") or 0.0), -30.0), 12.0), 1)
    out: dict[str, Any] = {"gain_db": gain,
           "mute": bool(a.get("mute"))}  # fmt: skip
    if abs(float(a.get("speed") or 1.0) - 1.0) >= 0.01:
        out["speed"] = round(min(max(float(a["speed"]), 0.5), 2.0), 2)
    for k in ("cut_a", "cut_b"):  # sound-only trim: silent before/after, in recording seconds
        try:
            if a.get(k) is not None:
                out[k] = round(float(a[k]), 3)
        except (TypeError, ValueError):
            pass
    zones = []  # quieter (or louder) stretches inside the part, in recording seconds
    for z in (a.get("zones") or [])[:12]:
        try:
            za, zb = round(float(z["a"]), 3), round(float(z["b"]), 3)
            db = round(min(max(float(z.get("db", -12.0)), -30.0), 12.0), 1)
        except (KeyError, TypeError, ValueError):
            continue
        if zb - za >= 0.05:
            zones.append({"a": za, "b": zb, "db": db})
    if zones:
        out["zones"] = zones
    if (sc := scenes.clean(a.get("scene"))) is not None:
        out["scene"] = sc
    f = a.get("frame") or {}
    if f.get("mode") in ("left", "center", "right"):
        out["frame"] = {"mode": f["mode"]}
    elif f.get("mode") == "custom":
        out["frame"] = {"mode": "custom", "x": round(min(max(float(f.get("x", 0.5)), 0.0), 1.0), 3)}
    # The transition into this part (the first part: a fade in from black), and for the
    # last part a fade out to black (pipeline.transitions)
    if (t := transitions.clean(a.get("tin"), "fade_in")) is not None:
        out["tin"] = t
    if (t := transitions.clean(a.get("tout"), "fade_out")) is not None and t["type"] == "fade_out":
        out["tout"] = t
    return out


def _part_audio(clip: Clip, i: int) -> dict[str, Any]:
    return _clean_audio(clip.segment_audio[i] if i < len(clip.segment_audio) else {})


def _unplan(clip: Clip) -> bool:
    """Takes automatic effects off a Short made from a prompt; older versions of SPHURA put them
    there after a cut or a new song. Yours and the music stay. True when there were any."""
    if not any(e["type"] == "context" for e in clip.effects):  # only the planner leaves this
        return False
    stay = ("style", "music", "voiceover", "subs")
    clip.effects = [
        e for e in clip.effects if e["type"] in stay or e.get("owner") == "user" or e.get("lore")
    ]
    clip.audio.game_gain = 1.0
    total = clip.output_duration_s
    shown = [o for o in clip.overlays if o.start_s < total]
    clip.overlays = [replace(o, end_s=min(o.end_s, total)) for o in shown]
    old = ("replan_note", "replan_pending", "fx_removed", "speed_removed")
    clip.publish = {k: v for k, v in clip.publish.items() if k not in old}
    return True


def _keep_user_speed(clip: Clip, fx: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Re-planned effects with your speed changes kept: each follows the moment of the
    recording it starts on (dropped if that moment was cut out); AI pieces you removed or
    that clash with yours stay out."""
    mine = [e for e in clip.effects if e["type"] in SPEED_TYPES and e.get("owner") == "user"]
    removed = list(clip.publish.get("speed_removed") or [])
    if not mine and not removed:
        return fx
    lead = next((e["end_s"] - e["start_s"] for e in fx if e["type"] == "cold_open"), 0.0)
    placed: list[dict[str, Any]] = []
    for e in sorted(mine, key=lambda e: e["start_s"]):
        src, length = e.get("src_s"), e["end_s"] - e["start_s"]
        if src is None:  # inside the cold open
            a = e["start_s"] if e["end_s"] <= lead + 1e-6 else None
        else:
            inside = any(s.start_s <= src <= s.end_s for s in clip.segments)
            a = lead + effects_to_clip(clip, src) if inside else None
        if a is None or any(a < p["end_s"] and a + length > p["start_s"] for p in placed):
            continue
        placed.append({**e, "start_s": round(a, 3), "end_s": round(a + length, 3)})

    def gone(e: dict[str, Any]) -> bool:
        if e["type"] not in SPEED_TYPES:
            return False
        if any(e["start_s"] < p["end_s"] and e["end_s"] > p["start_s"] for p in placed):
            return True
        if e["start_s"] < lead:
            return False
        src = clip.to_source_time(e["start_s"] - lead)
        return any(abs(src - r) < SPEED_MATCH_S for r in removed)

    return [e for e in fx if not gone(e)] + placed


def _same_fx(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return json.dumps(fxspec.to_block(a), sort_keys=True) == json.dumps(
        fxspec.to_block(b), sort_keys=True
    )


def _fx_mark(clip: Clip, e: dict[str, Any]) -> dict[str, Any]:
    """Where a planned effect sat, in recording time (or on the Short's own timeline inside
    the cold open), so the next re-plan can leave it out."""
    blk = fxspec.to_block(e) or {"type": e["type"], "start_s": 0.0}
    if fxspec.KINDS[e["type"]].shape == fxspec.WHOLE:
        return {"type": e["type"]}
    return {"type": e["type"], "src_s": _src_at(clip, blk["start_s"]), "pre_s": blk["start_s"]}


def _fx_near(r: dict[str, Any], m: dict[str, Any]) -> bool:
    if r["type"] != m["type"]:
        return False
    if "pre_s" not in r or "pre_s" not in m:
        return True  # whole-Short effects (the colour grade) match by type
    if r.get("src_s") is not None and m.get("src_s") is not None:
        return bool(abs(r["src_s"] - m["src_s"]) < 0.3)
    both_cold = r.get("src_s") is None and m.get("src_s") is None
    return bool(both_cold and abs(r["pre_s"] - m["pre_s"]) < 0.3)


def _keep_user_fx(clip: Clip, fx: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Re-planned effects with yours kept: each follows the moment of the recording it
    starts on (dropped if that moment was cut out); planned ones you removed or changed
    stay out. Your colour grade replaces the planned one."""
    mine = [e for e in clip.effects if e.get("owner") == "user" and fxspec.to_block(e)]
    removed = list(clip.publish.get("fx_removed") or [])
    if not mine and not removed:
        return fx
    lead = next((e["end_s"] - e["start_s"] for e in fx if e["type"] == "cold_open"), 0.0)
    placed: list[dict[str, Any]] = []
    for e in mine:
        blk = fxspec.to_block(e)
        if blk is None:
            continue
        if fxspec.KINDS[e["type"]].shape == fxspec.WHOLE:
            placed.append(e)
            continue
        src, length = e.get("src_s"), blk["end_s"] - blk["start_s"]
        if src is None:  # inside the cold open
            a = blk["start_s"] if blk["end_s"] <= lead + 1e-6 else None
        else:
            inside = any(s.start_s <= src <= s.end_s for s in clip.segments)
            a = lead + effects_to_clip(clip, src) if inside else None
        if a is None:
            continue
        moved = {**e}
        if fxspec.KINDS[e["type"]].shape == fxspec.POINT:
            moved["t_s"] = round(a, 3)
        else:
            moved["start_s"], moved["end_s"] = round(a, 3), round(a + length, 3)
        placed.append(moved)
    own_whole = {e["type"] for e in placed if fxspec.KINDS[e["type"]].shape == fxspec.WHOLE}

    def gone(e: dict[str, Any]) -> bool:
        blk = fxspec.to_block(e)
        if blk is None:
            return False
        if e["type"] in own_whole:
            return True
        mark = {
            "type": e["type"],
            **(
                {"src_s": None, "pre_s": blk["start_s"]}
                if fxspec.KINDS[e["type"]].shape != fxspec.WHOLE
                else {}
            ),
        }
        if "pre_s" in mark and blk["start_s"] >= lead - 1e-6:
            mark["src_s"] = round(clip.to_source_time(blk["start_s"] - lead), 3)
        return any(_fx_near(r, mark) for r in removed)

    return [e for e in fx if not gone(e)] + placed


def _out_lines(clip: Clip, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Caption lines (and their word timings) moved onto the finished Short's timeline."""
    out = []
    for ln in lines:
        o = {**ln, "start": round(clip.to_output_time(ln["start"]), 2),
             "end": round(clip.to_output_time(ln["end"]), 2)}  # fmt: skip
        if ln.get("words"):
            o["words"] = [[w, round(clip.to_output_time(a), 2), round(clip.to_output_time(b), 2)]
                          for w, a, b in ln["words"]]  # fmt: skip
        out.append(o)
    return out


def _teaser_len(clip: Clip) -> float:
    return float(sum(e["end_s"] - e["start_s"] for e in clip.effects if e["type"] == "cold_open"))


def _segments_out(clip: Clip) -> list[list[float]]:
    """Where each source part lands on the finished Short's timeline (after the teaser
    and speed changes): what the editor draws and the preview plays."""
    t, out = _teaser_len(clip), []
    for seg in clip.segments:
        a, b = t, t + seg.duration_s
        out.append([round(clip.to_output_time(a), 3), round(clip.to_output_time(b), 3)])
        t = b
    return out


def _dialogue(transcript: Any, clip: Clip) -> list[str]:
    """Lines spoken inside the clip (often cutscene dialogue that names who's who)."""
    if transcript is None:
        return []
    return [
        s.text.strip()
        for s in transcript.segments
        if any(s.end_s > seg.start_s and s.start_s < seg.end_s for seg in clip.segments)
        and s.text.strip()
    ]


def _speech(transcript: Any) -> list[tuple[float, float]]:
    """Source-time spans of every spoken line."""
    if transcript is None:
        return []
    return [(s.start_s, s.end_s) for s in transcript.segments if s.text.strip()]


def _seed(clip_id: str) -> int:
    """Stable per clip, so re-renders keep the same melody."""
    return int(clip_id[:8], 16) if all(c in "0123456789abcdef" for c in clip_id[:8]) else 7


def final_key(clip: Clip) -> str:
    """Everything an export shows; post copy (title, description) and bookkeeping don't count."""
    d = clip_to_dict(clip)
    for k in ("publish", "version", "id", "rank", "candidate_id"):
        d.pop(k, None)
    pub = {
        k: clip.publish.get(k)
        for k in (
            "caption_bar",
            "fx_off",
            "mix",
            "export_preset",
            "cam_cover",
            "canvas",
            "split",
            "stickers",
            "screens",
            "sounds",
            "color",
            "enhance",
            "motion",
            "super_res",
            "level",
        )
        if k in clip.publish or k not in ("color", "enhance", "motion", "super_res", "level")
    }
    return hashlib.sha1(json.dumps([d, pub], sort_keys=True, default=str).encode()).hexdigest()[:16]


def final_fresh(clip: Clip, out: Path) -> bool | None:
    """Whether the exported file was made from the Short as it is now; None for exports
    made before SPHURA recorded this."""
    try:
        return bool(
            json.loads(out.with_name(out.name + ".key").read_text())["key"] == final_key(clip)
        )
    except OSError:
        return None
    except (ValueError, KeyError):
        return False


_SOUND_ONLY = ("music", "sfx", "voiceover")


_LAYOUT_KEYS = ("canvas", "split")  # re-layouts change the picture, so a draft must redo it


def whole_cuts(
    segs: list[Any], audio: list[dict[str, Any]] | None = None
) -> tuple[list[list[float]], list[dict[str, Any]]]:
    """The cut with splits undone: neighbours that touch in the recording and sound the same
    are one part. A split changes nothing on screen, so it must not make a preview stale."""
    au = list(audio or [])
    out: list[list[float]] = []
    out_au: list[dict[str, Any]] = []
    joined = False
    for i, (a, b) in enumerate(segs):
        cur = au[i] if i < len(au) else {}
        if out and abs(out[-1][1] - a) < 0.001 and out_au[-1] == cur:
            out[-1][1] = b
            joined = True
            continue
        out.append([a, b])
        out_au.append(cur)
    if not joined:  # nothing was split: keep the stored form, so existing previews stay fresh
        return out, au
    return out, (out_au if any(out_au) else [])


def _whole_dict(d: dict[str, Any]) -> None:
    d["segments"], au = whole_cuts(d["segments"], d.get("segment_audio"))
    if "segment_audio" in d:
        d["segment_audio"] = au


def draft_video_key(clip: Clip) -> str:
    """The picture part of draft_key: when only sound changed (mix, part volume, music,
    voice, SFX), the last preview's video is reused and only its audio is rendered."""
    d = clip_to_dict(clip)
    _whole_dict(d)
    keep = ("asset_id", "segments", "crop_path", "layout", "style", "aspect")
    sel: dict[str, Any] = {k: d.get(k) for k in keep}
    sel["effects"] = [e for e in _no_captions(clip.effects) if e["type"] not in _SOUND_ONLY]
    sel["pub"] = {k: clip.publish.get(k) for k in ("caption_bar", "fx_off", "replan_pending")}
    sel["pub"].update({k: clip.publish[k] for k in _LAYOUT_KEYS if clip.publish.get(k)})
    if clip.publish.get("color"):  # the grade is in the preview; motion is drawn live
        sel["color"] = clip.publish["color"]
    sc = [a.get("scene") for a in d.get("segment_audio") or []]
    if any(sc):
        sel["scenes"] = sc
    tr = [{k: a[k] for k in ("tin", "tout") if k in a} for a in d.get("segment_audio") or []]
    if any(tr):  # transitions change the picture: only when set, so older drafts stay fresh
        sel["tr"] = tr
    blob = json.dumps(sel, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _is_source(path: Path, source_uri: str) -> bool:
    try:
        return path.exists() and path.samefile(source_uri)
    except OSError:
        return False


def _max_s(clip: Clip) -> float:
    """Longest edit: a Short is 3 minutes; a video you opened can be a whole recording."""
    return 14400.0 if clip.publish.get("opened") else 180.0


def draft_key(clip: Clip) -> str:
    """What a draft preview shows: everything rendered except on-screen text (the editor
    draws that live), so text edits don't make the preview stale."""
    d = clip_to_dict(clip)
    _whole_dict(d)
    keep = ("segments", "effects", "audio", "crop_path", "layout", "style", "aspect")
    pub = {k: clip.publish.get(k) for k in ("caption_bar", "fx_off", "replan_pending")}
    if clip.publish.get("mix"):
        pub["mix"] = clip.publish["mix"]
    if clip.publish.get("sounds"):
        pub["sounds"] = clip.publish["sounds"]
    pub.update({k: clip.publish[k] for k in _LAYOUT_KEYS if clip.publish.get(k)})
    # The banner is drawn live in the editor and only baked into exports
    sel = {k: d.get(k) for k in keep}
    sel["effects"] = _no_captions(clip.effects)  # captions are drawn live too
    sel["v"] = 2  # drafts before this burned the captions in
    for k in ("color", "enhance"):  # only when set, so older drafts stay fresh
        if clip.publish.get(k):
            sel[k] = clip.publish[k]
    if "segment_audio" in d:  # only when set, so older drafts stay fresh
        sel["segment_audio"] = d["segment_audio"]
    blob = json.dumps([sel, pub], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _follow_cut(clip: Clip, fx: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Effects pinned to a stretch of the recording (src_a..src_b), moved to where that
    stretch now sits in the Short; dropped when it was cut out."""
    out = []
    for e in fx:
        a, b, pre = float(e["src_a"]), float(e["src_b"]), 0.0
        for seg in clip.segments:
            lo, hi = max(a, seg.start_s), min(b, seg.end_s)
            if hi - lo >= 1.0:
                s0 = clip.to_output_time(pre + lo - seg.start_s)
                s1 = clip.to_output_time(pre + hi - seg.start_s)
                out.append({**e, "start_s": round(s0 + 0.15, 2), "end_s": round(s1 - 0.1, 2)})
                break
            pre += seg.duration_s
    return out


def _no_captions(effects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for e in effects:
        if e["type"] == "subs":
            continue
        if e["type"] == "voiceover":
            lines = [{k: v for k, v in ln.items() if k != "caption"} for ln in e["lines"]]
            e = {**e, "captions": False, "lines": lines}
        out.append(e)
    return out


def _subs(clip: Clip) -> list[dict[str, Any]]:
    e = next((e for e in clip.effects if e["type"] == "subs"), None)
    return list(e["lines"]) if e else []


def _voice_lines(clip: Clip) -> list[dict[str, Any]]:
    e = next((e for e in clip.effects if e["type"] == "voiceover"), None)
    return list(e["lines"]) if e else []


def _even_words(ln: dict[str, Any]) -> list[list[Any]]:
    """Word timing for a line whose text was edited: the words share the line's time by length."""
    words = str(ln["text"]).split()
    a, b = float(ln["start"]), float(ln["end"])
    total = sum(len(w) + 1 for w in words)
    out, t = [], a
    for w in words:
        t2 = t + (b - a) * (len(w) + 1) / total
        out.append([w, round(t, 2), round(t2, 2)])
        t = t2
    return out


def _set_captions(clip: Clip, captions: list[dict[str, Any]] | None,
                  narration: list[dict[str, Any]] | None, style: str | None) -> None:  # fmt: skip
    """Captions edited in the editor: dialogue lines replace the planned ones (and are kept
    from then on); narration captions change only what's shown, not what's said."""
    if style is not None:
        clip.caption_style = caption_preset(style)
    if captions is not None:
        total = clip.output_duration_s
        lines: list[dict[str, Any]] = [{"start": round(max(0.0, float(c["start"])), 2),
                  "end": round(min(total, float(c["end"])), 2),
                  "speaker": str(c.get("speaker") or "").strip()[:40],
                  "text": str(c.get("text") or "").strip()[:300]}
                 for c in captions[:300] if str(c.get("text") or "").strip()]  # fmt: skip
        lines = sorted((ln for ln in lines if float(ln["end"]) - float(ln["start"]) >= 0.2),
                       key=lambda ln: float(ln["start"]))  # fmt: skip
        timed = {(ln["start"], ln["end"], ln["text"]): ln["words"] for ln in _subs(clip)
                 if ln.get("words")}  # fmt: skip
        for ln in lines:  # a line left as it was keeps its word timing (the shimmer)
            ln["words"] = timed.get((ln["start"], ln["end"], ln["text"])) or _even_words(ln)

        if [{k: v for k, v in ln.items() if k != "words"} for ln in lines] != [
            {k: v for k, v in ln.items() if k != "words"} for ln in _subs(clip)
        ]:
            old = next((e for e in clip.effects if e["type"] == "subs"), {})
            keep = {"y": old["y"]} if "y" in old else {}
            clip.effects = [e for e in clip.effects if e["type"] != "subs"]
            clip.effects.append({"type": "subs", "lines": lines, "edited": True, **keep})
    if narration:
        vo = next((e for e in clip.effects if e["type"] == "voiceover"), None)
        if vo:
            shown = {int(n["i"]): str(n.get("text") or "").strip()[:300] for n in narration
                     if isinstance(n.get("i"), int)}  # fmt: skip
            for i, ln in enumerate(vo["lines"]):
                if shown.get(i):
                    ln["caption"] = shown[i]


SPLIT_RATIO = (0.3, 0.7)  # the main footage's share of the height


def _tall(asset: Any) -> bool:
    info = getattr(asset, "media_info", None)
    return bool(info and info.video and info.primary_video.display_height
                > info.primary_video.display_width)


def _game_rows(asset: Any) -> list[float] | None:
    """A tall stream has its face camera below the game: only the game's rows are shown."""
    v = asset.media_info.primary_video
    return list(GAME_ROWS_VERTICAL) if v.display_height > v.display_width else None


def _split_crop(v: Any) -> list[float] | None:
    """The part of the second video to show, [left, top, right, bottom] as shares 0-1 (the
    user's own crop); None means the automatic one. At least a fifth of each side stays."""
    try:
        x0, y0, x1, y1 = (float(n) for n in v)
    except (TypeError, ValueError):
        return None
    x0, y0 = min(max(x0, 0.0), 0.8), min(max(y0, 0.0), 0.8)
    x1, y1 = max(min(x1, 1.0), x0 + 0.2), max(min(y1, 1.0), y0 + 0.2)
    return [round(x0, 4), round(y0, 4), round(min(x1, 1.0), 4), round(min(y1, 1.0), 4)]


def _label(asset: Any) -> str:
    """A video's name without folder or extension (it usually carries the game's name)."""
    name = str(getattr(asset, "original_name", "") or "")
    return re.sub(r"[_\-]+", " ", Path(name).stem).strip()


def _split_view(c: Any) -> dict[str, Any]:
    c = c if isinstance(c, dict) else {}
    return {"on": bool(c.get("on")), "asset_id": str(c.get("asset_id") or ""),
            "name": str(c.get("name") or ""), "start_s": float(c.get("start_s") or 0.0),
            "end_s": float(c.get("end_s") or 0.0),
            "ratio": min(max(float(c.get("ratio") or 0.5), SPLIT_RATIO[0]), SPLIT_RATIO[1]),
            "rows": c.get("rows") if isinstance(c.get("rows"), list) else None,
            "crop": _split_crop(c.get("crop")),
            }  # fmt: skip


CANVAS_MAX_LAYERS = 6
CANVAS_MIN = 0.04  # smallest crop or placement, as a share of the frame


def _canvas(c: dict[str, Any] | None) -> dict[str, Any]:
    """A re-layout of the source frame: each layer crops a rectangle of the recording (src)
    and places it on the Short (dst), later layers on top. All numbers are shares 0-1 of
    the source frame and of the Short's footage area. A bad layer is dropped."""
    c = c or {}

    def rect(v: Any) -> list[float] | None:
        try:
            x, y, w, h = (float(n) for n in v)
        except (TypeError, ValueError):
            return None
        w, h = min(max(w, CANVAS_MIN), 1.0), min(max(h, CANVAS_MIN), 1.0)
        return [round(min(max(x, 0.0), 1.0 - w), 4), round(min(max(y, 0.0), 1.0 - h), 4),
                round(w, 4), round(h, 4)]  # fmt: skip

    layers = []
    for ly in (c.get("layers") or [])[:CANVAS_MAX_LAYERS]:
        src = rect(ly.get("src")) if isinstance(ly, dict) else None
        dst = rect(ly.get("dst")) if isinstance(ly, dict) else None
        if src and dst:
            layers.append({"src": src, "dst": dst})
    return {"on": bool(c.get("on")) and bool(layers), "layers": layers}


def _cover(c: dict[str, Any] | None) -> dict[str, Any]:
    """The banner over a stream's face camera. top: where it starts (share of the height from
    the top; a 9:16 stream keeps its camera below about 66%). mode: live | cinematic |
    static | media (your image or GIF: media = library id, path = file). blur and dim: 0-100.
    brand: show the logo, LIVE badge and tagline."""
    c = c or {}

    def num(k: str, lo: float, hi: float, d: float) -> float:
        try:
            raw = c.get(k)
            v = float(d if raw is None else raw)
        except (TypeError, ValueError):
            v = d
        return round(min(max(v, lo), hi), 3)

    def text(k: str, d: str = "") -> str:
        return str(c[k] if c.get(k) is not None else d).strip()[:60]

    return {
        "on": bool(c.get("on")),
        "mode": c["mode"] if c.get("mode") in ("live", "cinematic", "static", "media") else "live",
        "media": re.sub(r"\W", "", str(c.get("media") or ""))[:40],
        "mname": text("mname"),
        "zoom": num("zoom", 1.0, 4.0, 1.0),
        "fit": bool(c.get("fit")),
        "stretch": bool(c.get("stretch")),
        "ar": num("ar", 0.0, 20.0, 0.0),  # the picture's width / height, for "fit banner to it"
        "px": num("px", 0.0, 1.0, 0.5),
        "py": num("py", 0.0, 1.0, 0.5),
        "path": str(c.get("path") or "")[:500],
        "top": num("top", 0.4, 0.92, 0.66),
        "blur": int(num("blur", 0, 100, 30)),
        "dim": int(num("dim", 0, 100, 35)),
        "brand": bool(c.get("brand", True)),
        "logo": bool(c.get("logo", True)),  # the channel logo, when set, replaces the name
        "name": text("name", "NODZZONE"),
        "live": bool(c.get("live", True)),
        "tag": text("tag", "FOLLOW THE JOURNEY") if "tag" in c else "FOLLOW THE JOURNEY",
    }


def _mix(m: dict[str, Any] | None) -> dict[str, float]:
    m = m or {}

    def db(k: str, lo: float, hi: float) -> float:
        return round(min(max(float(m.get(k) or 0.0), lo), hi), 1)

    return {
        "game_db": db("game_db", -30, 12),
        "music_db": db("music_db", -30, 12),
        "voice_db": db("voice_db", -20, 12),
        "music_shift_s": db("music_shift_s", -30, 30),
        **{f"{k}_off": 1.0 for k in ("game", "music", "voice") if m.get(f"{k}_off")},
    }


def _voice_view(clip: Clip) -> dict[str, Any] | None:
    e = next((e for e in clip.effects if e["type"] == "voiceover"), None)
    if not e:
        return None
    lines = [
        {
            "text": ln.get("text", ""),
            "caption": ln.get("caption", ""),
            "kind": ln.get("kind", ""),
            "start": ln.get("start"),
            "end": ln.get("end"),
            "dropped": bool(ln.get("dropped")),
            "take": int(ln.get("take") or 0),
            "mood": (ln.get("direction") or {}).get("mood", ""),
        }
        for ln in e["lines"]
    ]
    return {"voice": e.get("voice", ""), "fixed": bool(e.get("fixed")), "lines": lines}


_FX_NAMES = {
    "cold_open": ("cold open", "cold opens"),
    "punch": ("zoom punch", "zoom punches"),
    "push": ("push-in", "push-ins"),
    "speed": ("speed change", "speed changes"),
    "slowmo": ("slow-mo", "slow-mo pieces"),
    "flash": ("flash", "flashes"),
    "glitch": ("glitch", "glitches"),
    "rgb": ("colour split", "colour splits"),
    "pixel": ("pixel effect", "pixel effects"),
    "ghost": ("ghost trail", "ghost trails"),
    "sfx": ("sound effect", "sound effects"),
}


def _fx_counts(effects: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in effects:
        if e["type"] in _FX_NAMES:
            out[e["type"]] = out.get(e["type"], 0) + 1
    return out


def _what_changed(a: dict[str, int], b: dict[str, int], music_kept: bool) -> str:
    """One line for the editor: what the automatic re-plan after a cut change did."""
    bits = []
    for k in _FX_NAMES:
        x, y = a.get(k, 0), b.get(k, 0)
        if x != y:
            one, many = _FX_NAMES[k]
            bits.append(f"{one if y == 1 else many} {x} → {y}")
    bits.append("music re-synced to the new cut" if music_kept else "music chosen again")
    return "Re-planned after your cut: " + ", ".join(bits) + ". Undo the cut to go back."
