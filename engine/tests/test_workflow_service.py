from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sphura.application.workflow import WorkflowService
from sphura.domain.errors import ConflictError
from sphura.domain.models import (
    Job,
    JobStatus,
    JobType,
    Workflow,
    WorkflowStage,
    WorkflowStatus,
    utcnow,
)
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase
from sphura.infrastructure.persistence.sqlite.repositories import SqliteJobRepository
from sphura.infrastructure.persistence.sqlite.reviews import (
    SqliteReviewRepository,
    SqliteWorkflowRepository,
)

PROJECT = "proj-1"


@pytest.fixture()
def db(tmp_path: Path) -> SqliteDatabase:
    database = SqliteDatabase(tmp_path / "sphura.db")
    database.conn.execute(
        "INSERT INTO projects (id, name, mode, status, created_at) VALUES (?, ?, ?, ?, ?)",
        (PROJECT, "Test stream", "auto", "ready", utcnow().isoformat()),
    )
    return database


class FakeIngest:
    def __init__(self) -> None:
        self.calls: list[tuple[object, dict[str, object]]] = []

    def ingest_local_file(self, path: object, **kwargs: object) -> SimpleNamespace:
        self.calls.append((path, kwargs))
        return SimpleNamespace(project=SimpleNamespace(id=PROJECT))


class FakeAnalysis:
    def __init__(self, job_id: str = "job-analysis") -> None:
        self.job_id = job_id
        self.calls: list[tuple[str, str | None]] = []

    def start(self, project_id: str, language: str | None = None) -> Job:
        self.calls.append((project_id, language))
        return Job(type=JobType.ANALYZE, project_id=project_id, id=self.job_id)


class FakeQueries:
    def __init__(self, candidates: int = 1) -> None:
        self._candidates = [object() for _ in range(candidates)]

    def project(self, project_id: str) -> SimpleNamespace:
        if project_id != PROJECT:
            from sphura.domain.errors import NotFoundError

            raise NotFoundError("not found")
        return SimpleNamespace(id=project_id, name="Test stream")

    def candidates(self, project_id: str) -> list[object]:
        return self._candidates if project_id == PROJECT else []


@pytest.fixture()
def repos(
    db: SqliteDatabase,
) -> tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository]:
    return (
        SqliteWorkflowRepository(db),
        SqliteReviewRepository(db),
        SqliteJobRepository(db),
    )


def service(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
    *,
    candidates: int = 1,
    analysis: FakeAnalysis | None = None,
    ingest: FakeIngest | None = None,
) -> WorkflowService:
    workflows, reviews, jobs = repos
    return WorkflowService(
        ingest or FakeIngest(),  # type: ignore[arg-type]
        analysis or FakeAnalysis(),  # type: ignore[arg-type]
        FakeQueries(candidates),  # type: ignore[arg-type]
        jobs,
        workflows,
        reviews,
        interval_s=0.1,
    )


def add_job(repos: tuple[object, object, SqliteJobRepository], job: Job) -> Job:
    repos[2].add(job)  # type: ignore[index]
    return job


