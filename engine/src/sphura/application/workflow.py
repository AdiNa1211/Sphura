"""Durable orchestration for one-action import -> analysis -> Shorts.

The service owns two things the existing automation did not: a persistent run record and a
reconciler that can resume after a restart. It does not judge, rank, cut, render or publish
on its own; every media decision is delegated to the existing services.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sphura.application.analyze import AnalysisService
from sphura.application.clips import ClipService, final_fresh, shorts_folder
from sphura.application.ingest import IngestService
from sphura.application.publish import PublishService, file_key
from sphura.application.queries import QueryService
from sphura.config import selection_v2
from sphura.domain.errors import ConflictError, NotFoundError, SphuraError
from sphura.domain.models import (
    AspectRatio,
    Clip,
    EditingMode,
    HighlightCandidate,
    Job,
    JobStatus,
    JobType,
    ReviewItem,
    ReviewStatus,
    Workflow,
    WorkflowStage,
    WorkflowStatus,
    utcnow,
)
from sphura.pipeline.lore import GAMES
from sphura.pipeline.styles import STYLES
from sphura.pipeline.trending import detect_game
from sphura.ports.repositories import (
    ClipRepository,
    JobRepository,
    ReviewRepository,
    WorkflowRepository,
)

log = logging.getLogger(__name__)

SELECTIONS = ("shorts", "plans")


def best_fit_want(candidate: HighlightCandidate) -> str:
    """The style this moment's signals call for (plan 5.7): story/lore/dialogue ->
    cinematic, combat/boss/action -> hype, funny/unexpected/rare -> meme. Empty when no
    rule matches, e.g. a discovery with no judgement."""
    j = candidate.judgement
    words: set[str] = set()
    if j is not None:
        if j.category is not None:
            words.add(j.category.value)
        words.update(j.formats)
        words.update(j.tags)
    if ({"story", "lore", "cinematic"} & words) or (j is not None and j.dialogue_matters):
        return "cinematic"
    if {"combat", "boss", "action"} & words:
        return "hype"
    if {"funny", "unexpected", "rare"} & words:
        return "meme"
    return ""


def best_fit_style(candidate: HighlightCandidate, styles: list[str]) -> str:
    """The one style this moment should be cut in: its best fit when that style was
    requested, otherwise the first requested style - so `styles` stays the set a run may
    render in (plan 5.7)."""
    want = best_fit_want(candidate)
    return want if want in styles else styles[0]


class WorkflowService:
    def __init__(
        self,
        ingest: IngestService,
        analysis: AnalysisService,
        queries: QueryService,
        jobs: JobRepository,
        workflows: WorkflowRepository,
        reviews: ReviewRepository,
        clips: ClipService | None = None,
        clip_repo: ClipRepository | None = None,
        publish: PublishService | None = None,
        *,
        interval_s: float = 2.0,
    ) -> None:
        self._ingest = ingest
        self._analysis = analysis
        self._queries = queries
        self._jobs = jobs
        self._workflows = workflows
        self._reviews = reviews
        self._clips = clips
        self._clip_repo = clip_repo
        self._publish = publish
        self._interval_s = max(0.2, interval_s)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        # A completed analysis is parked at SELECTING until a selection implementation is
        # installed. This keeps the service usable in tests and in a partially wired app.
        self.selector: Callable[[Workflow], None] | None = None
        if clips is not None and clip_repo is not None:
            self.selector = self._select_and_render

    # ---------- lifecycle ----------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sphura-workflow", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout_s)
            self._thread = None

    def wake(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.reconcile_once()
            except Exception:
                log.exception("workflow reconciliation failed")
            self._wake.wait(self._interval_s)
            self._wake.clear()

    # ---------- starting ----------

    def start_run(
        self,
        path: str | Path,
        project_name: str | None = None,
        mode: EditingMode = EditingMode.AUTO,
        selection: str = "shorts",
        options: dict[str, Any] | None = None,
    ) -> Workflow:
        if selection not in SELECTIONS:
            raise SphuraError(f"unknown selection mode: {selection}")
        result = self._ingest.ingest_local_file(path, project_name=project_name, mode=mode)
        project_id = result.project.id
        if self._workflows.processing_for_project(project_id) is not None:
            raise ConflictError("A workflow is already running for this project")

        run = Workflow(
            project_id=project_id,
            source_path=str(Path(path).expanduser().resolve()),
            selection=selection,
            options=dict(options or {}),
            stage=WorkflowStage.ANALYZING,
        )
        active = self._active_analysis(project_id)
        if active is not None:
            run.analyze_job_id = active.id
        elif self._analysis_complete(project_id):
            run.stage = WorkflowStage.SELECTING
        else:
            job = self._analysis.start(project_id, _language(run.options))
            run.analyze_job_id = job.id

        try:
            self._workflows.add(run)
        except Exception as exc:
            # The partial unique index closes the check-then-insert race between two
            # requests. Re-checking keeps this independent of SQLite exception types.
            if self._workflows.processing_for_project(project_id) is not None:
                raise ConflictError("A workflow is already running for this project") from exc
            raise
        self.wake()
        return run

    def retry(self, workflow_id: str) -> bool:
        run = self._workflows.get(workflow_id)
        if run is None:
            raise NotFoundError("workflow not found")
        if run.status not in (WorkflowStatus.FAILED, WorkflowStatus.CANCELLED):
            return False
        job = self._jobs.get(run.analyze_job_id) if run.analyze_job_id else None
        if job is not None and job.status in (JobStatus.FAILED, JobStatus.CANCELLED):
            run.analyze_job_id = None
        stage = (
            WorkflowStage.SELECTING
            if self._analysis_complete(run.project_id)
            else WorkflowStage.ANALYZING
        )
        ok = self._workflows.transition(
            run.id,
            (WorkflowStatus.FAILED, WorkflowStatus.CANCELLED),
            status=WorkflowStatus.PROCESSING,
            stage=stage,
            analyze_job_id=run.analyze_job_id,
            error=None,
            finished_at=None,
        )
        if ok:
            self.wake()
        return ok

    def cancel(self, workflow_id: str) -> bool:
        """Stop a run before handoff. Clips already made are kept for review."""
        run = self._workflows.get(workflow_id)
        if run is None:
            raise NotFoundError("workflow not found")
        if run.status is not WorkflowStatus.PROCESSING:
            return False
        job = self._jobs.get(run.analyze_job_id) if run.analyze_job_id else None
        if job is not None and not job.status.is_terminal:
            self._jobs.try_cancel(job.id)
        return self._workflows.transition(
            run.id,
            WorkflowStatus.PROCESSING,
            status=WorkflowStatus.CANCELLED,
            stage=WorkflowStage.FAILED,
            error="cancelled by the user",
            finished_at=utcnow(),
        )

    # ---------- reconciliation ----------

    def reconcile_once(self) -> int:
        changed = 0
        for run in self._workflows.list_processing():
            try:
                changed += self._reconcile(run)
            except Exception as exc:
                log.warning("workflow %s failed: %s", run.id, exc)
                changed += self._fail(run, str(exc))
        changed += self._reconcile_review_items()
        return changed

    def _reconcile(self, run: Workflow) -> int:
        try:
            self._queries.project(run.project_id)
        except NotFoundError:
            return self._fail(run, "the project no longer exists")

        if run.stage is WorkflowStage.SELECTING:
            return self._advance_selection(run)

        if run.stage is not WorkflowStage.ANALYZING:
            return 0

        job = self._jobs.get(run.analyze_job_id) if run.analyze_job_id else None
        if job is None:
            active = self._active_analysis(run.project_id)
            if active is not None:
                self._workflows.transition(
                    run.id,
                    WorkflowStatus.PROCESSING,
                    analyze_job_id=active.id,
                    stage=WorkflowStage.ANALYZING,
                )
                return 1
            if self._analysis_complete(run.project_id):
                return self._start_selection(run)
            new_job = self._analysis.start(run.project_id, _language(run.options))
            self._workflows.transition(
                run.id,
                WorkflowStatus.PROCESSING,
                analyze_job_id=new_job.id,
                stage=WorkflowStage.ANALYZING,
            )
            return 1

        if job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
            return 0
        if job.status in (JobStatus.FAILED, JobStatus.CANCELLED):
            return self._fail(run, job.error or "analysis was cancelled")
        if job.status is not JobStatus.SUCCEEDED:
            return 0
        if not self._candidates(run.project_id):
            return self._fail(run, "the analysis produced no moments")
        return self._start_selection(run)

    def _start_selection(self, run: Workflow) -> int:
        ok = self._workflows.transition(
            run.id,
            WorkflowStatus.PROCESSING,
            stage=WorkflowStage.SELECTING,
            error=None,
        )
        if not ok:
            return 0
        fresh = self._workflows.get(run.id)
        return self._advance_selection(fresh) if fresh is not None else 1

    def _advance_selection(self, run: Workflow) -> int:
        if self.selector is None:
            return 0
        try:
            self.selector(run)
        except Exception as exc:
            log.warning("workflow %s selection failed: %s", run.id, exc)
            return self._fail(run, str(exc))
        return 1

    # ---------- selection (reuses the existing Make Shorts / AutoMake paths) ----------

    def _select_and_render(self, run: Workflow) -> None:
        if self._clips is None or self._clip_repo is None:
            raise SphuraError("workflow selection is not configured")
        current = self._workflows.get(run.id)
        if current is None or current.status is not WorkflowStatus.PROCESSING:
            return
        project = self._queries.project(run.project_id)
        options = run.options
        if options.get("make") is False:  # import only: you choose the Shorts yourself
            self._workflows.transition(
                run.id, WorkflowStatus.PROCESSING, status=WorkflowStatus.REVIEW,
                stage=WorkflowStage.REVIEW, finished_at=utcnow(),
            )  # fmt: skip
            return
        game = str(options.get("game") or detect_game(project.name) or "")

        if run.selection == "plans":
            pairs = self._plan_clips(run, project.name, game, options)
        else:
            pairs = self._short_clips(run, project.name, game, options)

        if not pairs:
            self._fail(run, "no Shorts worth making")
            return

        for clip, export_dir in pairs:
            try:
                self._queue_clip(run, clip, export_dir)
            except Exception as exc:
                log.warning("workflow %s could not queue clip %s: %s", run.id, clip.id, exc)
                self._mark_item_failed(run, clip, str(exc))

        # The run is handed off to rendering/review. Per-item state now carries progress.
        self._workflows.transition(
            run.id,
            WorkflowStatus.PROCESSING,
            status=WorkflowStatus.REVIEW,
            stage=WorkflowStage.REVIEW,
            finished_at=utcnow(),
        )

    def _short_clips(
        self, run: Workflow, project_name: str, game: str, options: dict[str, Any]
    ) -> list[tuple[Clip, Path]]:
        """Pick up to `top` unique moments once, then cut each in its best-fit style
        (plan 5.7): `styles` is the set a run may render in, not a style per moment.
        Returns one pair per clip; the reconciler and Review Queue are unchanged."""
        assert self._clips is not None
        requested = list(options.get("styles") or [])
        styles = [s for s in requested if s in STYLES]
        if requested and not styles:
            raise SphuraError(f"choose at least one style: {', '.join(STYLES)}")
        if not styles:
            # Workflow default: every style is on the table so best-fit can pick the
            # real one (a boss moment wants hype); still one style per moment.
            styles = list(STYLES)
        top = _clamp_int(options.get("top", 4), 1, 20)
        lengths = options.get("lengths") or {}
        length_s = options.get("length_s")
        include_maybe = bool(options.get("include_maybe"))
        plain = bool(options.get("plain"))
        caption_bar = options.get("caption_bar")
        game_arg = str(options.get("game") or "") or None
        out = shorts_folder(project_name)
        if not selection_v2():
            # Plan section 10 (SPHURA_SELECTION_V2=0): the pre-plan path - every
            # requested style cuts its own top moments; no unique pick, no best fit.
            legacy: list[tuple[Clip, Path]] = []
            for style in styles:
                try:
                    clips = self._clips.generate(
                        run.project_id,
                        top,
                        None,
                        include_maybe,
                        AspectRatio.VERTICAL,
                        None,
                        not plain,
                        style,
                        game_arg,
                        _style_length(lengths, style, length_s),
                        caption_bar if isinstance(caption_bar, bool) else None,
                    )
                except Exception:
                    log.exception("workflow %s could not plan %s Shorts", run.id, style)
                    continue
                legacy.extend((clip, out / style) for clip in clips)
            return legacy
        try:
            selected, reasons = self._clips.select_explained(run.project_id, top, include_maybe)
        except Exception:
            log.exception("workflow %s could not select moments", run.id)
            return []
        chosen_ids = {r.candidate.id for r in selected}
        for r in selected:  # plan 5.9: every cut says why it was cut
            j = r.candidate.judgement
            log.info(
                "workflow %s cut: %s (%s)",
                run.id,
                (j.title if j else r.candidate.id),
                reasons.get(r.candidate.id, ""),
            )
        for cid, why in reasons.items():  # ...and everything left behind says why not
            if cid not in chosen_ids:
                log.debug("workflow %s skip %s: %s", run.id, cid, why)
        groups: dict[str, list[str]] = {}
        for r in selected:
            groups.setdefault(best_fit_style(r.candidate, styles), []).append(r.candidate.id)
        pairs: list[tuple[Clip, Path]] = []
        for style, ids in groups.items():
            try:
                clips = self._clips.generate(
                    run.project_id,
                    top,
                    None,
                    include_maybe,
                    AspectRatio.VERTICAL,
                    None,
                    not plain,
                    style,
                    game_arg,
                    _style_length(lengths, style, length_s),
                    caption_bar if isinstance(caption_bar, bool) else None,
                    only=ids,
                )
            except Exception:
                log.exception("workflow %s could not plan %s Shorts", run.id, style)
                continue
            pairs.extend((clip, out / style) for clip in clips)
        return pairs

    def _plan_clips(
        self, run: Workflow, project_name: str, game: str, options: dict[str, Any]
    ) -> list[tuple[Clip, Path]]:
        assert self._clips is not None
        count = _clamp_int(options.get("count", 3), 1, 6)
        made = {
            (clip.publish.get("plan") or {}).get("story")
            for clip, _path in self._queries.clips(run.project_id)
        }
        todo = [plan for plan in self._clips.plans(run.project_id, game) if plan.key not in made][
            :count
        ]
        out = shorts_folder(project_name) / "stories"
        pairs: list[tuple[Clip, Path]] = []
        for plan in todo:
            try:
                clip = self._clips.make_plan(
                    run.project_id,
                    plan,
                    plan.variants[0],
                    GAMES.get(game, {}).get("name"),
                )
            except Exception:
                log.exception("workflow %s could not plan %s", run.id, plan.key)
                continue
            pairs.append((clip, out / plan.format))
        if pairs:
            return pairs
        # All plans were already made: queue those existing clips instead of failing.
        return [
            (clip, out / str((clip.publish.get("plan") or {}).get("format") or "vertical"))
            for clip, _path in self._queries.clips(run.project_id)
            if clip.publish.get("plan")
        ]

    def _queue_clip(self, run: Workflow, clip: Clip, export_dir: Path) -> None:
        assert self._clip_repo is not None and self._clips is not None
        output = self._clip_repo.output_of(clip.id)
        current = _is_current(clip, output)
        item = self._reviews.get_by_clip(clip.id)
        new = item is None
        if item is None:
            item = ReviewItem(
                project_id=clip.project_id,
                workflow_id=run.id,
                clip_id=clip.id,
            )

        item.title = clip.title
        item.candidate_id = clip.candidate_id
        item.style = clip.style
        item.clip_version = clip.version
        if output:
            item.export_path = output

        # A rejection is a user decision: a later run must not silently resurrect it.
        if not new and item.status is ReviewStatus.REJECTED:
            self._save_item(item, new=False)
            return

        # Any content change invalidates an earlier approval. Published rows are also
        # returned to review because they now describe a different cut.
        if (
            not new
            and item.status
            in (ReviewStatus.APPROVED, ReviewStatus.EXPORTED, ReviewStatus.PUBLISHED)
            and item.approved_version != clip.version
        ):
            item.status = ReviewStatus.READY if current else ReviewStatus.PROCESSING
            item.stage = "rendered" if current else "queued"
            item.approved_version = None
            item.approved_at = None
            item.exported_at = None
            item.error = None

        if current:
            if not new and item.status in (
                ReviewStatus.APPROVED,
                ReviewStatus.EXPORTED,
                ReviewStatus.PUBLISHED,
            ):
                self._save_item(item, new=False)
                return
            item.status = ReviewStatus.READY
            item.stage = "rendered"
            item.error = None
            item.export_path = output
            self._save_item(item, new=new)
            return

        active = self._active_render(clip.project_id, clip.id)
        if active is not None:
            item.status = ReviewStatus.PROCESSING
            item.stage = "rendering"
            item.render_job_id = active.id
            item.error = None
            self._save_item(item, new=new)
            return

        item.status = ReviewStatus.PROCESSING
        item.stage = "queued"
        item.render_job_id = None
        item.error = None
        item.approved_version = None
        item.approved_at = None
        item.exported_at = None
        self._save_item(item, new=new)

        jobs = self._clips.render([clip], export_dir)
        if jobs:
            item.render_job_id = jobs[0].id
            item.stage = "rendering"
            self._save_item(item, new=False)

    def _mark_item_failed(self, run: Workflow, clip: Clip, error: str) -> None:
        item = self._reviews.get_by_clip(clip.id)
        new = item is None
        if item is None:
            item = ReviewItem(
                project_id=clip.project_id,
                workflow_id=run.id,
                clip_id=clip.id,
                title=clip.title,
                candidate_id=clip.candidate_id,
                style=clip.style,
                clip_version=clip.version,
            )
        item.status = ReviewStatus.FAILED
        item.stage = "failed"
        item.error = error
        self._save_item(item, new=new)

    def _save_item(self, item: ReviewItem, *, new: bool) -> None:
        if new:
            self._reviews.add(item)
        else:
            self._reviews.update(item)

    def track(self, clips: list[Clip], jobs: list[Job] | None = None) -> int:
        """Put Shorts made outside a workflow into the same Review Queue.

        Called by the manual Make Shorts / stories / trending paths after they enqueue
        renders. It never changes how those paths cut or render; it only records state.
        """
        if self._clip_repo is None:
            return 0
        by_clip = {
            str(job.payload.get("clip_id")): job
            for job in (jobs or [])
            if job.payload.get("clip_id")
        }
        created = 0
        for clip in clips:
            item = self._reviews.get_by_clip(clip.id)
            new = item is None
            if item is None:
                item = ReviewItem(project_id=clip.project_id, clip_id=clip.id)
            elif item.status in (
                ReviewStatus.REJECTED,
                ReviewStatus.PUBLISHED,
                ReviewStatus.EXPORTED,
            ):
                continue
            item.title = clip.title
            item.candidate_id = clip.candidate_id
            item.style = clip.style
            item.clip_version = clip.version
            job = by_clip.get(clip.id)
            if job is not None:
                item.status = ReviewStatus.PROCESSING
                item.stage = "rendering"
                item.render_job_id = job.id
                item.error = None
                if item.approved_version != clip.version:
                    item.approved_version = None
                    item.approved_at = None
            else:
                output = item.export_path or self._clip_repo.output_of(clip.id)
                current = _is_current(clip, output)
                record = self._verified_publish_for(clip, output) if new and current else None
                if record:
                    # The Short was already published before it was tracked: keep it
                    # out of review rather than presenting it as ready to approve.
                    item.status = ReviewStatus.PUBLISHED
                    item.stage = "published"
                    item.approved_version = clip.version
                    item.publish_id = str(record.get("id") or "")
                    item.published_at = _published_at(record)
                else:
                    item.status = ReviewStatus.READY if current else ReviewStatus.PROCESSING
                    item.stage = "rendered" if current else "queued"
                item.export_path = output
                item.error = None
            self._save_item(item, new=new)
            created += 1 if new else 0
        return created

    def exporting(self, clip: Clip, job: Job) -> None:
        """You pressed Export in the editor: that is a yes, exported once `job` is done."""
        item = self._reviews.get_by_clip(clip.id)
        if item is None:
            item = ReviewItem(project_id=clip.project_id, clip_id=clip.id, title=clip.title,
                              candidate_id=clip.candidate_id, style=clip.style)  # fmt: skip
            self._reviews.add(item)
        self._transition_item(
            item, item.status, status=ReviewStatus.APPROVED, stage="rendering",
            render_job_id=job.id, clip_version=clip.version, approved_version=clip.version,
            approved_at=utcnow(), exported_at=None, error=None, rejected_at=None,
        )  # fmt: skip

    def _active_render(self, project_id: str, clip_id: str) -> Job | None:
        for job in reversed(self._jobs.list_for_project(project_id)):
            if (
                job.type is JobType.RENDER
                and not job.status.is_terminal
                and job.payload.get("clip_id") == clip_id
            ):
                return job
        return None

    def _fail(self, run: Workflow, error: str) -> int:
        ok = self._workflows.transition(
            run.id,
            WorkflowStatus.PROCESSING,
            status=WorkflowStatus.FAILED,
            stage=WorkflowStage.FAILED,
            error=error,
            finished_at=utcnow(),
        )
        return 1 if ok else 0

    # ---------- review reconciliation ----------

    def _reconcile_review_items(self) -> int:
        if self._clip_repo is None:
            return 0
        changed = self._sweep_removed()
        statuses = {
            ReviewStatus.READY,
            ReviewStatus.PROCESSING,
            ReviewStatus.APPROVED,
            ReviewStatus.EXPORTED,
            ReviewStatus.PUBLISHED,
        }
        for item in self._reviews.list(statuses=statuses, limit=500):
            try:
                changed += self._reconcile_item(item)
            except Exception:
                log.exception("could not reconcile review item %s", item.id)
        return changed

    def _reconcile_item(self, item: ReviewItem) -> int:
        assert self._clip_repo is not None
        clip = self._clip_repo.get(item.clip_id) if item.clip_id else None
        if clip is None:
            return self._remove_item(item)
        output = self._clip_repo.output_of(clip.id)
        path = item.export_path or output
        fresh = _is_current(clip, path)
        edited = item.clip_version is not None and item.clip_version != clip.version

        # An edit invalidates an approval. Published describes the old file, so it also
        # returns to review; the publish history is kept for audit but no longer matches.
        if edited and item.status in (
            ReviewStatus.APPROVED,
            ReviewStatus.EXPORTED,
            ReviewStatus.PUBLISHED,
        ):
            return self._transition_item(
                item,
                (item.status,),
                status=ReviewStatus.READY,
                stage="edited",
                clip_version=clip.version,
                export_path=path or item.export_path,
                approved_version=None,
                approved_at=None,
                exported_at=None,
            )

        if item.status in (ReviewStatus.READY, ReviewStatus.APPROVED):
            record = self._verified_publish(item, clip)
            if record is not None:
                return self._transition_item(
                    item,
                    (item.status,),
                    status=ReviewStatus.PUBLISHED,
                    stage="published",
                    clip_version=clip.version,
                    approved_version=clip.version,
                    approved_at=item.approved_at or utcnow(),
                    publish_id=str(record.get("id") or ""),
                    published_at=_published_at(record),
                    error=None,
                )

        if item.status is ReviewStatus.PROCESSING:
            job = self._render_job(item.project_id, clip.id, item.render_job_id)
            if job is None:
                if fresh:
                    return self._transition_item(
                        item,
                        (ReviewStatus.PROCESSING,),
                        status=ReviewStatus.READY,
                        stage="rendered",
                        clip_version=clip.version,
                        export_path=path or item.export_path,
                        error=None,
                    )
                return self._enqueue_item(item, clip, status=ReviewStatus.PROCESSING)
            if not job.status.is_terminal:
                if item.stage == "rendering" and item.render_job_id == job.id:
                    return 0
                return self._transition_item(
                    item,
                    (ReviewStatus.PROCESSING,),
                    stage="rendering",
                    render_job_id=job.id,
                )
            if job.status in (JobStatus.FAILED, JobStatus.CANCELLED):
                return self._fail_item(item, job.error or "the render was cancelled")
            if job.status is JobStatus.SUCCEEDED:
                result = job.result or {}
                finished = result.get("exported") or result.get("path")
                if not finished:
                    return self._fail_item(item, "the render finished without a file")
                if not Path(str(finished)).is_file():
                    return self._fail_item(item, "the rendered file is missing")
                if _is_current(clip, str(finished)):
                    return self._transition_item(
                        item,
                        (ReviewStatus.PROCESSING,),
                        status=ReviewStatus.READY,
                        stage="rendered",
                        clip_version=clip.version,
                        export_path=str(finished),
                        render_job_id=job.id,
                        error=None,
                    )
                return self._fail_item(item, "the rendered file is older than the edit")
            return 0

        if item.status is ReviewStatus.APPROVED:
            if fresh:
                deliver = getattr(self._clips, "deliver", None)
                if deliver is not None:
                    deliver(clip.id)
                return self._transition_item(
                    item,
                    (ReviewStatus.APPROVED,),
                    status=ReviewStatus.EXPORTED,
                    stage="exported",
                    clip_version=clip.version,
                    export_path=path or item.export_path,
                    exported_at=utcnow(),
                    error=None,
                )
            job = self._jobs.get(item.render_job_id) if item.render_job_id else None
            if job is not None and job.status is JobStatus.CANCELLED:  # you stopped the export
                return self._transition_item(
                    item, (ReviewStatus.APPROVED,), status=ReviewStatus.READY, stage="edited",
                    render_job_id=None, approved_version=None, approved_at=None,
                )  # fmt: skip
            if job is not None and job.status is JobStatus.FAILED:
                return self._fail_item(item, job.error or "the export failed")
            return self._enqueue_item(item, clip, status=ReviewStatus.APPROVED)

        if item.status is ReviewStatus.EXPORTED:
            record = self._verified_publish(item, clip)
            if record is not None:
                return self._transition_item(
                    item,
                    (ReviewStatus.EXPORTED,),
                    status=ReviewStatus.PUBLISHED,
                    stage="published",
                    publish_id=str(record.get("id") or ""),
                    published_at=_published_at(record),
                    error=None,
                )
            if self._publish_active(clip.id):
                if item.stage == "publishing":
                    return 0
                return self._transition_item(item, (ReviewStatus.EXPORTED,), stage="publishing")
            if not fresh:
                if not path or not Path(path).is_file():
                    return self._fail_item(item, "the export file is missing")
                return self._transition_item(
                    item,
                    (ReviewStatus.EXPORTED,),
                    status=ReviewStatus.READY,
                    stage="edited",
                    clip_version=clip.version,
                    approved_version=None,
                    approved_at=None,
                    exported_at=None,
                )
            if item.stage == "exported":
                return 0
            return self._transition_item(item, (ReviewStatus.EXPORTED,), stage="exported")

        if item.status is ReviewStatus.READY:
            stage = "rendered" if fresh else "edited"
            export = path or item.export_path
            if (
                item.stage == stage
                and item.clip_version == clip.version
                and item.export_path == export
            ):
                return 0
            return self._transition_item(
                item,
                (ReviewStatus.READY,),
                stage=stage,
                clip_version=clip.version,
                export_path=export,
            )

        return 0

    def _render_job(self, project_id: str, clip_id: str, job_id: str | None) -> Job | None:
        if job_id:
            job = self._jobs.get(job_id)
            if (
                job is not None
                and job.type is JobType.RENDER
                and job.payload.get("clip_id") == clip_id
            ):
                return job
        for job in reversed(self._jobs.list_for_project(project_id)):
            if job.type is JobType.RENDER and job.payload.get("clip_id") == clip_id:
                return job
        return None

    def _enqueue_item(self, item: ReviewItem, clip: Clip, *, status: ReviewStatus) -> int:
        active = self._active_render(clip.project_id, clip.id)
        if active is not None:
            return self._transition_item(
                item,
                (item.status,),
                status=status,
                stage="rendering",
                render_job_id=active.id,
                clip_version=clip.version,
                error=None,
            )
        if self._clips is None:
            return self._fail_item(item, "rendering is not configured")
        changed = self._transition_item(
            item,
            (item.status,),
            status=status,
            stage="queued",
            clip_version=clip.version,
            error=None,
        )
        try:
            jobs = self._clips.render([clip], self._export_dir(clip))
        except Exception as exc:
            return self._fail_item(item, str(exc))
        if jobs:
            return self._transition_item(
                item,
                (status,),
                stage="rendering" if status is ReviewStatus.PROCESSING else "re-rendering",
                render_job_id=jobs[0].id,
            )
        return changed

    def _export_dir(self, clip: Clip) -> Path:
        folder = clip.publish.get("export_dir")
        if folder:
            return Path(str(folder))
        project = self._queries.project(clip.project_id)
        plan = clip.publish.get("plan") or {}
        if plan.get("format"):
            return shorts_folder(project.name) / "stories" / str(plan["format"])
        return shorts_folder(project.name) / clip.style

    def _remove_item(self, item: ReviewItem) -> int:
        """The clip is gone (a re-analysis replaced its moment): not a render failure."""
        return self._transition_item(
            item,
            (
                ReviewStatus.PROCESSING,
                ReviewStatus.READY,
                ReviewStatus.APPROVED,
                ReviewStatus.EXPORTED,
                ReviewStatus.FAILED,
            ),
            status=ReviewStatus.REMOVED,
            stage="removed",
            error="Replaced by a re-analysis; the clip no longer exists.",
        )

    def _sweep_removed(self) -> int:
        """Failed items whose clip is gone were never render failures: reclassify them."""
        changed = 0
        for item in self._reviews.list(statuses={ReviewStatus.FAILED}, limit=500):
            if item.clip_id is None:
                changed += self._remove_item(item)
        return changed

    def _fail_item(self, item: ReviewItem, error: str) -> int:
        return self._transition_item(
            item,
            (
                ReviewStatus.PROCESSING,
                ReviewStatus.READY,
                ReviewStatus.APPROVED,
                ReviewStatus.EXPORTED,
            ),
            status=ReviewStatus.FAILED,
            stage="failed",
            error=error,
        )

    def _transition_item(
        self,
        item: ReviewItem,
        expected: ReviewStatus | tuple[ReviewStatus, ...],
        **changes: object,
    ) -> int:
        return 1 if self._reviews.transition(item.id, expected, **changes) else 0

    def _verified_publish(self, item: ReviewItem, clip: Clip) -> dict[str, Any] | None:
        return self._verified_publish_for(clip, item.export_path)

    def _verified_publish_for(self, clip: Clip, export_path: str | None) -> dict[str, Any] | None:
        if self._publish is None:
            return None
        output = export_path or (
            self._clip_repo.output_of(clip.id) if self._clip_repo is not None else None
        )
        for record in self._publish.history():
            if record.get("kind") != "clip" or record.get("source_id") != clip.id:
                continue
            if record.get("status") != "done" or not record.get("video_id"):
                continue
            recorded = Path(str(record.get("file_path") or ""))
            if not recorded.is_file():
                continue
            try:
                if record.get("file_key") != file_key(recorded):
                    continue
            except OSError:
                continue
            if output and Path(output).is_file():
                try:
                    if file_key(Path(output)) != record.get("file_key"):
                        continue
                except OSError:
                    continue
            return record
        return None

    def _publish_active(self, clip_id: str) -> bool:
        if self._publish is None:
            return False
        active = {"queued", "uploading", "processing", "finishing"}
        return any(
            record.get("kind") == "clip"
            and record.get("source_id") == clip_id
            and record.get("status") in active
            for record in self._publish.history()
        )

    # ---------- review actions ----------

    def approve(self, item_id: str) -> ReviewItem:
        item = self._get_item(item_id)
        if item.status in (ReviewStatus.EXPORTED, ReviewStatus.PUBLISHED):
            return item
        if item.status not in (ReviewStatus.READY, ReviewStatus.APPROVED):
            raise ConflictError("Only a Short that is ready for review can be approved")
        clip = self._item_clip(item)
        output = self._clip_repo.output_of(clip.id) if self._clip_repo else None
        path = item.export_path or output
        if _is_current(clip, path):
            deliver = getattr(self._clips, "deliver", None)
            if deliver is not None:  # a Short rendered for review isn't in your folder yet
                deliver(clip.id)
            if self._reviews.transition(
                item.id,
                (ReviewStatus.READY, ReviewStatus.APPROVED),
                status=ReviewStatus.EXPORTED,
                stage="exported",
                clip_version=clip.version,
                approved_version=clip.version,
                approved_at=utcnow(),
                exported_at=utcnow(),
                export_path=path,
                error=None,
                rejected_at=None,
            ):
                return self._get_item(item.id)
            raise ConflictError("The Short changed while it was being approved")
        self._reviews.transition(
            item.id,
            (ReviewStatus.READY, ReviewStatus.APPROVED),
            status=ReviewStatus.APPROVED,
            stage="re-rendering",
            clip_version=clip.version,
            approved_version=clip.version,
            approved_at=utcnow(),
            exported_at=None,
            error=None,
            rejected_at=None,
        )
        fresh = self._get_item(item.id)
        self._enqueue_item(fresh, clip, status=ReviewStatus.APPROVED)
        return self._get_item(item.id)

    def reject(self, item_id: str, note: str | None = None) -> ReviewItem:
        item = self._get_item(item_id)
        if item.status is ReviewStatus.PUBLISHED:
            raise ConflictError("This Short is already published; it cannot be rejected here")
        if item.status not in (
            ReviewStatus.READY,
            ReviewStatus.APPROVED,
            ReviewStatus.EXPORTED,
        ):
            raise ConflictError("Only a reviewed Short can be rejected")
        self._reviews.transition(
            item.id,
            (ReviewStatus.READY, ReviewStatus.APPROVED, ReviewStatus.EXPORTED),
            status=ReviewStatus.REJECTED,
            stage="rejected",
            rejected_at=utcnow(),
            note=note,
            error=None,
        )
        return self._get_item(item.id)

    def reopen(self, item_id: str) -> ReviewItem:
        item = self._get_item(item_id)
        if item.status not in (ReviewStatus.REJECTED, ReviewStatus.FAILED):
            return item
        clip = self._item_clip(item)
        output = self._clip_repo.output_of(clip.id) if self._clip_repo else None
        path = item.export_path or output
        status = ReviewStatus.READY if _is_current(clip, path) else ReviewStatus.PROCESSING
        self._reviews.transition(
            item.id,
            (ReviewStatus.REJECTED, ReviewStatus.FAILED),
            status=status,
            stage="rendered" if status is ReviewStatus.READY else "queued",
            clip_version=clip.version,
            export_path=path or item.export_path,
            error=None,
            rejected_at=None,
            approved_version=None,
            approved_at=None,
            exported_at=None,
        )
        fresh = self._get_item(item.id)
        if status is ReviewStatus.PROCESSING:
            self._enqueue_item(fresh, clip, status=ReviewStatus.PROCESSING)
        return self._get_item(item.id)

    def retry_item(self, item_id: str) -> ReviewItem:
        item = self._get_item(item_id)
        if item.status is not ReviewStatus.FAILED:
            return item
        clip = self._item_clip(item)
        output = self._clip_repo.output_of(clip.id) if self._clip_repo else None
        path = item.export_path or output
        if _is_current(clip, path):
            self._reviews.transition(
                item.id,
                (ReviewStatus.FAILED,),
                status=ReviewStatus.READY,
                stage="rendered",
                clip_version=clip.version,
                export_path=path,
                error=None,
            )
            return self._get_item(item.id)
        self._reviews.transition(
            item.id,
            (ReviewStatus.FAILED,),
            status=ReviewStatus.PROCESSING,
            stage="queued",
            clip_version=clip.version,
            render_job_id=None,
            error=None,
        )
        fresh = self._get_item(item.id)
        self._enqueue_item(fresh, clip, status=ReviewStatus.PROCESSING)
        return self._get_item(item.id)

    def _get_item(self, item_id: str) -> ReviewItem:
        item = self._reviews.get(item_id)
        if item is None:
            raise NotFoundError("review item not found")
        return item

    def _item_clip(self, item: ReviewItem) -> Clip:
        if item.clip_id is None or self._clip_repo is None:
            raise NotFoundError("this Short no longer exists")
        clip = self._clip_repo.get(item.clip_id)
        if clip is None:
            raise NotFoundError("this Short no longer exists")
        return clip

    # ---------- backfill ----------

    def queue_project(self, project_id: str) -> int:
        """Put a project's already-rendered Shorts into the Review Queue.

        Used when Shorts were made before tracking existed (or the app was not
        restarted), so the queue reflects files that are actually on disk.
        Existing decisions (approved, exported, published, rejected) are kept.
        """
        self._queries.project(project_id)
        if self._clip_repo is None:
            return 0
        rendered = [
            clip
            for clip, output in self._queries.all_clips(project_id)
            if output and Path(output).is_file()
        ]
        return self.track(rendered)

    def _queue_rendered_clips(self, project_id: str) -> int:
        if self._clip_repo is None:
            return 0
        created = 0
        for clip, output in self._queries.all_clips(project_id):
            if not output or not Path(output).is_file():
                continue
            if self._reviews.get_by_clip(clip.id) is not None:
                continue
            record = self._verified_publish_for(clip, output)
            item = ReviewItem(
                project_id=clip.project_id,
                clip_id=clip.id,
                candidate_id=clip.candidate_id,
                title=clip.title,
                style=clip.style,
                status=ReviewStatus.PUBLISHED if record else ReviewStatus.READY,
                stage="published" if record else "rendered",
                export_path=output,
                clip_version=clip.version,
                approved_version=clip.version if record else None,
                publish_id=str(record.get("id") or "") if record else None,
                published_at=_published_at(record) if record else None,
            )
            self._reviews.add(item)
            created += 1
        return created

    def backfill(self, project_limit: int = 1000) -> int:
        """Import existing rendered clips without modifying them. Published requires proof."""
        if self._clip_repo is None:
            return 0
        created = 0
        for project in self._queries.list_projects(limit=project_limit):
            created += self._queue_rendered_clips(project.id)
        return created

    # ---------- analysis helpers ----------

    def _active_analysis(self, project_id: str) -> Job | None:
        active = (JobStatus.QUEUED, JobStatus.RUNNING)
        for job in self._jobs.list_for_project(project_id):
            if job.type is JobType.ANALYZE and job.status in active:
                return job
        return None

    def _analysis_complete(self, project_id: str) -> bool:
        if not self._candidates(project_id):
            return False
        analyses = [
            job for job in self._jobs.list_for_project(project_id) if job.type is JobType.ANALYZE
        ]
        return bool(analyses) and analyses[-1].status is JobStatus.SUCCEEDED

    def _candidates(self, project_id: str) -> list[Any]:
        try:
            return list(self._queries.candidates(project_id))
        except (NotFoundError, SphuraError):
            return []


def _language(options: dict[str, Any]) -> str | None:
    value = options.get("language")
    return str(value) if value else None


def _clamp_int(value: Any, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = low
    return max(low, min(number, high))


def _style_length(lengths: dict[str, Any], style: str, fallback: object) -> float | None:
    value = lengths.get(style, fallback)
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SphuraError("Short length must be a number") from exc
    if not 5 <= number <= 180:
        raise SphuraError("Short length must be between 5 and 180 seconds")
    return number


def _is_current(clip: Clip, output: str | None) -> bool:
    """True when the export exists and was made from this clip (unknown counts as current).

    Older exports have no .key sidecar; re-rendering those would repeat completed work, so
    only an explicit mismatch is treated as stale.
    """
    if not output:
        return False
    path = Path(output)
    if not path.is_file():
        return False
    return final_fresh(clip, path) is not False


def _published_at(record: dict[str, Any] | None) -> datetime | None:
    value = (record or {}).get("published_at")
    if value:
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            pass
    return utcnow() if record else None
