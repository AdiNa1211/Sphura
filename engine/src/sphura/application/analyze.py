from __future__ import annotations

import contextlib
import shutil
import time
from collections.abc import Callable
from itertools import pairwise
from typing import Any

from sphura.domain.errors import InvalidMediaError, NotFoundError
from sphura.domain.models import Job, JobStatus, JobType, MediaAsset
from sphura.infrastructure.queue.local_queue import ANALYZE_LANE, LLM_LANE
from sphura.pipeline.candidates import detect_candidates, max_story
from sphura.pipeline.compare import CompareStage
from sphura.pipeline.judge import JudgeStage
from sphura.pipeline.manifest import StageManifest
from sphura.pipeline.signals import SignalsStage, VisualDecode, top_peaks
from sphura.pipeline.stages import ExtractAudioStage, StageProgress, TranscribeStage
from sphura.pipeline.story_windows import StoryHints, combine, story_windows, topic_of
from sphura.pipeline.tracks import choose_mix_track, choose_voice_track
from sphura.ports.queue import JobContext, JobQueue
from sphura.ports.repositories import (
    CandidateRepository,
    JobRepository,
    MediaAssetRepository,
    ProjectRepository,
)
from sphura.ports.storage import StorageProvider

# Share of overall job progress per stage (rough relative cost)
_WEIGHTS = {
    "extract_audio": 0.03,
    "transcribe": 0.22,
    "signals": 0.30,
    "judge": 0.30,
    "compare": 0.15,
}


class AnalysisService:
    def __init__(
        self,
        projects: ProjectRepository,
        assets: MediaAssetRepository,
        jobs: JobRepository,
        queue: JobQueue,
        storage: StorageProvider | None = None,
    ) -> None:
        self._projects = projects
        self._assets = assets
        self._jobs = jobs
        self._queue = queue
        self._storage = storage

    def start(self, project_id: str, language: str | None = None, restart: bool = False) -> Job:
        if self._projects.get(project_id) is None:
            raise NotFoundError(f"project {project_id} not found")
        for j in self._jobs.list_for_project(project_id):
            if j.type == JobType.ANALYZE and j.status in (JobStatus.QUEUED, JobStatus.RUNNING):
                return j  # already in progress
        if restart and self._storage is not None:
            self._wipe(project_id)
        asset = _primary_asset(self._assets, project_id)
        return self._queue.enqueue(
            Job(
                type=JobType.ANALYZE,
                project_id=project_id,
                payload={"asset_id": asset.id, "language": language},
            )
        )

    def _wipe(self, project_id: str) -> None:
        """Drop cached stage results so the next run starts from scratch (keeps game.json)."""
        assert self._storage is not None
        d = self._storage.project_dir(project_id) / "analysis"
        for p in d.iterdir():
            if p.name in _RESTART_FILES:
                p.unlink(missing_ok=True)
            elif p.is_dir() and p.name.startswith("visual_"):
                shutil.rmtree(p, ignore_errors=True)


_RESTART_FILES = {
    "manifest.json",
    "judgements.jsonl",
    "comparisons.jsonl",
    "signals.npz",
    "transcript.json",
    "transcript.chunks.jsonl",
}


def _primary_asset(assets: MediaAssetRepository, project_id: str) -> MediaAsset:
    found = assets.list_for_project(project_id)
    if not found:
        raise NotFoundError(f"project {project_id} has no video")
    return found[0]


