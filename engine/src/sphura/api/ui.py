"""Endpoints behind the browser UI (sphura ui). Local-only: the app refuses requests
whose Host isn't this machine, so web pages can't drive it via DNS rebinding."""

from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from html import escape as html_escape
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from sphura.application import assistant
from sphura.application.clips import final_fresh, shorts_folder
from sphura.application.library import recent_videos
from sphura.application.screens import sanitize as sanitize_screens
from sphura.application.stickers import sanitize as sanitize_stickers
from sphura.container import LocalEngine
from sphura.domain.errors import NotFoundError, SphuraError
from sphura.domain.models import (
    AspectRatio,
    EditingMode,
    JobType,
    ReviewItem,
    ReviewStatus,
    Workflow,
)
from sphura.infrastructure.ai.ollama import OllamaProvider
from sphura.infrastructure.media.ffmpeg.strip import strip_frames
from sphura.pipeline import looks, sfx
from sphura.pipeline.styles import STYLES

log = logging.getLogger(__name__)

WEB = Path(__file__).resolve().parent.parent / "web"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def engine_of(request: Request) -> LocalEngine:
    engine: LocalEngine = request.app.state.engine
    return engine


Engine = Annotated[LocalEngine, Depends(engine_of)]


class LoreIndexRequest(BaseModel):
    keys: list[str] = Field(default_factory=list)  # "p:<project id>" or "d:<download id>"


class LoreCancel(BaseModel):
    project_id: str