def test_start_run_persists_analysis_state(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    workflows, _reviews, _jobs = repos
    analysis = FakeAnalysis()
    svc = service(repos, analysis=analysis)

    run = svc.start_run("D:/stream.mp4", options={"top": 4})

    assert run.status is WorkflowStatus.PROCESSING
    assert run.stage is WorkflowStage.ANALYZING
    assert run.analyze_job_id == "job-analysis"
    assert analysis.calls == [(PROJECT, None)]
    loaded = workflows.get(run.id)
    assert loaded is not None and loaded.analyze_job_id == "job-analysis"


def test_duplicate_run_for_project_is_rejected(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    svc = service(repos)
    svc.start_run("D:/stream.mp4")
    with pytest.raises(ConflictError):
        svc.start_run("D:/stream.mp4")


def test_completed_analysis_is_not_repeated(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, _reviews, jobs = repos
    jobs.add(
        Job(
            type=JobType.ANALYZE,
            project_id=PROJECT,
            status=JobStatus.SUCCEEDED,
            id="job-done",
            finished_at=utcnow(),
        )
    )
    analysis = FakeAnalysis()
    svc = service(repos, analysis=analysis)

    run = svc.start_run("D:/stream.mp4")

    assert run.stage is WorkflowStage.SELECTING
    assert run.analyze_job_id is None
    assert analysis.calls == []


def test_failed_analysis_marks_workflow_failed(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    workflows, _reviews, jobs = repos
    jobs.add(
        Job(
            type=JobType.ANALYZE,
            project_id=PROJECT,
            status=JobStatus.FAILED,
            error="judge unavailable",
            id="job-bad",
            finished_at=utcnow(),
        )
    )
    workflows.add(
        Workflow(
            project_id=PROJECT,
            source_path="D:/stream.mp4",
            analyze_job_id="job-bad",
            stage=WorkflowStage.ANALYZING,
        )
    )
    svc = service(repos)

    assert svc.reconcile_once() == 1

    run = workflows.list_recent()[0]
    assert run.status is WorkflowStatus.FAILED
    assert run.stage is WorkflowStage.FAILED
    assert run.error == "judge unavailable"


def test_selection_runs_once_and_can_hand_off_to_review(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    workflows, _reviews, jobs = repos
    jobs.add(
        Job(
            type=JobType.ANALYZE,
            project_id=PROJECT,
            status=JobStatus.SUCCEEDED,
            id="job-done",
            finished_at=utcnow(),
        )
    )
    workflows.add(
        Workflow(
            project_id=PROJECT,
            source_path="D:/stream.mp4",
            analyze_job_id="job-done",
            stage=WorkflowStage.ANALYZING,
        )
    )
    svc = service(repos)
    seen: list[str] = []

    def selector(run: Workflow) -> None:
        seen.append(run.id)
        workflows.transition(
            run.id,
            WorkflowStatus.PROCESSING,
            status=WorkflowStatus.REVIEW,
            stage=WorkflowStage.REVIEW,
        )

    svc.selector = selector

    assert svc.reconcile_once() == 1
    assert seen and len(seen) == 1
    assert workflows.list_processing() == []
    assert svc.reconcile_once() == 0


def test_restart_resumes_processing_workflow(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    workflows, _reviews, jobs = repos
    jobs.add(
        Job(
            type=JobType.ANALYZE,
            project_id=PROJECT,
            status=JobStatus.SUCCEEDED,
            id="job-done",
            finished_at=utcnow(),
        )
    )
    workflows.add(
        Workflow(
            project_id=PROJECT,
            source_path="D:/stream.mp4",
            analyze_job_id="job-done",
            stage=WorkflowStage.ANALYZING,
        )
    )
    restarted = service(repos)
    seen: list[str] = []
    restarted.selector = lambda run: seen.append(run.id)  # type: ignore[assignment,func-returns-value]

    restarted.reconcile_once()

    assert seen == [workflows.list_recent()[0].id]


def test_cancel_stops_analyzing_and_is_not_retryable_until_reopened(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    workflows, _reviews, jobs = repos
    jobs.add(
        Job(
            type=JobType.ANALYZE,
            project_id=PROJECT,
            status=JobStatus.QUEUED,
            id="job-live",
        )
    )
    run = Workflow(
        project_id=PROJECT,
        source_path="D:/stream.mp4",
        analyze_job_id="job-live",
        stage=WorkflowStage.ANALYZING,
    )
    workflows.add(run)
    svc = service(repos)

    assert svc.cancel(run.id)
    loaded = workflows.get(run.id)
    assert loaded is not None and loaded.status is WorkflowStatus.CANCELLED
    job = jobs.get("job-live")
    assert job is not None and job.status is JobStatus.CANCELLED
    assert svc.cancel(run.id) is False


def test_retry_clears_failed_analysis_job(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    workflows, _reviews, jobs = repos
    jobs.add(
        Job(
            type=JobType.ANALYZE,
            project_id=PROJECT,
            status=JobStatus.FAILED,
            error="boom",
            id="job-bad",
            finished_at=utcnow(),
        )
    )
    run = Workflow(
        project_id=PROJECT,
        source_path="D:/stream.mp4",
        analyze_job_id="job-bad",
        status=WorkflowStatus.FAILED,
        stage=WorkflowStage.FAILED,
        error="boom",
    )
    workflows.add(run)
    svc = service(repos)

    assert svc.retry(run.id)

    loaded = workflows.get(run.id)
    assert loaded is not None
    assert loaded.status is WorkflowStatus.PROCESSING
    assert loaded.stage is WorkflowStage.ANALYZING
    assert loaded.analyze_job_id is None
    assert loaded.error is None