class AnalyzeHandler:
    """Runs the analysis stages in order. Finished stages are skipped on re-runs/resumes."""

    def __init__(
        self,
        assets: MediaAssetRepository,
        storage: StorageProvider,
        extract: ExtractAudioStage,
        transcribe: TranscribeStage,
        signals: SignalsStage,
        judge: JudgeStage,
        compare: CompareStage,
        candidates: CandidateRepository,
        hints: Callable[[MediaAsset], StoryHints] | None = None,
    ) -> None:
        self._hints = hints  # title, cast and indexed cutscenes for story moments
        self.after: Callable[[str], None] | None = None  # e.g. auto-make, set by the container
        self._assets = assets
        self._storage = storage
        self._extract = extract
        self._transcribe = transcribe
        self._signals = signals
        self._judge = judge
        self._compare = compare
        self._candidates = candidates

    def __call__(self, ctx: JobContext) -> dict[str, Any]:
        asset = self._assets.get(ctx.job.payload["asset_id"])
        if asset is None:
            raise NotFoundError("asset not found")
        if asset.media_info is None:
            raise InvalidMediaError("media details missing; re-run ingest")
        manifest = StageManifest(
            self._storage.artifact_path(asset.project_id, "analysis", "manifest.json")
        )
        # The visual decode needs nothing from the audio stages: run it alongside them
        visual = self._signals.start_visual(asset)
        try:
            return self._run(ctx, asset, manifest, visual)
        finally:
            visual.stop()

    def _run(
        self, ctx: JobContext, asset: MediaAsset, manifest: StageManifest, visual: VisualDecode
    ) -> dict[str, Any]:
        assert asset.media_info is not None
        result: dict[str, Any] = {}
        marks = [("start", time.monotonic())]  # seconds per stage, kept in the result
        audio = self._extract.run(asset, manifest, self._progress(ctx, "extract_audio"))
        result["audio_tracks"] = {str(i): str(p) for i, p in audio.files.items()}

        voice = choose_voice_track(asset.media_info.audio)
        transcript = None
        if voice is None or voice.index not in audio.files:
            result["transcript"] = None  # silent video: later stages rely on visuals only
        else:
            t = transcript = self._transcribe.run(
                asset,
                audio.files[voice.index],
                voice.index,
                ctx.job.payload.get("language"),
                manifest,
                self._progress(ctx, "transcribe"),
            )
            result["transcript"] = {
                "language": t.language,
                "model": t.model,
                "audio_stream_index": t.audio_stream_index,
                "segments": len(t.segments),
                "words": t.word_count,
            }

        marks.append(("audio_transcribe", time.monotonic()))
        mix = choose_mix_track(asset.media_info.audio)
        tl = self._signals.run(
            asset,
            audio.files.get(mix.index) if mix else None,
            transcript,
            manifest,
            self._progress(ctx, "signals"),
            visual,
        )
        result["signals"] = {
            "hops": tl.length,
            "scene_cuts": int(tl.features["scene_cut"].sum()),
            "top_peaks": [round(p.t_s, 1) for p in top_peaks(tl, 5)],
        }

        marks.append(("signals", time.monotonic()))
        windows = detect_candidates(tl, transcript)
        hints = self._hints(asset) if self._hints else StoryHints()
        story = story_windows(transcript, tl, hints, max_story(tl.duration_s))
        windows = combine(windows, story, tl.duration_s, hints, topic_of(transcript, hints))
        # One AI phase at a time on the local model; Lore indexing waits for this one
        lane = LLM_LANE.hold(ANALYZE_LANE, ctx.check_cancelled)
        with lane if self._compare.runs_locally else contextlib.nullcontext():
            found, report = self._judge.run(asset, windows, self._progress(ctx, "judge"))
            marks.append(("judge", time.monotonic()))
            cmp = self._compare.run(asset, found, self._progress(ctx, "compare"))
            marks.append(("compare", time.monotonic()))
        result["timings_s"] = {b[0]: round(b[1] - a[1], 1) for a, b in pairwise(marks)}
        carried = self._candidates.replace_for_asset(asset.id, found)
        result["highlights"] = {
            "candidates": len(found),
            "judge": report.provider,
            "cloud": report.sends_data_off_device,
            "judged": report.judged,
            "cached": report.cached,
            "failed": report.failed,
            "skipped": report.skipped,
            "input_tokens": report.input_tokens + cmp.input_tokens,
            "output_tokens": report.output_tokens + cmp.output_tokens,
            "comparisons": cmp.calls + cmp.cached,
            "clips_followed": carried,
        }
        ctx.report("done", 1.0)
        if self.after is not None:
            self.after(asset.project_id)
        return result

    @staticmethod
    def _progress(ctx: JobContext, stage: str) -> StageProgress:
        base = 0.0
        for name, w in _WEIGHTS.items():
            if name == stage:
                break
            base += w
        weight = _WEIGHTS[stage]
        return lambda frac, msg: ctx.report(stage, base + weight * frac, msg)