class LoreGameNew(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    wiki: str | None = Field(default=None, max_length=300)


class LoreAssign(BaseModel):
    key: str = Field(min_length=3, max_length=80)  # p:<project> or d:<download>
    game: str = Field(min_length=1, max_length=60)


class LoreDiscover(BaseModel):
    asset_ids: list[str] | None = None


class LoreScriptNew(BaseModel):
    idea_id: str
    style: str = "storyteller"
    minutes: int = 0


class LoreScriptPatch(BaseModel):
    title: str | None = None
    segments: list[dict[str, Any]] | None = None
    style: str | None = None


class LoreLineRewrite(BaseModel):
    hint: str = ""


class ShortsRequest(BaseModel):
    styles: list[str] = Field(default_factory=lambda: ["meme", "cinematic"])
    top: int = Field(default=4, ge=1, le=20)
    game: str | None = None
    include_maybe: bool = False
    plain: bool = False
    length_s: float | None = Field(default=None, ge=5, le=180)  # None = each style's own
    lengths: dict[str, float | None] = Field(default_factory=dict)  # per style; wins over length_s
    caption_bar: bool | None = None  # True: white caption bar on hype/cinematic too


class WorkflowRequest(ShortsRequest):
    """Options for an automated run. In `shorts` selection `top` is the maximum number of
    unique moments the run cuts (plan 5.7), each in one best-fit style; the manual
    /v1/projects/{id}/shorts endpoint keeps ShortsRequest's per-style `top`."""

    styles: list[str] = Field(default_factory=lambda: ["hype", "meme", "cinematic"])
    path: str
    project_name: str | None = None
    mode: EditingMode = EditingMode.AUTO
    selection: str = "shorts"
    language: str | None = None
    count: int = Field(default=3, ge=1, le=6)  # plans mode


class ReviewNote(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class StickerImport(BaseModel):
    url: str
    name: str = "Sticker"
    group: str = "emoji"


class RateRequest(BaseModel):
    good: bool


class MusicChoice(BaseModel):
    choice: str = Field(description='"none", "score", or the path of a track in the music folder')
    volume_db: float | None = Field(default=None, ge=-40, le=0)
    render: bool = True


class TrackMeta(BaseModel):
    file: str
    source: str = Field(default="", max_length=80)
    license: str = Field(default="", max_length=200)
    credit: str = Field(default="", max_length=300)
    tags: str = Field(default="", max_length=120)


MUSIC_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
MAX_UPLOAD = 60_000_000


class PreviewRequest(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    playlist: bool | None = None  # None: detect from the link


class AddDownloads(BaseModel):
    items: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    quality: str | None = None
    playlist_title: str | None = None
    confirm_rights: bool = False
    workflow: bool = False  # finish by starting the one-action Shorts workflow


class StorageDelete(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=20000)
    in_use_ok: bool = False  # the person confirmed deleting files a Short still uses


class EditorSave(BaseModel):
    segments: list[list[float]] | None = None
    overlays: list[dict[str, Any]] | None = None
    fx_off: list[str] | None = None
    caption_bar: bool | None = None
    render: str = "draft"  # draft (preview) | final (export the Short) | none (autosave)
    base_version: int | None = None  # the version the editor started from
    full: bool = False  # draft at full quality instead of the fast preview
    speed: list[dict[str, Any]] | None = None  # speed pieces on the pre-speed timeline
    segment_audio: list[dict[str, Any]] | None = None  # per part: gain_db, mute
    tracks: list[dict[str, Any]] | None = None  # imported audio pieces on the timeline
    markers: list[dict[str, Any]] | None = None  # in recording time: src_s, label
    captions: list[dict[str, Any]] | None = None  # dialogue: start, end, speaker, text
    narration: list[dict[str, Any]] | None = None  # narration captions shown: i, text
    caption_style: str | None = None
    export_preset: str | None = None  # 1080p60 | 1080p30 | 720p
    mix: dict[str, Any] | None = None  # game_db, music_db, voice_db, music_shift_s
    quiet: list[dict[str, Any]] | None = None  # narration-free: src_a, src_b (recording time)
    fx: list[dict[str, Any]] | None = None  # effect blocks: type, start_s, end_s, params, owner
    cover: dict[str, Any] | None = None  # face-camera cover: on, top, title, sub
    canvas: dict[str, Any] | None = None  # re-layout: layers of crop (src) and placement (dst)
    split: dict[str, Any] | None = None  # a second video stacked under the Short
    stickers: list[dict[str, Any]] | None = None  # images placed on the Short
    screens: dict[str, Any] | None = None  # start / end screen chosen: {"start": {"id"}, ...}
    sounds: list[dict[str, Any]] | None = None  # death / kill sound clips (recording time)
    color: dict[str, Any] | None = None  # colour grade: preset, amount, sliders
    enhance: dict[str, Any] | None = None  # game audio clean-up and loudness target
    motion: dict[str, Any] | None = None  # keyframes: {prop: [{t, v, ease}]}
    solo: str | None = None  # preview only: "game", "music" or "voice" alone


class EditorAudio(BaseModel):
    segments: list[list[float]] | None = None  # unsaved cuts; None = as saved


class ReelNew(BaseModel):
    name: str = ""


class ReelPaths(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=100)


class ReelMove(BaseModel):
    index: int


class ReelPatch(BaseModel):
    name: str | None = None
    settings: dict[str, Any] | None = None
    picks: list[dict[str, Any]] | None = None


class TextEdit(BaseModel):
    text: str | None = Field(default=None, max_length=120, description="on-screen text; '' = none")
    title: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=4000)
    render: bool = True


class PublishRequest(BaseModel):
    kind: str
    source_id: str
    file_key: str = ""
    title: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    category_id: str = "20"
    privacy: str
    made_for_kids: bool | None = None
    language: str = ""
    audio_language: str = ""
    playlist_id: str = ""
    playlist_title: str = ""
    thumbnail: str = ""
    publish_at: str = ""
    notify: bool = True
    synthetic: bool = False
    is_short: bool = False
    allow_repeat: bool = False
    confirmed: bool = False


class PublishSource(BaseModel):
    kind: str
    source_id: str


def _web_file(name: str, media_type: str, request: Request) -> Response:
    """UI files are read from disk per request, so an update needs no restart. The ETag
    (mtime + size) lets the browser revalidate with a tiny 304 instead of the full file."""
    path = WEB / name
    st = path.stat()
    tag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
    headers = {"Cache-Control": "no-cache", "ETag": tag}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    return Response(path.read_bytes(), media_type=media_type, headers=headers)


def _page(title: str, text: str) -> str:
    return (
        '<!doctype html><meta charset=utf-8><title>SPHURA</title><body style="font:15px '
        "'Segoe UI',sans-serif;background:#1b1916;color:#ece7df;display:grid;place-items:"
        'center;height:90vh"><div style="max-width:460px"><h2>'
        + title
        + "</h2><p>"
        + text
        + "</p></div></body>"
    )


def _track(engine: LocalEngine, clips: list[Any], jobs: list[Any]) -> None:
    """Queue tracking must never break the manual Make Shorts path."""
    try:
        engine.workflow.track(clips, jobs)
    except Exception:
        log.exception("could not add Shorts to the Review Queue")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _clip_for(engine: LocalEngine, item: ReviewItem) -> tuple[Any, str | None]:
    if item.clip_id is None:
        return None, None
    for clip, path in engine.queries.all_clips(item.project_id):
        if clip.id == item.clip_id:
            return clip, path
    return None, None


def _project_name(engine: LocalEngine, project_id: str) -> str:
    try:
        return engine.queries.project(project_id).name
    except SphuraError:
        return ""


def _publish_states(engine: LocalEngine) -> dict[str, dict[str, Any]]:
    states: dict[str, dict[str, Any]] = {}
    for record in engine.publish.history():
        if record.get("kind") != "clip":
            continue
        source = str(record.get("source_id") or "")
        if not source:
            continue
        previous = states.get(source)
        if previous is None or _record_rank(record) >= _record_rank(previous):
            states[source] = record
    return states


def _record_rank(record: dict[str, Any]) -> str:
    return str(record.get("created_at") or record.get("updated_at") or "")


def _review_context(
    engine: LocalEngine, items: list[ReviewItem]
) -> tuple[dict[str, tuple[Any, str | None]], dict[str, str]]:
    clips: dict[str, tuple[Any, str | None]] = {}
    projects: dict[str, str] = {}
    for item in items:
        if item.project_id in projects:
            continue
        projects[item.project_id] = _project_name(engine, item.project_id)
        for clip, path in engine.queries.all_clips(item.project_id):
            clips[clip.id] = (clip, path)
    return clips, projects


def _review_out(
    engine: LocalEngine,
    item: ReviewItem,
    publishes: dict[str, dict[str, Any]],
    clips: dict[str, tuple[Any, str | None]] | None = None,
    projects: dict[str, str] | None = None,
) -> dict[str, Any]:
    if clips is None:
        clip, path = _clip_for(engine, item)
    else:
        clip, path = clips.get(item.clip_id or "", (None, None))
    output = item.export_path or path
    exists = bool(output and Path(output).is_file())
    fresh = final_fresh(clip, Path(output)) if clip is not None and output and exists else None
    record = publishes.get(item.clip_id or "")
    return {
        "id": item.id,
        "workflow_id": item.workflow_id,
        "project_id": item.project_id,
        "project": (projects or {}).get(item.project_id)
        if projects is not None
        else _project_name(engine, item.project_id),
        "clip_id": item.clip_id,
        "candidate_id": item.candidate_id,
        "title": clip.title if clip is not None else item.title,
        "style": clip.style if clip is not None else item.style,
        "rank": clip.rank if clip is not None else None,
        "duration_s": round(clip.output_duration_s, 1) if clip is not None else None,
        "status": item.status.value,
        "stage": item.stage,
        "error": item.error,
        "note": item.note,
        "export_path": output,
        "file_exists": exists,
        "stale": fresh is False,
        "video_url": f"/v1/clips/{clip.id}/video" if clip is not None else None,
        "thumb_url": (
            f"/v1/projects/{item.project_id}/moments/{item.candidate_id}/thumb.jpg"
            if item.candidate_id
            else None
        ),
        "approved_at": _iso(item.approved_at),
        "rejected_at": _iso(item.rejected_at),
        "exported_at": _iso(item.exported_at),
        "published_at": _iso(item.published_at),
        "created_at": _iso(item.created_at),
        "updated_at": _iso(item.updated_at),
        "publish": (
            {
                "id": record.get("id"),
                "status": record.get("status"),
                "video_id": record.get("video_id"),
                "error": record.get("error"),
                "url": record.get("url"),
            }
            if record
            else None
        ),
    }


def _workflow_out(
    engine: LocalEngine, run: Workflow, publishes: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    items = [
        item
        for item in engine.reviews.list(project_id=run.project_id, limit=500)
        if item.workflow_id in (run.id, None)
    ]
    counts: dict[str, int] = {status.value: 0 for status in ReviewStatus}
    for item in items:
        counts[item.status.value] += 1
    clips, projects = _review_context(engine, items)
    return {
        "id": run.id,
        "project_id": run.project_id,
        "project": _project_name(engine, run.project_id),
        "source_path": run.source_path,
        "selection": run.selection,
        "status": run.status.value,
        "stage": run.stage.value,
        "error": run.error,
        "created_at": _iso(run.created_at),
        "updated_at": _iso(run.updated_at),
        "finished_at": _iso(run.finished_at),
        "counts": counts,
        "items": [_review_out(engine, item, publishes, clips, projects) for item in items],
    }


def build_router(dependencies: list[Any]) -> APIRouter:
    r = APIRouter()
    batches: dict[str, dict[str, Any]] = {}  # project -> state of the running shorts batch
    # clip -> music change in progress, or its error; AI music can take minutes to make
    music_work: dict[str, dict[str, Any]] = {}
    music_lock = threading.Lock()

    @r.get("/", include_in_schema=False)
    def index(request: Request) -> Response:
        return _web_file("index.html", "text/html; charset=utf-8", request)

    @r.get("/editor.js", include_in_schema=False)
    def editor_js(request: Request) -> Response:
        return _web_file("editor.js", "text/javascript", request)

    @r.get("/storage.js", include_in_schema=False)
    def storage_js(request: Request) -> Response:
        return _web_file("storage.js", "text/javascript", request)

    @r.get("/sounds.js", include_in_schema=False)
    def sounds_js(request: Request) -> Response:
        return _web_file("sounds.js", "text/javascript", request)

    @r.get("/v1/sounds/{kind}.wav", dependencies=dependencies)
    def sound_wav(kind: str) -> Response:
        if kind not in sfx.SOUNDS:
            raise HTTPException(404, "no such sound")
        buf = io.BytesIO()
        sfx.write_wav(buf, sfx.sound(kind))
        return Response(buf.getvalue(), media_type="audio/wav",
                        headers={"cache-control": "max-age=86400"})  # fmt: skip

    @r.get("/screens.js", include_in_schema=False)
    def screens_js(request: Request) -> Response:
        return _web_file("screens.js", "text/javascript", request)

    @r.get("/fonts/{name}", include_in_schema=False)
    def font_file(name: str) -> Response:
        # Only the fonts SPHURA ships (text looks), so the preview draws what exports do
        from sphura.pipeline.textlook import FONTS as LOOK_FONTS

        if name not in {v[2] for v in LOOK_FONTS.values() if v[2]}:
            raise HTTPException(404, "no such font")
        path = Path(__file__).resolve().parents[1] / "assets" / "fonts" / name
        return FileResponse(path, media_type="font/ttf", headers={"Cache-Control": "max-age=86400"})

    @r.get("/textlook.js", include_in_schema=False)
    def textlook_js(request: Request) -> Response:
        return _web_file("textlook.js", "text/javascript", request)

    @r.get("/transitions.js", include_in_schema=False)
    def transitions_js(request: Request) -> Response:
        return _web_file("transitions.js", "text/javascript", request)

    @r.get("/stickers.js", include_in_schema=False)
    def stickers_js(request: Request) -> Response:
        return _web_file("stickers.js", "text/javascript", request)

    @r.get("/lore_script.js", include_in_schema=False)
    def lore_script_js(request: Request) -> Response:
        return _web_file("lore_script.js", "text/javascript", request)

    @r.get("/v1/storage", dependencies=dependencies)
    def storage_status(engine: Engine) -> dict[str, Any]:
        return engine.storage_manager.status()

    @r.post("/v1/storage/scan", dependencies=dependencies)
    def storage_scan(engine: Engine) -> dict[str, Any]:
        return engine.storage_manager.scan()

    @r.post("/v1/storage/scan/cancel", dependencies=dependencies)
    def storage_cancel(engine: Engine) -> dict[str, Any]:
        return engine.storage_manager.cancel()

    @r.get("/v1/storage/files", dependencies=dependencies)
    def storage_files(
        engine: Engine, category: str | None = None, q: str = "", sort: str = "size",
        offset: int = 0, limit: int = 200,
    ) -> dict[str, Any]:  # fmt: skip
        return engine.storage_manager.files(category, q, sort, offset, limit)

    @r.post("/v1/storage/delete", dependencies=dependencies)
    def storage_delete(body: StorageDelete, engine: Engine) -> dict[str, Any]:
        return engine.storage_manager.delete(body.ids, body.in_use_ok)

    @r.get("/v1/library/recent", dependencies=dependencies)
    def recent() -> list[dict[str, Any]]:
        return recent_videos()

    @r.get("/v1/system/status", dependencies=dependencies)
    def status(engine: Engine) -> dict[str, Any]:
        llm = engine.llm
        problem = llm.problem() if isinstance(llm, OllamaProvider) else None
        tracks = engine.music.tracks()
        profile = engine.toolchain.profile()
        return {
            "ai": {
                "name": llm.info.name if llm else None,
                "local": llm.info.runs_locally if llm else None,
                "problem": problem
                or (None if llm else "No AI judge: start Ollama, then restart SPHURA"),
            },
            "music": {
                "folder": str(engine.settings.music_dir),
                "tracks": len(tracks),
                "scores": True,
                "ai": engine.ai_music.ready(),
            },
            "encoders": list(profile.h264_encoders),
            "data_dir": str(engine.settings.data_dir),
            "workflows": engine.settings.workflows,
        }

    @r.get("/v1/projects/{project_id}/moments/{candidate_id}/thumb.jpg", dependencies=dependencies)
    def thumb(project_id: str, candidate_id: str, engine: Engine) -> Response:
        path = engine.storage.artifact_path(project_id, "thumbs", f"{candidate_id}.jpg")
        if not path.is_file():
            moment = next(
                (
                    c
                    for c in engine.queries.highlights(project_id, None)
                    if c.candidate.id == candidate_id
                ),
                None,
            )
            assets = engine.queries.assets(project_id)
            if moment is None or not assets:
                raise HTTPException(404, "moment not found")
            jpeg = engine.sampler.sample(assets[0].source_uri, [moment.candidate.peak_s], 480)[0]
            path.write_bytes(jpeg)
        return FileResponse(
            path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"}
        )

    @r.get("/v1/projects/{project_id}/source", dependencies=dependencies)
    def project_source(project_id: str, engine: Engine) -> FileResponse:
        """The recording itself, so a moment can play in place (the browser seeks by range)."""
        assets = engine.queries.assets(project_id)
        path = Path(assets[0].source_uri) if assets else None
        if path is None or not path.is_file():
            raise HTTPException(404, "the original recording was moved or deleted")
        return FileResponse(path, media_type="video/mp4")

    @r.post("/v1/projects/{project_id}/moments/{candidate_id}/rate", dependencies=dependencies)
    def rate(
        project_id: str, candidate_id: str, body: RateRequest, engine: Engine
    ) -> dict[str, bool]:
        engine.feedback.rate_moment(project_id, candidate_id, body.good)
        return {"ok": True}

    @r.get("/v1/projects/{project_id}/ratings", dependencies=dependencies)
    def ratings(project_id: str, engine: Engine) -> dict[str, bool]:
        return engine.feedback.ratings(project_id)

    @r.get("/v1/projects/{project_id}/game", dependencies=dependencies)
    def game_of(project_id: str, engine: Engine) -> dict[str, Any]:
        return engine.queries.game_profile(project_id).to_dict()

    @r.post("/v1/projects/{project_id}/game", dependencies=dependencies)
    def set_game(project_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        name, genre = str(body.get("name") or ""), str(body.get("genre") or "")
        return engine.queries.set_game(project_id, name, genre).to_dict()

    @r.post("/v1/projects/{project_id}/shorts", dependencies=dependencies)
    def make_shorts(project_id: str, body: ShortsRequest, engine: Engine) -> dict[str, Any]:
        styles = [s for s in body.styles if s in STYLES]
        if not styles:
            raise HTTPException(400, f"choose at least one style: {', '.join(STYLES)}")
        if batches.get(project_id, {}).get("running"):
            raise HTTPException(409, "already preparing Shorts for this stream")
        lens = {st: _length(body.lengths.get(st, body.length_s)) for st in styles}
        project = engine.queries.project(project_id)
        out = shorts_folder(project.name)
        state: dict[str, Any] = {"running": True, "step": "starting", "error": None,
                                 "folder": str(out), "jobs": 0}  # fmt: skip
        batches[project_id] = state

        def work() -> None:
            # Copy writing can take a few seconds per clip, so this runs off the request
            try:
                for style in styles:
                    state["step"] = f"writing titles and planning edits ({style})"
                    clips = engine.clips.generate(
                        project_id, body.top, None, body.include_maybe, AspectRatio.VERTICAL,
                        None, not body.plain, style, body.game or None, lens[style],
                        body.caption_bar,
                    )  # fmt: skip
                    jobs = engine.clips.render(clips, out / style)
                    _track(engine, clips, jobs)
                    state["jobs"] += len(jobs)
                state["step"] = "rendering"
            except SphuraError as e:
                state["error"] = str(e)
            except Exception as e:
                state["error"] = f"{type(e).__name__}: {e}"
            finally:
                state["running"] = False

        threading.Thread(target=work, daemon=True, name=f"shorts-{project_id[:8]}").start()
        return state

    @r.get("/v1/projects/{project_id}/trending", dependencies=dependencies)
    def trending_plan(project_id: str, engine: Engine, game: str | None = None) -> dict[str, Any]:
        return engine.trending.plan(project_id, game)

    @r.post("/v1/projects/{project_id}/trending", dependencies=dependencies)
    def trending_make(project_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        picks = [p for p in body.get("picks", []) if isinstance(p, dict)]
        game = str(body.get("game") or "")
        if not picks:
            raise HTTPException(400, "choose at least one moment")
        if batches.get(project_id, {}).get("running"):
            raise HTTPException(409, "already preparing Shorts for this stream")
        out = shorts_folder(engine.queries.project(project_id).name) / "trending"
        state: dict[str, Any] = {"running": True, "step": "starting", "error": None,
                                 "folder": str(out), "jobs": 0}  # fmt: skip
        batches[project_id] = state

        def work() -> None:
            try:
                state["step"] = "writing titles and planning edits (trending style)"
                voices = {p["candidate_id"]: p.get("voiceover") for p in picks}
                for fmt, clips in engine.trending.make(project_id, game, picks):
                    for c in clips:
                        vo = voices.get(c.candidate_id or "")
                        if vo and vo.get("lines"):
                            state["step"] = f"recording the voice-over ({fmt})"
                            engine.voiceover.apply(c, str(vo.get("voice") or ""), vo["lines"])
                    made = engine.clips.render(clips, out / fmt)
                    _track(engine, clips, made)
                    state["jobs"] += len(made)
                state["step"] = "rendering"
            except SphuraError as e:
                state["error"] = str(e)
            except Exception as e:
                state["error"] = f"{type(e).__name__}: {e}"
            finally:
                state["running"] = False

        threading.Thread(target=work, daemon=True, name=f"trend-{project_id[:8]}").start()
        return state

    @r.get("/v1/projects/{project_id}/plans", dependencies=dependencies)
    def short_plans(project_id: str, engine: Engine) -> dict[str, Any]:
        from sphura.pipeline.planner import FORMATS, VARIANTS
        from sphura.pipeline.research import appeal
        from sphura.pipeline.trending import detect_game

        name = engine.queries.project(project_id).name
        game = detect_game(name) or ""
        moments = {r.candidate.id: r.candidate for r in engine.queries.highlights(project_id)}
        made: dict[str, dict[str, str]] = {}
        for c, _path in engine.queries.clips(project_id):
            p = c.publish.get("plan") or {}
            if p.get("story"):
                made.setdefault(p["story"], {})[p["variant"]] = c.id
        out: list[dict[str, Any]] = []
        vids, hot = _research(engine, game)
        for p in engine.clips.plans(project_id, game):
            f = FORMATS[p.format]
            words = [w.capitalize() for w in re.findall(r"[A-Za-z]{4,}", p.title)]
            a = appeal(p.names, words, vids)
            trending = sorted({n for n in p.names if n.split()[0].lower() in hot})
            out.append({
                "appeal": a, "trending": trending,
                "rank": p.score + 2.0 * float(a["lift"]) + (1.0 if trending else 0.0),
                "key": p.key, "format": p.format, "format_label": f.label,
                "structure": f.structure, "title": p.title, "reason": p.reason,
                "score": p.score, "names": p.names,
                "variants": [{"id": v, "label": VARIANTS[v].label, "about": VARIANTS[v].about}
                             for v in p.variants],
                "moments": [{"id": m, "start_s": moments[m].range.start_s,
                             "title": _title(moments[m])} for m in p.moments if m in moments],
                "made": made.get(p.key, {}),
            })  # fmt: skip
        out.sort(key=lambda x: -x["rank"])
        status = engine.research.status()
        return {
            "game": game,
            "plans": out,
            "research_updated": status.get("last_updated"),
            "research_refreshing": _keep_fresh(engine, status),
        }

    @r.post("/v1/projects/{project_id}/plans", dependencies=dependencies)
    def make_plans(project_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        from sphura.pipeline.trending import detect_game

        picks = [p for p in body.get("picks", []) if isinstance(p, dict) and p.get("key")]
        if not picks:
            raise HTTPException(400, "choose at least one Short")
        if batches.get(project_id, {}).get("running"):
            raise HTTPException(409, "already preparing Shorts for this stream")
        name = engine.queries.project(project_id).name
        game = detect_game(name) or ""
        game_name = str(body.get("game") or "") or None
        out = shorts_folder(name) / "stories"
        state: dict[str, Any] = {"running": True, "step": "starting", "error": None,
                                 "folder": str(out), "jobs": 0}  # fmt: skip
        batches[project_id] = state

        titles = _top_titles(engine, game)

        def work() -> None:
            try:
                plans = {p.key: p for p in engine.clips.plans(project_id, game)}
                for i, pick in enumerate(picks, 1):
                    plan = plans.get(str(pick["key"]))
                    if plan is None:
                        continue
                    for v in [x for x in pick.get("variants", []) if x in plan.variants]:
                        state["step"] = f"cutting Short {i}/{len(picks)}, version {v}"
                        clip = engine.clips.make_plan(project_id, plan, v, game_name, titles)
                        made = engine.clips.render([clip], out / plan.format)
                        _track(engine, [clip], made)
                        state["jobs"] += len(made)
                state["step"] = "rendering"
            except SphuraError as e:
                state["error"] = str(e)
            except Exception as e:
                state["error"] = f"{type(e).__name__}: {e}"
            finally:
                state["running"] = False

        threading.Thread(target=work, daemon=True, name=f"plan-{project_id[:8]}").start()
        return state

    @r.post("/v1/clips/{clip_id}/choose", dependencies=dependencies)
    def choose_variant(clip_id: str, engine: Engine) -> dict[str, Any]:
        """Marks this version as the one to post; its siblings stay, unmarked."""
        clip = engine.clips.choose(clip_id)
        return {"chosen": clip.id}

    @r.get("/v1/voice", dependencies=dependencies)
    def voice_status(engine: Engine) -> dict[str, Any]:
        return engine.voiceover.status()

    @r.post("/v1/voice/install", dependencies=dependencies)
    def voice_install(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.voiceover.install(str(body.get("engine") or "kokoro"))

    @r.post("/v1/voice/preview", dependencies=dependencies)
    def voice_preview(body: dict[str, Any], engine: Engine) -> FileResponse:
        text = str(body.get("text") or "").strip()[:600]
        if not text:
            raise HTTPException(400, "nothing to say")
        out = engine.voiceover.cached(text, str(body.get("voice") or ""), *_voice_args(body))
        return FileResponse(out, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @r.post("/v1/voice/plan", dependencies=dependencies)
    def voice_plan(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        """What the voice would read, for debugging and the preview panel."""
        text = str(body.get("text") or "").strip()[:600]
        return engine.voiceover.plan(text, str(body.get("voice") or ""), *_voice_args(body))

    @r.post("/v1/voice/warm", dependencies=dependencies)
    def voice_warm(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        items = [t if isinstance(t, dict) else str(t)[:400] for t in body.get("texts") or []][:20]
        game = str(body.get("game") or "") or None
        return {"queued": engine.voiceover.warm(items, str(body.get("voice") or ""), game)}

    @r.get("/v1/voice/intel", dependencies=dependencies)
    def voice_intel(engine: Engine) -> dict[str, Any]:
        from sphura.pipeline import voice_intel as VI

        return {
            "settings": engine.voice_intel.settings(),
            "games": engine.voice_intel.games(),
            "personalities": [asdict(p) for p in VI.PERSONALITIES.values()],
            "moods": list(VI.MOODS),
            "scenes": VI.SCENES,
            "engines": VI.ENGINES,
            "kinds": list(VI.KINDS),
        }

    @r.put("/v1/voice/intel/settings", dependencies=dependencies)
    def voice_intel_settings(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.voice_intel.save_settings(body)

    @r.post("/v1/voice/intel/games", dependencies=dependencies)
    def voice_intel_new_game(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.voice_intel.create_game(str(body.get("name") or ""))

    @r.get("/v1/voice/intel/{game}", dependencies=dependencies)
    def voice_intel_game(game: str, engine: Engine) -> dict[str, Any]:
        return {
            "profile": engine.voice_intel.profile(game),
            "terms": engine.voice_intel.terms(game),
        }

    @r.put("/v1/voice/intel/{game}", dependencies=dependencies)
    def voice_intel_profile(game: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.voice_intel.save_profile(game, body)

    @r.post("/v1/voice/intel/{game}/scan", dependencies=dependencies)
    def voice_intel_scan(game: str, engine: Engine) -> dict[str, Any]:
        return engine.voice_intel.scan(game)

    @r.post("/v1/voice/intel/{game}/terms", dependencies=dependencies)
    def voice_intel_term(game: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.voice_intel.upsert_term(game, body)

    @r.post("/v1/voice/intel/{game}/terms/{term_id}/verify", dependencies=dependencies)
    def voice_intel_verify(game: str, term_id: str, engine: Engine) -> dict[str, Any]:
        return engine.voice_intel.verify(game, term_id)

    @r.delete("/v1/voice/intel/{game}/terms/{term_id}", dependencies=dependencies)
    def voice_intel_delete(game: str, term_id: str, engine: Engine) -> dict[str, bool]:
        engine.voice_intel.delete_term(game, term_id)
        return {"ok": True}

    @r.post("/v1/projects/{project_id}/trending/scripts", dependencies=dependencies)
    def trending_scripts(project_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        from sphura.pipeline.trending import formats_for

        game, voice = str(body.get("game") or ""), str(body.get("voice") or "")
        fmts = {f.id: f for f in formats_for(game)}
        out = {}
        for p in body.get("picks", []):
            f = fmts.get(p.get("format"))
            if f is None:
                continue
            out[p["candidate_id"]] = engine.voiceover.script_for_moment(
                project_id, p["candidate_id"], game, voice, f.length_s, f.label
            )
        return out

    @r.get("/v1/clips/{clip_id}/voiceover", dependencies=dependencies)
    def clip_voiceover(clip_id: str, engine: Engine) -> dict[str, Any]:
        clip = engine.voiceover.get(clip_id)
        return next((e for e in clip.effects if e["type"] == "voiceover"), {})

    @r.post("/v1/clips/{clip_id}/voiceover/script", dependencies=dependencies)
    def clip_voiceover_script(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.voiceover.script_for_clip(clip_id, str(body.get("voice") or ""))

    @r.put("/v1/clips/{clip_id}/voiceover", dependencies=dependencies)
    def clip_voiceover_apply(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        clip = engine.voiceover.get(clip_id)
        effect = engine.voiceover.apply(clip, str(body.get("voice") or ""), body.get("lines") or [])
        job = engine.clips.rerender(clip_id)
        _report_later(engine, clip_id)
        return {"voiceover": effect, "job_id": job.id if job else None}

    @r.post("/v1/clips/{clip_id}/voiceover/edit", dependencies=dependencies)
    def clip_voiceover_edit(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        """The editor's voice-over track; the editor re-renders its preview itself."""
        clip = engine.voiceover.get(clip_id)
        engine.voiceover.edit_lines(clip, list(body.get("lines") or []), body.get("voice"))
        _report_later(engine, clip_id)
        state = engine.clips.editor_state(clip_id)
        return {k: state[k] for k in ("voice", "narration", "version", "draft_fresh")}

    @r.post("/v1/clips/{clip_id}/voiceover/lines/{index}/rewrite", dependencies=dependencies)
    def clip_voiceover_rewrite(
        clip_id: str, index: int, body: dict[str, Any], engine: Engine
    ) -> dict[str, Any]:
        clip = engine.voiceover.get(clip_id)
        opts = engine.voiceover.rewrite_line(
            clip, index, int(body.get("max_words") or 12), str(body.get("tone") or ""),
            str(body.get("hint") or ""),
        )  # fmt: skip
        return {"options": opts}

    @r.get("/v1/clips/{clip_id}/voiceover/report", dependencies=dependencies)
    def clip_voiceover_report(
        clip_id: str, engine: Engine, refresh: bool = False
    ) -> dict[str, Any]:
        return engine.voice_qa.clip_report(clip_id, refresh)

    @r.post("/v1/clips/{clip_id}/voiceover/lines/{index}/regenerate", dependencies=dependencies)
    def clip_voiceover_regenerate(clip_id: str, index: int, engine: Engine) -> dict[str, Any]:
        """A new take of one line; the other lines keep their audio."""
        effect = engine.voiceover.regenerate_line(engine.voiceover.get(clip_id), index)
        job = engine.clips.rerender(clip_id)
        return {"voiceover": effect, "job_id": job.id if job else None,
                "report": engine.voice_qa.clip_report(clip_id, refresh=True)}  # fmt: skip

    @r.get("/v1/voice/bench", dependencies=dependencies)
    def voice_bench(engine: Engine) -> dict[str, Any]:
        from sphura.pipeline.voice_bench import SCENES

        return {"engines": engine.voice_bench.available(), "runs": engine.voice_bench.runs(),
                "scenes": SCENES}  # fmt: skip

    @r.post("/v1/voice/bench", dependencies=dependencies)
    def voice_bench_start(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        kind = "stress" if body.get("kind") == "stress" else "bench"
        return engine.voice_bench.start([str(e) for e in body.get("engines") or []], kind)

    @r.get("/v1/voice/bench/{run_id}/{file}", dependencies=dependencies)
    def voice_bench_audio(run_id: str, file: str, engine: Engine) -> FileResponse:
        return FileResponse(engine.voice_bench.audio(run_id, file), media_type="audio/wav")

    @r.post("/v1/voice/bench/{run_id}/rate", dependencies=dependencies)
    def voice_bench_rate(run_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.voice_bench.rate(
            run_id, str(body.get("file") or ""), int(body.get("score") or 0) or None
        )

    @r.get("/v1/voice/qa", dependencies=dependencies)
    def voice_qa_status(engine: Engine) -> dict[str, Any]:
        return engine.voice_qa.status()

    @r.post("/v1/voice/qa/line", dependencies=dependencies)
    def voice_qa_line(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        game, direction, overrides, _ = _voice_args(body)
        text, voice = str(body.get("text") or "")[:600], str(body.get("voice") or "")
        return engine.voice_qa.line_report(text, voice, game, direction, overrides)

    @r.post("/v1/voice/intel/{game}/terms/{term_id}/heard", dependencies=dependencies)
    def voice_intel_heard(
        game: str, term_id: str, body: dict[str, Any], engine: Engine
    ) -> dict[str, Any]:
        """False positive: recognition hears this when the name is said right."""
        return engine.voice_qa.accept_heard(game, term_id, str(body.get("heard") or ""))

    @r.get("/v1/voice/intel/{game}/variants", dependencies=dependencies)
    def voice_intel_variants(game: str, name: str, engine: Engine) -> list[str]:
        return engine.voice_qa.variants(game, name)

    @r.delete("/v1/clips/{clip_id}/voiceover", dependencies=dependencies)
    def clip_voiceover_remove(clip_id: str, engine: Engine) -> dict[str, Any]:
        engine.voiceover.remove(engine.voiceover.get(clip_id))
        job = engine.clips.rerender(clip_id)
        return {"job_id": job.id if job else None}

    @r.get("/v1/projects/{project_id}/shorts", dependencies=dependencies)
    def shorts(project_id: str, engine: Engine) -> dict[str, Any]:
        items = []
        for clip, path in engine.queries.clips(project_id):
            if not path or not Path(path).is_file():
                continue
            items.append(
                {
                    "id": clip.id,
                    "candidate_id": clip.candidate_id,
                    "rank": clip.rank,
                    "style": clip.style,
                    "aspect": clip.aspect.value,
                    "title": clip.title,
                    "publish": clip.publish,
                    "trend": clip.publish.get("trend"),
                    "plan": clip.publish.get("plan"),
                    "chosen": bool(clip.publish.get("chosen")),
                    "lore": bool(clip.publish.get("lore_script")),
                    "voiceover": bool(
                        next((e for e in clip.effects if e["type"] == "voiceover"), None)
                    ),
                    "text": _overlay_text(clip),
                    "music": {**_music_info(clip), "work": music_work.get(clip.id)},
                    "duration_s": round(clip.output_duration_s, 1),
                    "video_url": f"/v1/clips/{clip.id}/video",
                    "modified": Path(path).stat().st_mtime,
                    "created": Path(path).stat().st_ctime,
                }
            )
        items.sort(key=lambda c: (c["rank"] or 99, c["style"]))
        renders = [j for j in engine.queries.jobs(project_id) if j.type == JobType.RENDER]
        active = [j for j in renders if not j.status.is_terminal]
        return {
            "batch": batches.get(project_id),
            "rendering": len(active),
            "progress": [{"id": j.id, "stage": j.stage, "progress": j.progress} for j in active],
            "shorts": items,
        }

    @r.post("/v1/workflows", dependencies=dependencies)
    def start_workflow(body: WorkflowRequest, engine: Engine) -> dict[str, Any]:
        options = {
            "top": body.top,
            "count": body.count,
            "styles": body.styles,
            "game": body.game,
            "include_maybe": body.include_maybe,
            "plain": body.plain,
            "length_s": body.length_s,
            "lengths": body.lengths,
            "caption_bar": body.caption_bar,
            "language": body.language,
        }
        run = engine.workflow.start_run(
            body.path, body.project_name, body.mode, body.selection, options
        )
        job = engine.queries.job(run.analyze_job_id) if run.analyze_job_id else None
        return {
            "workflow": _workflow_out(engine, run, _publish_states(engine)),
            "project": {"id": run.project_id, "name": _project_name(engine, run.project_id)},
            "analyze_job": (
                {"id": job.id, "status": job.status.value, "stage": job.stage}
                if job is not None
                else None
            ),
            "already_registered": job is None and run.stage.value == "selecting",
        }

    @r.get("/v1/workflows/{workflow_id}", dependencies=dependencies)
    def workflow_detail(workflow_id: str, engine: Engine) -> dict[str, Any]:
        run = engine.workflows.get(workflow_id)
        if run is None:
            raise HTTPException(404, "workflow not found")
        return _workflow_out(engine, run, _publish_states(engine))

    @r.post("/v1/workflows/{workflow_id}/cancel", dependencies=dependencies)
    def cancel_workflow(workflow_id: str, engine: Engine) -> dict[str, Any]:
        return {"cancelled": engine.workflow.cancel(workflow_id)}

    @r.post("/v1/workflows/{workflow_id}/retry", dependencies=dependencies)
    def retry_workflow(workflow_id: str, engine: Engine) -> dict[str, Any]:
        if not engine.workflow.retry(workflow_id):
            raise HTTPException(409, "only a failed or cancelled workflow can be retried")
        run = engine.workflows.get(workflow_id)
        return _workflow_out(engine, run, _publish_states(engine)) if run else {}

    @r.get("/v1/review/counts", dependencies=dependencies)
    def review_counts(engine: Engine, project_id: str | None = None) -> dict[str, int]:
        return {status.value: n for status, n in engine.reviews.counts(project_id).items()}

    @r.get("/v1/review", dependencies=dependencies)
    def review_queue(
        engine: Engine,
        status: str | None = None,
        project_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        statuses: set[ReviewStatus] | None = None
        if status:
            try:
                statuses = {
                    ReviewStatus(value.strip()) for value in status.split(",") if value.strip()
                }
            except ValueError as exc:
                raise HTTPException(400, f"unknown review status: {exc}") from exc
        items = engine.reviews.list(
            project_id=project_id,
            statuses=statuses,
            limit=max(1, min(limit, 500)),
            offset=max(0, offset),
        )
        publishes = _publish_states(engine)
        clips, projects = _review_context(engine, items)
        return {
            "items": [_review_out(engine, item, publishes, clips, projects) for item in items],
            "counts": {s.value: n for s, n in engine.reviews.counts(project_id).items()},
            "active_workflows": len(engine.workflows.list_processing()),
            "limit": limit,
            "offset": offset,
        }

    @r.get("/v1/review/{item_id}", dependencies=dependencies)
    def review_detail(item_id: str, engine: Engine) -> dict[str, Any]:
        item = engine.reviews.get(item_id)
        if item is None:
            raise HTTPException(404, "review item not found")
        return _review_out(engine, item, _publish_states(engine))

    @r.post("/v1/review/{item_id}/approve", dependencies=dependencies)
    def review_approve(item_id: str, engine: Engine) -> dict[str, Any]:
        item = engine.workflow.approve(item_id)
        return _review_out(engine, item, _publish_states(engine))

    @r.post("/v1/review/{item_id}/reject", dependencies=dependencies)
    def review_reject(
        item_id: str, engine: Engine, body: ReviewNote | None = None
    ) -> dict[str, Any]:
        item = engine.workflow.reject(item_id, body.note if body else None)
        return _review_out(engine, item, _publish_states(engine))

    @r.post("/v1/review/{item_id}/retry", dependencies=dependencies)
    def review_retry(item_id: str, engine: Engine) -> dict[str, Any]:
        item = engine.workflow.retry_item(item_id)
        return _review_out(engine, item, _publish_states(engine))

    @r.post("/v1/review/{item_id}/reopen", dependencies=dependencies)
    def review_reopen(item_id: str, engine: Engine) -> dict[str, Any]:
        item = engine.workflow.reopen(item_id)
        return _review_out(engine, item, _publish_states(engine))

    @r.patch("/v1/clips/{clip_id}/text", dependencies=dependencies)
    def edit_text(clip_id: str, body: TextEdit, engine: Engine) -> dict[str, Any]:
        clip = engine.clips.edit_text(clip_id, body.text, body.title, body.description)
        job = engine.clips.rerender(clip_id) if body.render else None
        return {"text": _overlay_text(clip), "job_id": job.id if job else None}

    @r.get("/v1/channel-watch", dependencies=dependencies)
    def channel_watch(engine: Engine) -> dict[str, Any]:
        return engine.channel_watch.status()

    @r.post("/v1/channel-watch", dependencies=dependencies)
    def channel_watch_set(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        url = body.get("url")
        enabled = body.get("enabled")
        return engine.channel_watch.configure(
            None if url is None else str(url), None if enabled is None else bool(enabled)
        )

    @r.post("/v1/channel-watch/run", dependencies=dependencies)
    def channel_watch_run(engine: Engine) -> dict[str, bool]:
        engine.channel_watch.run_now()
        return {"ok": True}

    @r.get("/v1/downloads", dependencies=dependencies)
    def downloads(engine: Engine) -> dict[str, Any]:
        dm = engine.downloads
        return {
            "ready": dm.tools_ready(), "setup": dm.setup, "items": dm.items(),
            "settings": asdict(dm.settings()), "storage": dm.storage(),
        }  # fmt: skip

    @r.post("/v1/downloads/tools", dependencies=dependencies)
    def download_tools(engine: Engine) -> dict[str, bool]:
        engine.downloads.install_tools()
        return {"ok": True}

    @r.post("/v1/downloads/preview", dependencies=dependencies)
    def download_preview(body: PreviewRequest, engine: Engine) -> dict[str, Any]:
        return engine.downloads.preview(_youtube_url(body.url), body.playlist)

    @r.post("/v1/downloads", dependencies=dependencies)
    def add_downloads(body: AddDownloads, engine: Engine) -> dict[str, Any]:
        if not body.confirm_rights:
            raise HTTPException(400, "confirm that these are your videos or you have permission")
        return engine.downloads.add(
            body.items, body.quality, body.playlist_title, workflow=body.workflow
        )

    @r.post("/v1/downloads/settings/choose-folder", dependencies=dependencies)
    def choose_folder(engine: Engine) -> dict[str, Any]:
        return {"folder": _choose_folder(engine.downloads.settings().folder)}

    @r.post("/v1/downloads/{download_id}/{action}", dependencies=dependencies)
    def download_action(download_id: str, action: str, engine: Engine) -> dict[str, Any]:
        dm = engine.downloads
        actions = {"pause": dm.pause, "resume": dm.resume, "cancel": dm.cancel,
                   "retry": dm.retry, "remove": dm.remove}  # fmt: skip
        if action == "edit":
            return {"project_id": dm.edit(download_id)}
        if action == "workflow":
            d = dm.detail(download_id)
            if d.status != "completed" or not d.file_path:
                raise HTTPException(409, "the download has not finished yet")
            run = engine.workflow.start_run(d.file_path, project_name=d.title)
            dm.attach_project(d.id, run.project_id)
            job = engine.queries.job(run.analyze_job_id) if run.analyze_job_id else None
            return {
                "workflow": _workflow_out(engine, run, _publish_states(engine)),
                "project": {
                    "id": run.project_id,
                    "name": _project_name(engine, run.project_id),
                },
                "analyze_job": (
                    {"id": job.id, "status": job.status.value, "stage": job.stage}
                    if job is not None
                    else None
                ),
            }
        if action == "review":
            d = dm.detail(download_id)
            if not d.project_id:
                raise HTTPException(409, "open this download in the editor first")
            return {
                "project_id": d.project_id,
                "added": engine.workflow.queue_project(d.project_id),
            }
        if action == "reveal":
            _reveal(dm.file_of(download_id))
            return {"ok": True}
        if action not in actions:
            raise HTTPException(404, f"unknown action {action}")
        actions[action](download_id)
        return {"ok": True}

    @r.delete("/v1/downloads/{download_id}/file", dependencies=dependencies)
    def delete_download(download_id: str, engine: Engine) -> dict[str, bool]:
        engine.downloads.delete_file(download_id)
        return {"ok": True}

    @r.get("/v1/downloads/{download_id}/thumb.jpg", dependencies=dependencies)
    def download_thumb(download_id: str, engine: Engine) -> Response:
        path, url = engine.downloads.thumbnail(download_id)
        if path:  # a video's thumbnail never changes once saved
            return FileResponse(path, media_type="image/jpeg",
                                headers={"Cache-Control": "max-age=86400"})  # fmt: skip
        if url.startswith("https://"):
            return RedirectResponse(url)
        raise HTTPException(404, "no thumbnail")

    @r.get("/v1/downloads/{download_id}/video", dependencies=dependencies)
    def download_video(download_id: str, engine: Engine) -> FileResponse:
        return FileResponse(engine.downloads.file_of(download_id), media_type="video/mp4")

    @r.put("/v1/downloads/settings", dependencies=dependencies)
    def download_settings(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return asdict(engine.downloads.save_settings(body))

    @r.post("/v1/assets/{asset_id}/relink", dependencies=dependencies)
    def relink_asset(asset_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        a = engine.ingest.relink(asset_id, str(body.get("path") or ""))
        return {"asset_id": a.id, "path": a.source_uri}

    @r.post("/v1/library/choose-file", dependencies=dependencies)
    def choose_file() -> dict[str, Any]:
        videos = Path.home() / "Videos"
        return {"path": _choose_video(str(videos if videos.is_dir() else Path.home()))}

    @r.post("/v1/editor/open", dependencies=dependencies)
    def open_in_editor(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        """Any video on this PC, opened whole in the timeline editor. The file stays where it
        is and is only read; reopening it returns the same edit."""
        path = str(body.get("path") or "").strip().strip('"')
        if not path:
            raise HTTPException(400, "choose a video first")
        try:
            res = engine.ingest.ingest_local_file(path)
            clip, existing = engine.clips.open_video(
                res.asset.id, Path(path).stem[:80] or "My video", bool(body.get("fresh"))
            )
        except SphuraError as e:
            raise HTTPException(400, str(e)) from e
        info = res.asset.media_info
        return {"clip_id": clip.id, "project_id": clip.project_id, "title": clip.title,
                "existing": existing, "duration_s": info.duration_s if info else 0.0,
                "size_mb": round(res.asset.size_bytes / 1e6)}  # fmt: skip

    @r.get("/v1/music", dependencies=dependencies)
    def music(engine: Engine) -> dict[str, Any]:
        tracks = engine.music.tracks()
        return {
            "folder": str(engine.settings.music_dir),
            "tracks": [
                {
                    "path": t.path,
                    "file": Path(t.path).name,
                    "name": t.name,
                    "length_s": t.length_s,
                    "bpm": round(60 / t.beat_s) if t.beat_s else None,
                    "drop_s": t.drop_s,
                    "tone": "dark"
                    if t.brightness < 0.25
                    else "bright"
                    if t.brightness > 0.5
                    else "balanced",
                    "builds": t.dynamics_db > 8,
                    "source": t.source,
                    "license": t.license,
                    "credit": t.credit,
                    "tags": t.tags,
                }
                for t in sorted(tracks, key=lambda t: Path(t.path).stem.lower())
            ],
        }

    @r.get("/v1/music/ai", dependencies=dependencies)
    def ai_music(engine: Engine) -> dict[str, Any]:
        ai = engine.ai_music
        return {"ready": ai.ready(), "install": ai.status, "folder": str(ai.root)}

    @r.post("/v1/music/ai/install", dependencies=dependencies)
    def ai_music_install(engine: Engine) -> dict[str, bool]:
        engine.ai_music.install()
        return {"ok": True}

    @r.post("/v1/music/upload", dependencies=dependencies)
    async def upload_music(request: Request, name: str, engine: Engine) -> dict[str, Any]:
        """Raw file body (no multipart dependency); saved into the music folder."""
        safe = Path(name).name.strip()
        if Path(safe).suffix.lower() not in MUSIC_EXT:
            raise HTTPException(400, f"music must be one of {', '.join(sorted(MUSIC_EXT))}")
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
            raise HTTPException(413, "file too large (max 60 MB)")
        data = await request.body()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "file too large (max 60 MB)")
        folder = engine.settings.music_dir
        folder.mkdir(parents=True, exist_ok=True)
        (folder / safe).write_bytes(data)
        return {"saved": str(folder / safe)}

    @r.patch("/v1/music/meta", dependencies=dependencies)
    def music_meta(body: TrackMeta, engine: Engine) -> dict[str, bool]:
        try:
            engine.music.set_meta(body.file, body.model_dump(exclude={"file"}))
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        return {"ok": True}

    @r.post("/v1/music/open-folder", dependencies=dependencies)
    def open_music_folder(engine: Engine) -> dict[str, bool]:
        engine.settings.music_dir.mkdir(parents=True, exist_ok=True)
        _reveal(engine.settings.music_dir)
        return {"ok": True}

    @r.post("/v1/clips/{clip_id}/audio", dependencies=dependencies)
    async def upload_clip_audio(
        request: Request, clip_id: str, name: str, engine: Engine
    ) -> dict[str, Any]:
        """Raw audio body, saved onto this Short's timeline (MP3, WAV, M4A, AAC…)."""
        safe = Path(name).name.strip()
        if Path(safe).suffix.lower() not in MUSIC_EXT:
            raise HTTPException(400, f"audio must be one of {', '.join(sorted(MUSIC_EXT))}")
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
            raise HTTPException(413, "file too large (max 60 MB)")
        data = await request.body()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "file too large (max 60 MB)")
        try:
            return engine.clips.import_audio(clip_id, safe, data=data)
        except SphuraError as e:
            raise HTTPException(400, str(e)) from e

    @r.post("/v1/clips/{clip_id}/audio/library", dependencies=dependencies)
    def add_clip_audio(
        clip_id: str, body: dict[str, Any], engine: Engine
    ) -> dict[str, Any]:
        """Use a track already on disk (your music folder) without copying it."""
        path = str(body.get("path") or "").strip()
        if not path:
            raise HTTPException(400, "path is required")
        try:
            return engine.clips.import_audio(clip_id, Path(path).name, path=path)
        except SphuraError as e:
            raise HTTPException(400, str(e)) from e

    @r.patch("/v1/clips/{clip_id}/music", dependencies=dependencies)
    def set_music(clip_id: str, body: MusicChoice, engine: Engine) -> dict[str, Any]:
        if music_work.get(clip_id, {}).get("busy"):
            raise HTTPException(409, "Music for this Short is already being made")
        music_work[clip_id] = {"busy": True}

        def work() -> None:
            try:
                with music_lock:  # one at a time: they share the AI music model
                    engine.clips.set_music(clip_id, body.choice, body.volume_db)
                if body.render:
                    engine.clips.rerender(clip_id)
                music_work.pop(clip_id, None)
            except Exception as e:  # shown on the Short instead of failing silently
                log.exception("music change failed for %s", clip_id)
                music_work[clip_id] = {"busy": False, "error": str(e) or type(e).__name__}

        threading.Thread(target=work, daemon=True, name=f"music-{clip_id[:8]}").start()
        return {"started": True}

    @r.post("/v1/clips/{clip_id}/copy/propose", dependencies=dependencies)
    def copy_propose(clip_id: str, engine: Engine) -> dict[str, Any]:
        return engine.clips.propose_copy(clip_id)

    @r.put("/v1/clips/{clip_id}/copy", dependencies=dependencies)
    def copy_apply(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        clip = engine.clips.apply_copy(clip_id, body)
        return {k: clip.publish.get(k, "") for k in ("youtube_title", "description", "hashtags")}

    @r.get("/v1/clips/{clip_id}/music/work", dependencies=dependencies)
    def music_progress(clip_id: str) -> dict[str, Any]:
        return music_work.get(clip_id) or {"busy": False}

    @r.get("/v1/clips/{clip_id}/editor", dependencies=dependencies)
    def editor(clip_id: str, engine: Engine) -> dict[str, Any]:
        state = engine.clips.editor_state(clip_id)
        state["has_draft"] = engine.clips.draft_path(clip_id).is_file()
        return state

    @r.post("/v1/clips/{clip_id}/export-folder", dependencies=dependencies)
    def export_folder(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        """Pick (or take a typed) folder for this Short's exports."""
        folder = str(body.get("folder") or "").strip() or _pick(
            "askdirectory(initialdir=sys.argv[1], title='Choose where to export')",
            engine.clips.editor_state(clip_id)["export_dir"],
        )
        return {"folder": engine.clips.set_export_dir(clip_id, folder) if folder else None}

    @r.post("/v1/clips/{clip_id}/editor/audio", dependencies=dependencies)
    def editor_audio(clip_id: str, body: EditorAudio, engine: Engine) -> dict[str, Any]:
        return engine.clips.editor_audio(clip_id, body.segments)

    def _terms(engine: Engine, clip_id: str) -> list[dict[str, Any]]:
        game = engine.voiceover.game_of(engine.voiceover.get(clip_id))
        return engine.voice_intel.terms(game) if game else []

    @r.post("/v1/clips/{clip_id}/captions/names", dependencies=dependencies)
    def caption_names(clip_id: str, body: dict[str, Any], engine: Engine) -> list[dict[str, Any]]:
        from sphura.pipeline.captions import name_fixes

        texts = [str(t) for t in body.get("texts") or []][:500]
        return name_fixes(texts, _terms(engine, clip_id))

    @r.post("/v1/clips/{clip_id}/captions/retranscribe", dependencies=dependencies)
    def caption_retranscribe(
        clip_id: str, body: dict[str, Any], engine: Engine
    ) -> list[dict[str, Any]]:
        terms = _terms(engine, clip_id)
        return engine.clips.retranscribe(clip_id, int(body.get("part", -1)), engine.whisper, terms)

    @r.put("/v1/clips/{clip_id}/editor", dependencies=dependencies)
    def save_editor(clip_id: str, body: EditorSave, engine: Engine) -> dict[str, Any]:
        clips = engine.clips
        if body.render not in ("draft", "final", "none"):
            raise HTTPException(400, "render must be draft, final or none")
        clip = clips.apply_edit(
            clip_id, body.segments, body.overlays, body.fx_off, body.caption_bar,
            plan=body.render != "none", base_version=body.base_version,
            speed=body.speed, segment_audio=body.segment_audio, markers=body.markers,
            captions=body.captions, tracks=body.tracks,
            narration=body.narration, caption_style=body.caption_style,
            export_preset=body.export_preset, mix=body.mix, quiet=body.quiet, fx=body.fx,
            cover=_cover_media(body.cover, engine), canvas=body.canvas, split=body.split,
            stickers=None
            if body.stickers is None
            else sanitize_stickers(body.stickers, engine.stickers),
            screens=None
            if body.screens is None
            else sanitize_screens(body.screens, engine.screens),
            color=body.color, enhance_=body.enhance, motion=body.motion,
            sounds=body.sounds,
        )  # fmt: skip
        if body.render == "none":
            return {"job_id": None, "version": clip.version}
        job = (clips.draft(clip_id, body.full, body.solo) if body.render == "draft"
               else clips.rerender(clip_id))  # fmt: skip
        if body.render == "final":
            _track(engine, [clip], [job])
        return {"job_id": job.id, "duration": round(clip.output_duration_s, 3),
                "version": clip.version}  # fmt: skip

    @r.get("/v1/jobs/recent", dependencies=dependencies)
    def recent_jobs(engine: Engine) -> list[dict[str, Any]]:
        """Background work for the jobs tray: running, queued and just finished (2 min)."""
        since = datetime.now(UTC) - timedelta(minutes=2)
        names: dict[str, str] = {}
        out = []
        jobs = [j for j in engine.queries.recent_jobs(since) if not j.payload.get("draft")]
        titles = engine.queries.clip_titles(
            sorted({str(j.payload["clip_id"]) for j in jobs if j.payload.get("clip_id")})
        )
        for j in jobs:  # editor previews (drafts) show in the editor itself
            if j.project_id not in names:
                try:
                    names[j.project_id] = engine.queries.project(j.project_id).name
                except SphuraError:
                    names[j.project_id] = ""
            cid = j.payload.get("clip_id")
            out.append({
                "id": j.id, "type": j.type, "status": j.status, "stage": j.stage,
                "progress": round(j.progress, 3), "error": j.error,
                "project_id": j.project_id, "project": names[j.project_id],
                "clip_id": cid, "title": titles.get(cid) if cid else None,
                "export_dir": j.payload.get("export_dir"),
            })  # fmt: skip
        return out

    @r.get("/v1/clips/{clip_id}/draft.mp4", dependencies=dependencies)
    def draft_video(clip_id: str, engine: Engine) -> FileResponse:
        path = engine.clips.draft_path(clip_id)
        if not path.is_file():
            raise HTTPException(404, "no preview yet")
        return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})

    @r.get("/v1/clips/{clip_id}/assessment", dependencies=dependencies)
    def assessment(clip_id: str, engine: Engine) -> dict[str, Any]:
        return engine.shortcheck.assess(clip_id)

    @r.get("/v1/clips/{clip_id}/cover.jpg", dependencies=dependencies)
    def cover_frame(clip_id: str, engine: Engine) -> Response:
        return Response(
            engine.shortcheck.cover(clip_id),
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    strip_locks: dict[str, threading.Lock] = {}
    strip_guard = threading.Lock()
    # clip -> when its parts' tiles were last made; a miss a minute later (new parts) re-runs
    strip_done: dict[str, float] = {}

    def warm_strip(engine: LocalEngine, clip_id: str, uri: str) -> None:
        """Every filmstrip tile around the Short's parts in one ffmpeg pass per part (±20 s
        for trimming), instead of one process per tile. Later tiles hit the cache."""
        with strip_guard:
            lock = strip_locks.setdefault(clip_id, threading.Lock())
        if not lock.acquire(timeout=30):
            return  # another request is making them; fall back to a single tile
        try:
            if time.monotonic() - strip_done.get(clip_id, -1e9) < 60:
                return
            clip = engine.queries.clip(clip_id)
            asset = next((a for a in engine.queries.assets(clip.project_id)
                          if a.id == clip.asset_id), None)  # fmt: skip
            dur = asset.media_info.duration_s if asset and asset.media_info else 0.0
            spans: list[list[float]] = []
            for seg in sorted(clip.segments, key=lambda s: s.start_s):
                a, b = max(0.0, seg.start_s - 20), min(dur or seg.end_s + 20, seg.end_s + 20)
                if spans and a <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], b)
                else:
                    spans.append([a, b])
            folder = engine.clips.frame_slot(clip_id, 0.0)[0].parent  # strip_<half>.jpg
            folder.mkdir(parents=True, exist_ok=True)
            for a, b in spans:
                halves = range(math.floor(a * 2), math.ceil(b * 2))
                if all((folder / f"strip_{k}.jpg").is_file() for k in halves):
                    continue
                for at, jpg in strip_frames(engine.toolchain.ffmpeg, uri, a, b):
                    p = folder / f"strip_{round(at * 2)}.jpg"
                    if not p.is_file():
                        tmp = p.with_name(p.name + ".tmp")
                        tmp.write_bytes(jpg)
                        tmp.replace(p)
            strip_done[clip_id] = time.monotonic()
        except Exception as e:  # tiles are a convenience: single-tile fallback below
            log.info("filmstrip pass for %s failed: %s", clip_id, e)
            strip_done[clip_id] = time.monotonic()
        finally:
            lock.release()

    @r.get("/v1/clips/{clip_id}/frame.jpg", dependencies=dependencies)
    def strip_frame(clip_id: str, t: float, engine: Engine, w: int = 160) -> FileResponse:
        w = 640 if w > 160 else 160  # filmstrip, or a bigger frame to frame a part on
        path, uri, at = engine.clips.frame_slot(clip_id, t, w)
        if (
            not path.is_file()
            and w == 160
            and time.monotonic() - strip_done.get(clip_id, -1e9) > 60
        ):
            warm_strip(engine, clip_id, uri)
        if not path.is_file():
            try:
                jpeg = engine.sampler.sample(uri, [at], w)[0]
            except Exception as e:  # e.g. past the end of the recording
                raise HTTPException(404, "no frame there") from e
            path.write_bytes(jpeg)
        return FileResponse(
            path, media_type="image/jpeg", headers={"Cache-Control": "max-age=604800"}
        )

    @r.get("/v1/clips/{clip_id}/graded.jpg", dependencies=dependencies)
    def graded_frame(clip_id: str, t: float, engine: Engine, c: str = "{}") -> Response:
        """A frame of the recording with a colour grade applied by the export's own
        filters: the Colour tab's exact before/after, without rendering the Short."""
        try:
            grade = looks.clean(json.loads(c))
        except ValueError as e:
            raise HTTPException(400, "c must be JSON") from e
        path, uri, at = engine.clips.frame_slot(clip_id, t, 640)
        if not path.is_file():
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(engine.sampler.sample(uri, [at], 640)[0])
            except Exception as e:
                raise HTTPException(404, "no frame there") from e
        vf = ",".join(looks.filters(grade)) or "null"
        res = subprocess.run(
            [engine.toolchain.ffmpeg, "-v", "error", "-i", str(path), "-vf", vf,
             "-frames:v", "1", "-q:v", "3", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
            capture_output=True, timeout=20, check=False,
        )  # fmt: skip
        if res.returncode or not res.stdout:
            raise HTTPException(500, res.stderr.decode(errors="replace")[-300:] or "grade failed")
        return Response(res.stdout, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @r.post("/v1/clips/{clip_id}/assistant", dependencies=dependencies)
    def edit_assistant(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        """Turns a request into timeline edits; the editor applies them as one undo step."""
        engine.clips.get(clip_id)  # 404 for an unknown Short
        raw = body.get("timeline")
        timeline: dict[str, Any] = raw if isinstance(raw, dict) else {}
        return assistant.plan(engine.llm, timeline, str(body.get("request") or ""))

    @r.get("/assist.js", include_in_schema=False)
    def assist_js(request: Request) -> Response:
        return _web_file("assist.js", "text/javascript", request)

    @r.get("/color.js", include_in_schema=False)
    def color_js(request: Request) -> Response:
        return _web_file("color.js", "text/javascript", request)

    @r.get("/v1/clips/{clip_id}/source", dependencies=dependencies)
    def source_video(clip_id: str, engine: Engine) -> FileResponse:
        path = engine.clips.source_path(clip_id)
        if not path.is_file():
            raise HTTPException(404, "the original recording was moved or deleted")
        return FileResponse(path, media_type="video/mp4")

    @r.get("/v1/clips/{clip_id}/video", dependencies=dependencies)
    def video(clip_id: str, engine: Engine) -> FileResponse:
        path = engine.queries.clip_output(clip_id)
        if not path or not Path(path).is_file():
            raise HTTPException(404, "not rendered yet")
        return FileResponse(path, media_type="video/mp4")

    @r.get("/v1/clips/{clip_id}/track/{track_id}", dependencies=dependencies)
    def track_audio(clip_id: str, track_id: str, engine: Engine) -> FileResponse:
        """An imported audio file of this Short, for the editor to play over the end screen."""
        for t in engine.clips.get(clip_id).audio_tracks:
            if t.get("id") == track_id and Path(str(t.get("path") or "")).is_file():
                return FileResponse(str(t["path"]))
        raise HTTPException(404, "that audio file is gone")

    @r.get("/v1/clips/{clip_id}/poster.jpg", dependencies=dependencies)
    def video_poster(clip_id: str, engine: Engine) -> FileResponse:
        """One still of the rendered Short for its card. The cards show this instead of
        preloading every video: each preloading <video> holds one of the browser's 6
        connections to the engine open, which starves the page's own API calls."""
        path = engine.queries.clip_output(clip_id)
        if not path or not Path(path).is_file():
            raise HTTPException(404, "not rendered yet")
        clip = engine.clips.get(clip_id)
        stamp = int(Path(path).stat().st_mtime)
        name = f"poster_{clip_id}_{stamp}.jpg"
        poster = engine.storage.artifact_path(clip.project_id, "thumbs", name)
        if not poster.is_file():
            try:
                jpeg = engine.sampler.sample(str(path), [0.6], 360)[0]
            except Exception as e:
                raise HTTPException(404, "no frame") from e
            poster.parent.mkdir(parents=True, exist_ok=True)
            poster.write_bytes(jpeg)
        return FileResponse(
            poster, media_type="image/jpeg", headers={"Cache-Control": "max-age=604800"}
        )

    @r.get("/v1/clips/{clip_id}/screens", dependencies=dependencies)
    def screens_list(clip_id: str, engine: Engine) -> dict[str, Any]:
        return {"items": engine.screens.library(clip_id)}

    @r.post("/v1/clips/{clip_id}/screens/generate", dependencies=dependencies)
    def screens_generate(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        kind = str(body.get("kind") or "start")
        return {"items": engine.screens.generate(clip_id, kind, int(body.get("n") or 4))}

    @r.put("/v1/screens/{screen_id}", dependencies=dependencies)
    def screens_update(screen_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        view = engine.screens.update(screen_id, body)
        engine.clips.sync_screen(engine.screens.get(screen_id))  # Shorts using it follow
        return view

    @r.get("/v1/screens/{screen_id}/{what}", dependencies=dependencies)
    def screens_file(screen_id: str, what: str, engine: Engine) -> FileResponse:
        if what not in ("video", "thumb"):
            raise HTTPException(404, "not found")
        return FileResponse(
            engine.screens.path(screen_id, what), headers={"cache-control": "max-age=3600"}
        )

    @r.post("/v1/clips/{clip_id}/screens/clip/choose", dependencies=dependencies)
    def screens_choose_clip(clip_id: str, engine: Engine) -> dict[str, Any]:
        """Opens the picker for one of your own videos; returns its name and length."""
        start = Path.home() / "Videos"
        path = _pick(
            "askopenfilename(initialdir=sys.argv[1], title='Choose a video clip', "
            "filetypes=[('Videos', '*.mp4 *.mov *.mkv *.webm *.avi *.m4v'), ('All files', '*.*')])",
            str(start if start.is_dir() else Path.home()),
        )
        if not path:
            return {"path": None}
        try:
            return engine.screens.probe_clip(path)
        except SphuraError as e:
            raise HTTPException(400, str(e)) from e

    @r.post("/v1/clips/{clip_id}/screens/clip", dependencies=dependencies)
    def screens_add_clip(clip_id: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        """Your own video, the part between start_s and end_s, as the start or end screen."""
        try:
            return engine.screens.add_clip(
                clip_id,
                str(body.get("kind") or "end"),
                str(body.get("path") or ""),
                float(body.get("start_s") or 0.0),
                float(body.get("end_s") or 0.0),
            )
        except SphuraError as e:
            raise HTTPException(400, str(e)) from e

    @r.delete("/v1/screens/{screen_id}", dependencies=dependencies)
    def screens_remove(screen_id: str, engine: Engine) -> dict[str, Any]:
        engine.screens.remove(screen_id)
        return {"ok": True}

    @r.get("/v1/stickers/library", dependencies=dependencies)
    def sticker_library(engine: Engine) -> dict[str, Any]:
        return {"items": engine.stickers.library()}

    @r.get("/v1/stickers/browse", dependencies=dependencies)
    def sticker_browse(engine: Engine, source: str, q: str = "", page: int = 0) -> dict[str, Any]:
        return engine.stickers.browse(source, q, page)

    @r.post("/v1/stickers/import", dependencies=dependencies)
    def sticker_import(body: StickerImport, engine: Engine) -> dict[str, Any]:
        return engine.stickers.import_url(body.url, body.name, body.group)

    @r.post("/v1/stickers/upload", dependencies=dependencies)
    async def sticker_upload(
        request: Request, engine: Engine, name: str = "sticker"
    ) -> dict[str, Any]:
        return engine.stickers.upload(name, await request.body())

    @r.get("/v1/stickers/{sticker_id}/file", dependencies=dependencies)
    def sticker_file(sticker_id: str, engine: Engine) -> FileResponse:
        return FileResponse(
            engine.stickers.path(sticker_id), headers={"cache-control": "max-age=86400"}
        )

    @r.delete("/v1/stickers/{sticker_id}", dependencies=dependencies)
    def sticker_remove(sticker_id: str, engine: Engine) -> dict[str, bool]:
        engine.stickers.remove(sticker_id)
        return {"ok": True}

    @r.delete("/v1/clips/{clip_id}", dependencies=dependencies)
    def delete_clip(clip_id: str, engine: Engine) -> dict[str, bool]:
        engine.clips.delete(clip_id)
        return {"ok": True}

    @r.post("/v1/clips/{clip_id}/reveal", dependencies=dependencies)
    def reveal(clip_id: str, engine: Engine) -> dict[str, bool]:
        path = engine.queries.clip_output(clip_id)
        if not path or not Path(path).is_file():
            raise HTTPException(404, "not rendered yet")
        _reveal(Path(path))
        return {"ok": True}

    @r.post("/v1/open-folder", dependencies=dependencies)
    def open_folder(body: dict[str, str], engine: Engine) -> dict[str, bool]:
        folder = Path(body.get("path", ""))
        allowed = [(Path.home() / "Videos" / "SPHURA").resolve(),
                   Path(engine.downloads.settings().folder).resolve()]  # fmt: skip
        if not any(folder.resolve().is_relative_to(a) for a in allowed) or not folder.is_dir():
            raise HTTPException(400, "can only open SPHURA output folders")
        _reveal(folder)
        return {"ok": True}

    # ---------- AI highlight reels ----------

    @r.get("/v1/projects/{project_id}/boss-reels", dependencies=dependencies)
    def boss_reels(project_id: str, engine: Engine) -> list[dict[str, Any]]:
        return engine.reels.boss_reels(project_id)

    @r.post("/v1/projects/{project_id}/boss-reels", dependencies=dependencies)
    def new_boss_reel(project_id: str, engine: Engine) -> dict[str, Any]:
        return engine.reels.create_boss(project_id)

    @r.get("/v1/reels", dependencies=dependencies)
    def reels(engine: Engine) -> list[dict[str, Any]]:
        return engine.reels.all()

    @r.post("/v1/reels", dependencies=dependencies)
    def new_reel(body: ReelNew, engine: Engine) -> dict[str, Any]:
        return engine.reels.create(body.name)

    @r.get("/v1/reels/hidden-projects", dependencies=dependencies)
    def reel_projects(engine: Engine) -> list[str]:
        return engine.reels.hidden_projects()

    @r.get("/v1/lore", dependencies=dependencies)
    def lore_overview(engine: Engine) -> dict[str, Any]:
        return engine.lore.overview()

    @r.get("/v1/lore/library", dependencies=dependencies)
    def lore_library(engine: Engine) -> list[dict[str, Any]]:
        return engine.lore.library()

    @r.post("/v1/lore/index", dependencies=dependencies)
    def lore_index(body: LoreIndexRequest, engine: Engine) -> list[dict[str, Any]]:
        return engine.lore.index(body.keys)

    @r.post("/v1/lore/index/cancel", dependencies=dependencies)
    def lore_cancel(body: LoreCancel, engine: Engine) -> dict[str, bool]:
        engine.lore.cancel(body.project_id)
        return {"ok": True}

    @r.post("/v1/lore/games", dependencies=dependencies)
    def lore_game_new(body: LoreGameNew, engine: Engine) -> dict[str, Any]:
        return engine.lore.add_game(body.name, body.wiki)

    @r.post("/v1/lore/assign", dependencies=dependencies)
    def lore_assign(body: LoreAssign, engine: Engine) -> dict[str, Any]:
        return engine.lore.assign(body.key, body.game)

    @r.get("/v1/lore/videos/{asset_id}/scenes", dependencies=dependencies)
    def lore_scenes(asset_id: str, engine: Engine) -> list[dict[str, Any]]:
        return engine.lore.scenes(asset_id)

    @r.get("/v1/lore/videos/{asset_id}/source", dependencies=dependencies)
    def lore_source(asset_id: str, engine: Engine) -> FileResponse:
        return FileResponse(engine.lore.source(asset_id), media_type="video/mp4")

    @r.get("/v1/lore/frame.jpg", dependencies=dependencies)
    def lore_frame(asset: str, t: float, engine: Engine) -> FileResponse:
        try:
            path = engine.lore.frame(asset, round(t, 1))
        except SphuraError:
            raise
        except Exception as e:  # past the end of the recording, unreadable file
            raise HTTPException(404, "no frame there") from e
        return FileResponse(
            path, media_type="image/jpeg", headers={"Cache-Control": "max-age=604800"}
        )

    @r.get("/v1/lore/{game}/ideas", dependencies=dependencies)
    def lore_ideas(game: str, engine: Engine) -> dict[str, Any]:
        return engine.lore.ideas(game)

    @r.post("/v1/lore/{game}/discover", dependencies=dependencies)
    def lore_discover(game: str, body: LoreDiscover, engine: Engine) -> dict[str, Any]:
        return engine.lore.discover(game, body.asset_ids)

    @r.get("/v1/lore/styles", dependencies=dependencies)
    def lore_styles() -> list[dict[str, str]]:
        from sphura.pipeline.lore_script import STYLES

        return [{"id": k, "label": v[0], "how": v[1], "voice": v[2]} for k, v in STYLES.items()]

    @r.get("/v1/lore/{game}/scripts", dependencies=dependencies)
    def lore_scripts(game: str, engine: Engine) -> list[dict[str, Any]]:
        return engine.lore_scripts.list(game)

    @r.post("/v1/lore/{game}/scripts", dependencies=dependencies)
    def lore_script_new(game: str, body: LoreScriptNew, engine: Engine) -> dict[str, Any]:
        return engine.lore_scripts.create(game, body.idea_id, body.style, body.minutes)

    @r.get("/v1/lore/scripts/{sid}", dependencies=dependencies)
    def lore_script(sid: str, engine: Engine) -> dict[str, Any]:
        return engine.lore_scripts.get(sid)

    @r.patch("/v1/lore/scripts/{sid}", dependencies=dependencies)
    def lore_script_edit(sid: str, body: LoreScriptPatch, engine: Engine) -> dict[str, Any]:
        if body.style:
            return engine.lore_scripts.restyle(sid, body.style)
        return engine.lore_scripts.update(sid, body.model_dump(exclude_none=True))

    @r.delete("/v1/lore/scripts/{sid}", dependencies=dependencies)
    def lore_script_delete(sid: str, engine: Engine) -> dict[str, bool]:
        engine.lore_scripts.delete(sid)
        return {"ok": True}

    @r.post("/v1/lore/scripts/{sid}/check", dependencies=dependencies)
    def lore_script_check(sid: str, engine: Engine) -> dict[str, Any]:
        return engine.lore_scripts.recheck(sid)

    @r.post("/v1/lore/scripts/{sid}/approve", dependencies=dependencies)
    def lore_script_approve(sid: str, engine: Engine) -> dict[str, Any]:
        return engine.lore_scripts.approve(sid)

    @r.post("/v1/lore/scripts/{sid}/short", dependencies=dependencies)
    def lore_short(sid: str, body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.lore_scripts.make_short(sid, str(body.get("voice") or ""))

    @r.post("/v1/lore/scripts/{sid}/lines/{line_id}/rewrite", dependencies=dependencies)
    def lore_line_rewrite(
        sid: str, line_id: str, body: LoreLineRewrite, engine: Engine
    ) -> dict[str, Any]:
        return engine.lore_scripts.rewrite_line(sid, line_id, body.hint)

    @r.get("/v1/lore/{game}/sources", dependencies=dependencies)
    def lore_sources(game: str, engine: Engine) -> dict[str, Any]:
        return engine.lore.sources(game)

    @r.get("/v1/viral", dependencies=dependencies)
    def viral_overview(engine: Engine) -> dict[str, Any]:
        return engine.viral.overview()

    @r.post("/v1/viral/files", dependencies=dependencies)
    def viral_add_files(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        paths = [str(p) for p in body.get("paths") or []]
        return engine.viral.add_files(paths, str(body.get("game") or ""))

    @r.post("/v1/viral/choose", dependencies=dependencies)
    def viral_choose() -> dict[str, list[str]]:
        videos = Path.home() / "Videos"
        return {"paths": _pick_many(str(videos if videos.is_dir() else Path.home()))}

    @r.post("/v1/viral/links", dependencies=dependencies)
    def viral_add_links(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        urls = [u for u in str(body.get("urls") or "").split() if u]
        return engine.viral.add_links(urls, str(body.get("game") or ""))

    @r.post("/v1/viral/{ref_id}/retry", dependencies=dependencies)
    def viral_retry(ref_id: str, engine: Engine) -> dict[str, bool]:
        engine.viral.retry(ref_id)
        return {"ok": True}

    @r.delete("/v1/viral/{ref_id}", dependencies=dependencies)
    def viral_remove(ref_id: str, engine: Engine) -> dict[str, bool]:
        engine.viral.remove(ref_id)
        return {"ok": True}

    @r.get("/v1/research", dependencies=dependencies)
    def research_overview(engine: Engine) -> dict[str, Any]:
        return engine.research.overview()

    @r.get("/v1/research/status", dependencies=dependencies)
    def research_status(engine: Engine) -> dict[str, Any]:
        return engine.research.status()

    @r.put("/v1/research/key", dependencies=dependencies)
    def research_key(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.research.set_key(str(body.get("key") or ""))

    @r.post("/v1/research/refresh", dependencies=dependencies)
    def research_refresh(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.research.refresh(body.get("games") or None)

    @r.get("/v1/research/videos", dependencies=dependencies)
    def research_videos(
        engine: Engine, game: str, category: str | None = None
    ) -> list[dict[str, Any]]:
        return engine.research.videos(game, category)

    @r.get("/v1/research/videos/{video_id}/history", dependencies=dependencies)
    def research_history(video_id: str, engine: Engine) -> list[dict[str, Any]]:
        return engine.research.history(video_id)

    @r.get("/v1/reels/branding", dependencies=dependencies)
    def reel_branding(engine: Engine) -> dict[str, str]:
        return engine.reels.branding()

    @r.put("/v1/reels/branding", dependencies=dependencies)
    def set_reel_branding(body: dict[str, Any], engine: Engine) -> dict[str, str]:
        return engine.reels.set_branding(body)

    @r.post("/v1/reels/branding/choose", dependencies=dependencies)
    def choose_branding_file(kind: str) -> dict[str, Any]:
        if kind == "logo":
            types = "[('Images', '*.png *.jpg *.jpeg *.webp'), ('All files', '*.*')]"
        else:
            types = "[('Videos', '*.mp4 *.mov *.mkv *.webm *.avi'), ('All files', '*.*')]"
        dialog = (
            f"askopenfilename(initialdir=sys.argv[1], title='Choose a file', filetypes={types})"
        )
        return {"path": _pick(dialog, str(Path.home()))}

    @r.get("/v1/reels/{reel_id}", dependencies=dependencies)
    def reel(reel_id: str, engine: Engine) -> dict[str, Any]:
        return engine.reels.get(reel_id)

    @r.patch("/v1/reels/{reel_id}", dependencies=dependencies)
    def update_reel(reel_id: str, body: ReelPatch, engine: Engine) -> dict[str, Any]:
        return engine.reels.update(reel_id, body.model_dump(exclude_none=True))

    @r.delete("/v1/reels/{reel_id}", dependencies=dependencies)
    def delete_reel(reel_id: str, engine: Engine) -> dict[str, bool]:
        engine.reels.delete(reel_id)
        return {"ok": True}

    @r.post("/v1/reels/{reel_id}/sources", dependencies=dependencies)
    def add_reel_paths(reel_id: str, body: ReelPaths, engine: Engine) -> dict[str, Any]:
        return engine.reels.add_paths(reel_id, [p.strip().strip('"') for p in body.paths])

    @r.post("/v1/reels/{reel_id}/choose-files", dependencies=dependencies)
    def choose_reel_files(reel_id: str, engine: Engine) -> dict[str, Any]:
        videos = Path.home() / "Videos"
        paths = _pick_many(str(videos if videos.is_dir() else Path.home()))
        return engine.reels.add_paths(reel_id, paths) if paths else engine.reels.get(reel_id)

    @r.post("/v1/reels/{reel_id}/upload", dependencies=dependencies)
    async def upload_reel_file(
        reel_id: str, name: str, request: Request, engine: Engine
    ) -> dict[str, Any]:
        """Raw file body, streamed to disk (recordings can be several GB)."""
        dest = engine.reels.upload_target(reel_id, name)
        tmp = dest.with_name(dest.name + ".part")
        try:
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    f.write(chunk)
            tmp.replace(dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return engine.reels.add_paths(reel_id, [str(dest)], uploaded=True)

    @r.delete("/v1/reels/{reel_id}/sources/{source_id}", dependencies=dependencies)
    def remove_reel_source(reel_id: str, source_id: str, engine: Engine) -> dict[str, Any]:
        return engine.reels.remove_source(reel_id, source_id)

    @r.post("/v1/reels/{reel_id}/sources/{source_id}/move", dependencies=dependencies)
    def move_reel_source(
        reel_id: str, source_id: str, body: ReelMove, engine: Engine
    ) -> dict[str, Any]:
        return engine.reels.move_source(reel_id, source_id, body.index)

    @r.get("/v1/reels/{reel_id}/sources/{source_id}/video", dependencies=dependencies)
    def reel_source_video(reel_id: str, source_id: str, engine: Engine) -> FileResponse:
        return FileResponse(engine.reels.source_file(reel_id, source_id), media_type="video/mp4")

    @r.get("/v1/reels/{reel_id}/moments/{moment_id}/thumb.jpg", dependencies=dependencies)
    def reel_moment_thumb(reel_id: str, moment_id: str, engine: Engine) -> FileResponse:
        path = engine.reels.moment_thumb(reel_id, moment_id)
        return FileResponse(
            path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"}
        )

    @r.post("/v1/reels/{reel_id}/analyse", dependencies=dependencies)
    def analyse_reel(reel_id: str, engine: Engine) -> dict[str, Any]:
        return engine.reels.analyse(reel_id)

    @r.post("/v1/reels/{reel_id}/cancel", dependencies=dependencies)
    def cancel_reel(reel_id: str, engine: Engine) -> dict[str, Any]:
        return engine.reels.cancel(reel_id)

    @r.post("/v1/reels/{reel_id}/regenerate", dependencies=dependencies)
    def regenerate_reel(reel_id: str, engine: Engine) -> dict[str, Any]:
        return engine.reels.regenerate(reel_id)

    @r.post("/v1/reels/{reel_id}/clip", dependencies=dependencies)
    def reel_to_clip(reel_id: str, engine: Engine) -> dict[str, str]:
        return {"clip_id": engine.reels.to_clip(reel_id)}

    @r.post("/v1/reels/{reel_id}/generate", dependencies=dependencies)
    def generate_reel(reel_id: str, engine: Engine) -> dict[str, Any]:
        return engine.reels.generate(reel_id)

    @r.get("/v1/reels/{reel_id}/output.mp4", dependencies=dependencies)
    def reel_output(reel_id: str, engine: Engine) -> FileResponse:
        out = engine.reels.get(reel_id).get("output") or {}
        if not out.get("path") or not Path(out["path"]).is_file():
            raise HTTPException(404, "the reel hasn't been made yet, or the file was moved")
        return FileResponse(
            out["path"], media_type="video/mp4", headers={"Cache-Control": "no-store"}
        )

    @r.get("/v1/reels/{reel_id}/thumbnail.jpg", dependencies=dependencies)
    def reel_thumbnail(reel_id: str, engine: Engine) -> FileResponse:
        out = engine.reels.get(reel_id).get("output") or {}
        if not out.get("thumbnail") or not Path(out["thumbnail"]).is_file():
            raise HTTPException(404, "no thumbnail")
        return FileResponse(
            out["thumbnail"], media_type="image/jpeg", headers={"Cache-Control": "no-store"}
        )

    @r.post("/v1/reels/{reel_id}/reveal", dependencies=dependencies)
    def reveal_reel(reel_id: str, engine: Engine) -> dict[str, bool]:
        out = engine.reels.get(reel_id).get("output") or {}
        if not out.get("path"):
            raise HTTPException(404, "the reel hasn't been made yet")
        _reveal(Path(out["path"]))
        return {"ok": True}

    @r.get("/publish.js", include_in_schema=False)
    def publish_js(request: Request) -> Response:
        return _web_file("publish.js", "text/javascript", request)

    @r.get("/v1/automake", dependencies=dependencies)
    def automake_get(engine: Engine) -> dict[str, Any]:
        return engine.automake.settings()

    @r.put("/v1/automake", dependencies=dependencies)
    def automake_put(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        return engine.automake.save(bool(body.get("enabled")), int(body.get("count") or 3))

    @r.get("/v1/youtube/status", dependencies=dependencies)
    def youtube_status(engine: Engine) -> dict[str, Any]:
        return engine.publish.status()

    @r.post("/v1/youtube/client", dependencies=dependencies)
    async def youtube_client(request: Request, engine: Engine) -> dict[str, Any]:
        data = await request.body()
        if len(data) > 100_000:
            raise HTTPException(413, "that file is too big to be an OAuth client")
        return engine.publish.set_client(data.decode("utf-8", "replace"))

    @r.get("/v1/youtube/connect", dependencies=dependencies)
    def youtube_connect(request: Request, engine: Engine) -> dict[str, str]:
        # Google's desktop flow sends the browser back to this machine's loopback address
        port = request.url.port or 80
        return {"url": engine.publish.connect(f"http://127.0.0.1:{port}/v1/youtube/callback")}

    @r.get("/v1/youtube/callback", dependencies=dependencies, include_in_schema=False)
    def youtube_callback(
        engine: Engine, state: str = "", code: str | None = None, error: str | None = None
    ) -> HTMLResponse:
        try:
            st = engine.publish.callback(state, code, error)
        except SphuraError as e:
            return HTMLResponse(_page("Not connected", html_escape(str(e))), status_code=400)
        ch = html_escape(str((st.get("channel") or {}).get("title", "your channel")))
        return HTMLResponse(
            _page(
                f"Connected to {ch}",
                "You can close this tab and go back to "
                "SPHURA.<script>setTimeout(()=>window.close(),1500)</script>",
            )
        )

    @r.post("/v1/youtube/disconnect", dependencies=dependencies)
    def youtube_disconnect(engine: Engine) -> dict[str, Any]:
        return engine.publish.disconnect()

    @r.get("/v1/youtube/options", dependencies=dependencies)
    def youtube_options(engine: Engine, refresh: bool = False) -> dict[str, Any]:
        return engine.publish.options(refresh)

    @r.get("/v1/youtube/videos", dependencies=dependencies)
    def youtube_videos(engine: Engine, page: str = "", refresh: bool = False) -> dict[str, Any]:
        """Your channel's videos, marked with what SPHURA already has of each."""
        data = engine.publish.my_videos(page, refresh)
        mine = {d["video_id"]: d for d in engine.downloads.items()}
        sent = engine.publish.published_ids()
        for v in data["items"]:
            d = mine.get(v["id"])
            v["download"] = {k: d.get(k) for k in ("id", "status", "project_id")} if d else None
            v["by_sphura"] = v["id"] in sent
        return {**data, "tools_ready": engine.downloads.tools_ready()}

    @r.get("/v1/publish/prepare", dependencies=dependencies)
    def publish_prepare(kind: str, id: str, engine: Engine) -> dict[str, Any]:
        return engine.publish.prepare(kind, id)

    @r.post("/v1/publish/suggest", dependencies=dependencies)
    def publish_suggest(body: PublishSource, engine: Engine) -> dict[str, Any]:
        return engine.publish.suggest(body.kind, body.source_id)

    @r.post("/v1/publish/thumbnail", dependencies=dependencies)
    async def publish_thumb_upload(request: Request, engine: Engine) -> dict[str, str]:
        if int(request.headers.get("content-length") or 0) > 50 * 1024**2:
            raise HTTPException(413, "thumbnails can be up to 50 MB")
        return engine.publish.save_thumb(await request.body())

    @r.get("/v1/publish/thumb", dependencies=dependencies)
    def publish_thumb(kind: str, id: str, tid: str, engine: Engine) -> FileResponse:
        return FileResponse(engine.publish.thumb_path(kind, id, tid),
                            headers={"Cache-Control": "no-store"})  # fmt: skip

    @r.get("/v1/publish", dependencies=dependencies)
    def publish_history(engine: Engine) -> list[dict[str, Any]]:
        return engine.publish.history()

    @r.post("/v1/publish", dependencies=dependencies)
    def publish_start(body: PublishRequest, engine: Engine) -> dict[str, Any]:
        return engine.publish.publish(body.model_dump())

    @r.post("/v1/publish/stats", dependencies=dependencies)
    def publish_stats(engine: Engine) -> list[dict[str, Any]]:
        return engine.publish.refresh_stats()

    @r.get("/v1/analytics", dependencies=dependencies)
    def analytics_report(engine: Engine) -> dict[str, Any]:
        return engine.analytics.report()

    @r.post("/v1/analytics/enable", dependencies=dependencies)
    def analytics_enable(body: dict[str, Any], engine: Engine) -> dict[str, Any]:
        engine.publish.set_analytics(bool(body.get("enabled")))
        return engine.analytics.status()

    @r.post("/v1/analytics/refresh", dependencies=dependencies)
    def analytics_refresh(engine: Engine) -> dict[str, int]:
        return engine.analytics.poll(force=True)

    @r.post("/v1/publish/{pid}/cancel", dependencies=dependencies)
    def publish_cancel(pid: str, engine: Engine) -> dict[str, Any]:
        return engine.publish.cancel(pid)

    @r.post("/v1/publish/{pid}/retry", dependencies=dependencies)
    def publish_retry(pid: str, engine: Engine) -> dict[str, Any]:
        return engine.publish.retry(pid)

    @r.get("/v1/publish/{pid}/thumbnail", dependencies=dependencies)
    def publish_item_thumb(pid: str, engine: Engine) -> FileResponse:
        p = next((x for x in engine.publish.history() if x["id"] == pid), None)
        if not p or not p.get("thumbnail") or not Path(p["thumbnail"]).is_file():
            raise HTTPException(404, "no thumbnail")
        return FileResponse(p["thumbnail"], headers={"Cache-Control": "max-age=3600"})

    return r


def _length(v: float | None) -> float | None:
    if v is None:
        return None
    if not 5 <= v <= 180:
        raise HTTPException(400, "Short length must be between 5 and 180 seconds")
    return float(v)


def _report_later(engine: Any, clip_id: str) -> None:
    """The quality report needs the new audio and speech recognition: build it off-request."""

    def run() -> None:
        try:
            engine.voice_qa.clip_report(clip_id, refresh=True)
        except Exception:
            log.warning("voice-over report for %s failed", clip_id, exc_info=True)

    threading.Thread(target=run, daemon=True, name=f"voice-report-{clip_id[:8]}").start()


def _voice_args(body: dict[str, Any]) -> tuple[Any, ...]:
    """(game, direction, overrides, respell) from a preview request."""
    game = str(body.get("game") or "") or None
    direction = body.get("direction") if isinstance(body.get("direction"), dict) else None
    keys = ("personality", "speed", "intensity", "pauses", "emotion", "pronunciation", "optimize",
            "take")  # fmt: skip
    overrides = {k: body[k] for k in keys if body.get(k) is not None} or None
    respell = body.get("respell") if isinstance(body.get("respell"), dict) else None
    return game, direction, overrides, respell


def _youtube_url(url: str) -> str:
    u = url.strip()
    if not re.match(r"^https?://([\w-]+\.)?(youtube\.com|youtu\.be)/", u, re.IGNORECASE):
        raise HTTPException(400, "paste a youtube.com or youtu.be link")
    return u


def _music_info(clip: Any) -> dict[str, Any]:
    m = next((e for e in clip.effects if e["type"] == "music"), None)
    choice = (clip.publish.get("music") or {}).get("choice", "none")
    ai = clip.publish.get("music_ai") or None
    if ai:
        ai = {
            "path": ai["path"],
            "name": Path(ai["path"]).stem,
            "reason": ai.get("reason", ""),
            "fits_well": ai.get("fits_well", True),
            "search": ai.get("search", ""),
            "alternatives": [{"path": p, "name": Path(p).stem} for p in ai.get("alternatives", [])],
        }
    info = {"choice": choice, "ai": ai, "name": None, "gain_db": None, "credit": "", "score": None}
    if m is not None:
        info.update(name=Path(m["path"]).stem, gain_db=m.get("gain_db"), credit=m.get("credit", ""))
        if m.get("generated"):
            g = m["generated"]
            info.update(
                name="SPHURA score",
                score={
                    "mood": g.get("mood"),
                    "label": g.get("label"),
                    "bpm": g.get("bpm"),
                    "ai": bool(g.get("ai")),
                    "prompt": g.get("prompt"),
                },
            )
    return info


def _overlay_text(clip: Any) -> str:
    return str(clip.overlays[0].text) if clip.overlays else ""


def _choose_folder(start: str) -> str | None:
    return _pick("askdirectory(initialdir=sys.argv[1], title='Choose download folder')", start)


def _choose_video(start: str) -> str | None:
    return _pick(
        "askopenfilename(initialdir=sys.argv[1], title='Choose a recording', filetypes=["
        "('Videos', '*.mp4 *.mkv *.mov *.webm *.avi *.flv *.ts *.m4v'), ('All files', '*.*')])",
        start,
    )


def _cover_media(cover: dict[str, Any] | None, engine: Engine) -> dict[str, Any] | None:
    """The banner's own image or GIF: the library id becomes the file the export reads."""
    if not cover or not cover.get("media"):
        return cover
    try:
        return {**cover, "path": str(engine.stickers.path(str(cover["media"])))}
    except NotFoundError:
        return {**cover, "media": "", "path": "", "mode": "live"}


def _pick(dialog: str, start: str) -> str | None:
    """Native file/folder picker in a child process (Tk must own its own main thread)."""
    code = (
        "import sys, tkinter as tk; from tkinter import filedialog\n"
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
        f"print(filedialog.{dialog})"
    )
    try:
        out = subprocess.run([sys.executable, "-c", code, start], capture_output=True,
                             text=True, timeout=600)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HTTPException(500, "couldn't open the picker; type the path instead") from e
    if out.returncode != 0:
        raise HTTPException(500, "couldn't open the picker; type the path instead")
    return str(Path(out.stdout.strip())) if out.stdout.strip() else None


def _pick_many(start: str) -> list[str]:
    """Native multi-file picker for videos (child process, like _pick)."""
    code = (
        "import sys, json, tkinter as tk; from tkinter import filedialog\n"
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
        "print(json.dumps(list(filedialog.askopenfilenames(initialdir=sys.argv[1], "
        "title='Choose videos for the highlight reel', filetypes=[('Videos', "
        "'*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.ts *.flv'), ('All files', '*.*')]))))"
    )
    try:
        out = subprocess.run([sys.executable, "-c", code, start], capture_output=True,
                             text=True, timeout=600)  # fmt: skip
        return [str(Path(p)) for p in json.loads(out.stdout.strip() or "[]")]
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        raise HTTPException(500, "couldn't open the picker; drop the files in instead") from e


def _reveal(path: Path) -> None:
    if sys.platform == "win32":
        if path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(path)  # type: ignore[attr-defined]
        folder = path.parent if path.is_file() else path
        threading.Thread(target=_raise_explorer, args=(folder,), daemon=True).start()
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R" if path.is_file() else "", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent if path.is_file() else path)])


def _raise_explorer(folder: Path, wait_s: float = 4.0) -> None:
    """Windows opens Explorer behind the browser (SPHURA runs in the background), so find
    that window and bring it to the front. A tap of Alt lifts Windows' focus-stealing lock."""
    import ctypes
    import time
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    names = {folder.name.lower(), str(folder).lower().rstrip("\\")}
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]

    def find() -> int | None:
        found: list[int] = []

        def check(hwnd: int, _: int) -> bool:
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            if cls.value in ("CabinetWClass", "ExploreWClass") and user32.IsWindowVisible(hwnd):
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                if title.value.lower().rstrip("\\") in names:
                    found.append(hwnd)
                    return False
            return True

        user32.EnumWindows(enum_proc(check), 0)
        return found[0] if found else None

    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        hwnd = find()
        if hwnd:
            try:
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.keybd_event(0x12, 0, 0, 0)  # Alt down/up
                user32.keybd_event(0x12, 0, 2, 0)
                user32.SetForegroundWindow(hwnd)
                user32.BringWindowToTop(hwnd)
            except Exception:
                log.debug("couldn't bring Explorer to the front", exc_info=True)
            return
        time.sleep(0.15)


def _title(c: Any) -> str:
    return str(c.judgement.title) if c.judgement else ""


def _top_titles(engine: Any, game: str, n: int = 15) -> str:
    """Titles of the most-viewed researched Shorts of this game, as examples for ours."""
    try:
        vids = engine.research.videos(game) if game else []
    except Exception:
        return ""
    top = sorted(vids, key=lambda v: -(v.get("metrics") or {}).get("views", 0))[:n]
    if not top:
        return ""
    return "Titles of the most-viewed Shorts of this game (match their voice, not words):\n" + (
        "\n".join(f"- {v['title']}" for v in top)
    )


def _research(engine: Any, game: str) -> tuple[list[dict[str, Any]], set[str]]:
    """Researched Shorts of the game, and the words in titles trending right now."""
    try:
        vids = engine.research.videos(game) if game else []
    except Exception:
        return [], set()
    hot = {w.lower() for v in vids if "trending" in (v.get("categories") or [])
           for w in re.findall(r"[A-Za-z]{4,}", v.get("title", ""))}  # fmt: skip
    return vids, hot


RESEARCH_MAX_AGE_DAYS = 3  # what's trending moves fast; a refresh costs ~2K of 10K daily units


def _keep_fresh(engine: Any, status: dict[str, Any]) -> bool:
    """Starts a background research refresh when the data is a few days old; True while one runs."""
    last = status.get("last_updated")
    if status.get("running"):
        return True
    if not (status.get("key") or {}).get("set"):
        return False
    try:
        age = (datetime.now(UTC) - datetime.fromisoformat(str(last))).days if last else 99
        if age >= RESEARCH_MAX_AGE_DAYS:
            engine.research.refresh()
            return True
    except Exception:  # never block planning on research
        log.warning("couldn't refresh the Shorts research", exc_info=True)
    return False
