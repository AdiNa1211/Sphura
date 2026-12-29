from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator

from sphura.domain.errors import JobCancelledError, SphuraError
from sphura.domain.events import JobProgressEvent
from sphura.domain.models import Job, JobStatus, JobType, utcnow
from sphura.infrastructure.persistence.sqlite.repositories import SqliteJobRepository
from sphura.ports.queue import EventBus, JobHandler
from sphura.ports.repositories import JobRepository

log = logging.getLogger(__name__)

_PERSIST_INTERVAL_S = 0.5
_CANCEL_POLL_INTERVAL_S = 1.0
# Jobs of these types run one at a time, so two Lore indexes never hold both workers
# (and the local model) while a highlight analysis waits in the queue
LANE_LIMITS: dict[JobType, int] = {JobType.LORE_INDEX: 1}
NOT_RESUMED = (JobType.ANALYZE, JobType.LORE_INDEX)  # exports and checks do carry on
ANALYZE_LANE, LORE_LANE = 0, 9  # LLM lane priorities: lower goes first


class _LLMLane:
    """One job's AI phase at a time on the local model. An analysis holds it for its whole
    judge+compare phase; Lore indexing takes it per batch, so it yields between batches."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._busy = False
        self._waiting: list[tuple[int, int]] = []
        self._seq = 0

    @contextlib.contextmanager
    def hold(self, level: int, poll: Callable[[], None] | None = None) -> Iterator[None]:
        """`poll` runs about once a second while waiting (e.g. a cancel check that raises)."""
        with self._cv:
            self._seq += 1
            me = (level, self._seq)
            self._waiting.append(me)
            try:
                while self._busy or min(self._waiting) != me:
                    self._cv.wait(timeout=1.0)
                    if poll is not None:
                        poll()
            finally:
                self._waiting.remove(me)
                self._cv.notify_all()
            self._busy = True
        try:
            yield
        finally:
            with self._cv:
                self._busy = False
                self._cv.notify_all()


LLM_LANE = _LLMLane()


class _Context:
    def __init__(self, job: Job, repo: JobRepository, bus: EventBus) -> None:
        self._job = job
        self._repo = repo
        self._bus = bus
        self._last_persist = 0.0
        self._last_cancel_check = 0.0

    @property
    def job(self) -> Job:
        return self._job

    def report(self, stage: str, progress: float, message: str | None = None) -> None:
        progress = min(max(progress, 0.0), 1.0)
        stage_changed = stage != self._job.stage
        self._job.stage, self._job.progress = stage, progress
        now = time.monotonic()
        # Throttle DB writes; events are cheap and always published
        if stage_changed or progress >= 1.0 or now - self._last_persist >= _PERSIST_INTERVAL_S:
            self._repo.update_progress(self._job.id, stage, progress)
            self._last_persist = now
        self._bus.publish(
            JobProgressEvent(
                self._job.id, self._job.project_id, JobStatus.RUNNING, stage, progress, message
            )
        )
        self.check_cancelled()

    def check_cancelled(self) -> None:
        now = time.monotonic()
        if now - self._last_cancel_check < _CANCEL_POLL_INTERVAL_S:
            return
        self._last_cancel_check = now
        if self._repo.status_of(self._job.id) == JobStatus.CANCELLED:
            raise JobCancelledError(self._job.id)


def _is_export(job: Job) -> bool:
    return job.type == JobType.RENDER and not job.payload.get("draft")


class LocalJobQueue:
    """SQLite-backed queue with in-process worker threads. Survives restarts."""

    def __init__(self, repo: JobRepository, bus: EventBus, workers: int = 2) -> None:
        self._repo = repo
        self._bus = bus
        self._workers = workers
        self._handlers: dict[JobType, JobHandler] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._running: dict[JobType, int] = {}
        self._lane_lock = threading.Lock()
        self._exporting = 0

    def register(self, job_type: JobType, handler: JobHandler) -> None:
        self._handlers[job_type] = handler

    def enqueue(self, job: Job) -> Job:
        if job.type not in self._handlers:
            raise ValueError(f"no handler registered for job type {job.type}")
        self._repo.add(job)
        self._publish(job)
        self._wake.set()
        return job

    def cancel(self, job_id: str) -> bool:
        ok = self._repo.try_cancel(job_id)
        if ok and (job := self._repo.get(job_id)):
            self._publish(job)
        return ok

    def start(self) -> None:
        # Opening SPHURA never starts an analysis: one cut short waits for Resume
        stopped = self._repo.stop_interrupted(NOT_RESUMED)
        if stopped:
            log.info("left %d interrupted analysis job(s) stopped", stopped)
        # The local engine is the DB's only owner, so any RUNNING job is from a dead process
        requeued = self._repo.requeue_stale(0)
        if requeued:
            log.info("requeued %d interrupted job(s)", requeued)
        self._stop.clear()
        for i in range(self._workers):
            t = threading.Thread(target=self._run, name=f"sphura-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        # One more worker kept for editor previews, so they never wait behind long jobs
        t = threading.Thread(
            target=self._run, args=(True,), name="sphura-preview-worker", daemon=True
        )
        t.start()
        self._threads.append(t)
        # And one for exports, so a long analysis (or two) never holds up a finished Short
        t = threading.Thread(
            target=self._run, args=(False, True), name="sphura-export-worker", daemon=True
        )
        t.start()
        self._threads.append(t)
        self._wake.set()

    def stop(self, timeout_s: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout_s)
        self._threads.clear()

    def _run(self, previews_only: bool = False, exports_only: bool = False) -> None:
        while not self._stop.is_set():
            with self._lane_lock:
                full = [t for t, n in LANE_LIMITS.items() if self._running.get(t, 0) >= n]
                if exports_only:  # only when no other worker is exporting already
                    job = None if self._exporting else self._repo.claim_next(exports_only=True)
                else:
                    job = self._claim(previews_only, full)
                export = job is not None and _is_export(job)
                self._exporting += export
                if job is not None:
                    self._running[job.type] = self._running.get(job.type, 0) + 1
            if job is None:
                self._wake.wait(timeout=2.0)
                self._wake.clear()
                continue
            try:
                self._execute(job)
            finally:
                with self._lane_lock:
                    self._running[job.type] -= 1
                    self._exporting -= export
                self._wake.set()  # a lane may have opened for a waiting job

    def _claim(self, previews_only: bool, skip: list[JobType]) -> Job | None:
        """Oldest queued job whose lane has room: the same atomic claim as the SQLite
        repository's claim_next, minus the full lanes. Other repositories claim as before."""
        repo = self._repo
        if not skip or previews_only or not isinstance(repo, SqliteJobRepository):
            return repo.claim_next(previews_only)
        now = utcnow().isoformat()
        marks = ",".join("?" * len(skip))
        with repo._db.tx() as c:
            r = c.execute(
                f"""UPDATE jobs SET status = 'running', started_at = ?, heartbeat_at = ?,
                     attempts = attempts + 1
                   WHERE id = (SELECT id FROM jobs WHERE status = 'queued'
                               AND type NOT IN ({marks})
                               ORDER BY coalesce(json_extract(payload, '$.deliver'), 0) DESC,
                                        created_at LIMIT 1)
                   RETURNING *""",
                (now, now, *[str(t) for t in skip]),
            ).fetchone()
        return repo._row(r) if r else None

    def _execute(self, job: Job) -> None:
        handler = self._handlers.get(job.type)
        ctx = _Context(job, self._repo, self._bus)
        self._publish(job)
        try:
            if handler is None:
                raise RuntimeError(f"no handler for job type {job.type}")
            job.result = handler(ctx) or {}
            job.status, job.progress = JobStatus.SUCCEEDED, 1.0
        except JobCancelledError:
            job.status = JobStatus.CANCELLED
        except SphuraError as e:  # expected failure: message is enough, no traceback
            log.warning("job %s failed: %s", job.id, e)
            job.status, job.error = JobStatus.FAILED, f"{type(e).__name__}: {e}"
        except Exception as e:
            log.exception("job %s failed", job.id)
            job.status, job.error = JobStatus.FAILED, f"{type(e).__name__}: {e}"
        job.finished_at = utcnow()

        # A cancel that lands after the handler returned still wins
        if self._repo.status_of(job.id) == JobStatus.CANCELLED:
            job.status = JobStatus.CANCELLED
        self._repo.update(job)
        self._publish(job)

    def _publish(self, job: Job) -> None:
        self._bus.publish(
            JobProgressEvent(job.id, job.project_id, job.status, job.stage, job.progress, job.error)
        )
