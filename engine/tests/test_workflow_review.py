from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sphura.application.publish import file_key
from sphura.application.workflow import WorkflowService
from sphura.domain.errors import ConflictError
from sphura.domain.models import (
    Clip,
    Job,
    JobStatus,
    JobType,
    ReviewItem,
    ReviewStatus,
    TimeRange,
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
    database.conn.execute(
        "INSERT INTO media_assets (id, project_id, source_uri, storage_kind, container, "
        "size_bytes, fingerprint, original_name, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "asset-1",
            PROJECT,
            "D:/stream.mp4",
            "local_path",
            "mp4",
            10,
            "fp-1",
            "stream.mp4",
            utcnow().isoformat(),
        ),
    )
    database.conn.execute(
        "INSERT INTO clips (id, project_id, asset_id, title, edl, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "clip-1",
            PROJECT,
            "asset-1",
            "Clip one",
            "{}",
            utcnow().isoformat(),
            utcnow().isoformat(),
        ),
    )
    return database


def clip(
    clip_id: str = "clip-1",
    *,
    version: int = 1,
    style: str = "meme",
    end_s: float = 10.0,
) -> Clip:
    return Clip(
        id=clip_id,
        project_id=PROJECT,
        asset_id="asset-1",
        title="Clip one",
        segments=[TimeRange(0.0, end_s)],
        style=style,
        version=version,
    )


class FakeQueries:
    def __init__(self, clips: list[tuple[Clip, str | None]] | None = None) -> None:
        self._clips = clips or []

    def project(self, project_id: str) -> SimpleNamespace:
        return SimpleNamespace(id=project_id, name="Test stream")

    def list_projects(self, limit: int = 100) -> list[SimpleNamespace]:
        return [SimpleNamespace(id=PROJECT, name="Test stream")]

    def all_clips(self, project_id: str) -> list[tuple[Clip, str | None]]:
        return self._clips

    def clips(self, project_id: str) -> list[tuple[Clip, str | None]]:
        return self._clips


class FakeClipRepo:
    def __init__(
        self,
        clips: dict[str, Clip] | None = None,
        outputs: dict[str, str] | None = None,
    ) -> None:
        self.clips = clips or {}
        self.outputs = outputs or {}

    def get(self, clip_id: str) -> Clip | None:
        if clip_id in self.clips:
            return self.clips[clip_id]
        return clip(clip_id) if clip_id == "clip-1" else None

    def output_of(self, clip_id: str) -> str | None:
        return self.outputs.get(clip_id)


class FakeClips:
    def __init__(self) -> None:
        self.renders: list[tuple[str, str | None]] = []
        self.jobs: list[Job] = []

    def render(self, clips: list[Clip], export_dir: Path | None = None) -> list[Job]:
        made = []
        for item in clips:
            self.renders.append((item.id, str(export_dir) if export_dir else None))
            job = Job(
                type=JobType.RENDER,
                project_id=item.project_id,
                payload={"clip_id": item.id},
                id=f"render-{item.id}",
            )
            self.jobs.append(job)
            made.append(job)
        return made


class FakePublish:
    def __init__(self, records: list[dict[str, object]] | None = None) -> None:
        self.records = records or []

    def history(self) -> list[dict[str, object]]:
        return self.records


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
    clips: FakeClips | None = None,
    clip_repo: FakeClipRepo | None = None,
    queries: FakeQueries | None = None,
    publish: FakePublish | None = None,
) -> WorkflowService:
    workflows, reviews, jobs = repos
    return WorkflowService(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        (queries or FakeQueries()),  # type: ignore[arg-type]
        jobs,
        workflows,
        reviews,
        clips or FakeClips(),  # type: ignore[arg-type]
        clip_repo or FakeClipRepo(),  # type: ignore[arg-type]
        publish,  # type: ignore[arg-type]
        interval_s=0.1,
    )


def add_render(
    repos: tuple[object, object, SqliteJobRepository],
    *,
    status: JobStatus = JobStatus.SUCCEEDED,
    result: dict[str, object] | None = None,
    error: str | None = None,
) -> Job:
    job = Job(
        type=JobType.RENDER,
        project_id=PROJECT,
        status=status,
        payload={"clip_id": "clip-1"},
        result=result,
        error=error,
        id="render-1",
        finished_at=utcnow() if status.is_terminal else None,
    )
    repos[2].add(job)  # type: ignore[index]
    return job


def ready_item(**changes: object) -> ReviewItem:
    values: dict[str, object] = {
        "project_id": PROJECT,
        "clip_id": "clip-1",
        "title": "Clip one",
        "style": "meme",
        "status": ReviewStatus.PROCESSING,
        "stage": "rendering",
        "render_job_id": "render-1",
        "clip_version": 1,
    }
    values.update(changes)
    return ReviewItem(**values)  # type: ignore[arg-type]


def exported_file(tmp_path: Path, name: str = "clip.mp4") -> Path:
    path = tmp_path / name
    path.write_bytes(b"video")
    return path


def keyed_file(tmp_path: Path, source: Clip, name: str = "clip.mp4") -> Path:
    path = exported_file(tmp_path, name)
    path.with_name(path.name + ".key").write_text(json.dumps({"key": source_key(source)}))
    return path


def source_key(source: Clip) -> str:
    from sphura.application.clips import final_key

    return final_key(source)


def test_successful_render_becomes_ready(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    path = exported_file(tmp_path)
    add_render(repos, result={"exported": str(path)})
    item = ready_item()
    reviews.add(item)
    svc = service(repos)

    assert svc.reconcile_once() == 1

    loaded = reviews.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.READY
    assert loaded.export_path == str(path)


def test_missing_render_file_marks_item_failed(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    add_render(repos, result={"exported": str(tmp_path / "gone.mp4")})
    item = ready_item()
    reviews.add(item)
    svc = service(repos)

    svc.reconcile_once()

    loaded = reviews.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.FAILED
    assert loaded.error == "the rendered file is missing"


def test_failed_render_keeps_error(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    add_render(repos, status=JobStatus.FAILED, error="ffmpeg crashed")
    item = ready_item()
    reviews.add(item)
    svc = service(repos)

    svc.reconcile_once()

    loaded = reviews.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.FAILED
    assert loaded.error == "ffmpeg crashed"


def test_approve_ready_export_marks_exported(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    output = str(path)
    item = ready_item(status=ReviewStatus.READY, stage="rendered", export_path=output)
    reviews.add(item)
    svc = service(repos, clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": output}))

    approved = svc.approve(item.id)

    assert approved.status is ReviewStatus.EXPORTED
    assert approved.approved_version == 1
    assert approved.exported_at is not None


def test_approval_exports_but_never_uploads(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    output = str(path)
    item = ready_item(status=ReviewStatus.READY, stage="rendered", export_path=output)
    reviews.add(item)
    publish = FakePublish()
    svc = service(
        repos,
        clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": output}),
        publish=publish,
    )

    approved = svc.approve(item.id)
    svc.reconcile_once()

    assert approved.status is ReviewStatus.EXPORTED
    loaded = reviews.get(item.id)
    assert loaded is not None and loaded.status is ReviewStatus.EXPORTED
    # Approval only prepares the file. Uploading stays a separate, confirmed action.
    assert publish.records == []


def test_approve_stale_export_rerenders(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip(version=2, end_s=12.0)
    path = keyed_file(tmp_path, clip(version=1))
    output = str(path)
    item = ready_item(status=ReviewStatus.READY, stage="rendered", export_path=output)
    reviews.add(item)
    clips = FakeClips()
    svc = service(
        repos,
        clips=clips,
        clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": output}),
    )

    approved = svc.approve(item.id)

    assert approved.status is ReviewStatus.APPROVED
    assert approved.approved_version == 2
    assert [item_id for item_id, _path in clips.renders] == ["clip-1"]
    assert approved.render_job_id == "render-clip-1"


def test_reject_and_reopen_keep_user_decision(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    item = ready_item(
        status=ReviewStatus.READY, stage="rendered", export_path=str(path)
    )
    reviews.add(item)
    svc = service(repos, clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}))

    rejected = svc.reject(item.id, note="not funny")
    assert rejected.status is ReviewStatus.REJECTED
    assert rejected.note == "not funny"

    with pytest.raises(ConflictError):
        svc.approve(item.id)

    reopened = svc.reopen(item.id)
    assert reopened.status is ReviewStatus.READY
    assert reopened.note == "not funny"


def test_retry_failed_item_reuses_existing_file(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    item = ready_item(
        status=ReviewStatus.FAILED, stage="failed", export_path=str(path), error="boom"
    )
    reviews.add(item)
    svc = service(repos, clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}))

    retried = svc.retry_item(item.id)

    assert retried.status is ReviewStatus.READY
    assert retried.error is None


def test_track_manual_shorts_adds_them_to_the_queue(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    queued = Job(
        type=JobType.RENDER,
        project_id=PROJECT,
        payload={"clip_id": "clip-1"},
        id="render-manual",
    )
    svc = service(repos, clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}))

    assert svc.track([source], [queued]) == 1
    item = reviews.get_by_clip("clip-1")
    assert item is not None
    assert item.status is ReviewStatus.PROCESSING
    assert item.render_job_id == "render-manual"

    # A second tracking pass updates the same row instead of making a duplicate.
    assert svc.track([source], []) == 0
    loaded = reviews.get_by_clip("clip-1")
    assert loaded is not None and loaded.status is ReviewStatus.READY


def test_edit_after_approval_invalidates_and_keeps_file(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip(version=2, end_s=12.0)
    path = keyed_file(tmp_path, source)
    item = ready_item(
        status=ReviewStatus.APPROVED,
        stage="exported",
        clip_version=1,
        approved_version=1,
        approved_at=utcnow(),
        export_path=str(path),
    )
    reviews.add(item)
    svc = service(repos, clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}))

    svc.reconcile_once()

    loaded = reviews.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.READY
    assert loaded.approved_version is None
    assert loaded.approved_at is None
    assert loaded.clip_version == 2
    assert Path(str(loaded.export_path)).is_file()


def test_verified_publish_becomes_published(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    record = {
        "id": "publish-1",
        "kind": "clip",
        "source_id": "clip-1",
        "status": "done",
        "video_id": "yt-123",
        "file_path": str(path),
        "file_key": file_key(path),
        "published_at": utcnow().isoformat(),
    }
    item = ready_item(status=ReviewStatus.EXPORTED, stage="exported", export_path=str(path))
    reviews.add(item)
    svc = service(
        repos,
        clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}),
        publish=FakePublish([record]),
    )

    svc.reconcile_once()

    loaded = reviews.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.PUBLISHED
    assert loaded.publish_id == "publish-1"
    assert loaded.published_at is not None


def test_publish_from_the_manual_path_updates_a_ready_item(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    record = {
        "id": "publish-1",
        "kind": "clip",
        "source_id": "clip-1",
        "status": "done",
        "video_id": "yt-123",
        "file_path": str(path),
        "file_key": file_key(path),
        "published_at": utcnow().isoformat(),
    }
    item = ready_item(status=ReviewStatus.READY, stage="rendered", export_path=str(path))
    reviews.add(item)
    svc = service(
        repos,
        clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}),
        publish=FakePublish([record]),
    )

    svc.reconcile_once()

    loaded = reviews.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.PUBLISHED
    assert loaded.publish_id == "publish-1"


def test_publish_with_changed_file_is_not_verified(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    record = {
        "id": "publish-1",
        "kind": "clip",
        "source_id": "clip-1",
        "status": "done",
        "video_id": "yt-123",
        "file_path": str(path),
        "file_key": "0:0",
        "published_at": utcnow().isoformat(),
    }
    item = ready_item(status=ReviewStatus.EXPORTED, stage="exported", export_path=str(path))
    reviews.add(item)
    svc = service(
        repos,
        clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}),
        publish=FakePublish([record]),
    )

    svc.reconcile_once()

    loaded = reviews.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.EXPORTED


def test_queue_project_imports_existing_rendered_shorts(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    svc = service(
        repos,
        clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(path)}),
        queries=FakeQueries([(source, str(path))]),
    )

    assert svc.queue_project(PROJECT) == 1
    item = reviews.get_by_clip(source.id)
    assert item is not None
    assert item.status is ReviewStatus.READY
    assert item.export_path == str(path)
    assert svc.queue_project(PROJECT) == 0  # already queued


def test_queue_project_keeps_a_verified_publish_out_of_review(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    path = keyed_file(tmp_path, source)
    record = {
        "id": "publish-1",
        "kind": "clip",
        "source_id": source.id,
        "status": "done",
        "video_id": "yt-123",
        "file_path": str(path),
        "file_key": file_key(path),
        "published_at": utcnow().isoformat(),
    }
    svc = service(
        repos,
        clip_repo=FakeClipRepo({source.id: source}, {source.id: str(path)}),
        queries=FakeQueries([(source, str(path))]),
        publish=FakePublish([record]),
    )

    assert svc.queue_project(PROJECT) == 1
    item = reviews.get_by_clip(source.id)
    assert item is not None
    assert item.status is ReviewStatus.PUBLISHED
    assert item.publish_id == "publish-1"


def test_queue_project_skips_a_missing_export(
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    source = clip()
    missing = tmp_path / "gone.mp4"
    svc = service(
        repos,
        clip_repo=FakeClipRepo({"clip-1": source}, {"clip-1": str(missing)}),
        queries=FakeQueries([(source, str(missing))]),
    )

    assert svc.queue_project(PROJECT) == 0
    assert reviews.get_by_clip(source.id) is None


def test_backfill_publishes_only_with_proof(
    db: SqliteDatabase,
    tmp_path: Path,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    db.conn.execute(
        "INSERT INTO clips (id, project_id, asset_id, title, edl, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "clip-2",
            PROJECT,
            "asset-1",
            "Clip two",
            "{}",
            utcnow().isoformat(),
            utcnow().isoformat(),
        ),
    )
    published = clip("clip-1")
    pending = clip("clip-2")
    published_path = exported_file(tmp_path, "published.mp4")
    pending_path = exported_file(tmp_path, "pending.mp4")
    record = {
        "id": "publish-1",
        "kind": "clip",
        "source_id": "clip-1",
        "status": "done",
        "video_id": "yt-123",
        "file_path": str(published_path),
        "file_key": file_key(published_path),
        "published_at": utcnow().isoformat(),
    }
    queries = FakeQueries(
        [(published, str(published_path)), (pending, str(pending_path))]
    )
    svc = service(
        repos,
        queries=queries,
        clip_repo=FakeClipRepo(
            {"clip-1": published, "clip-2": pending},
            {"clip-1": str(published_path), "clip-2": str(pending_path)},
        ),
        publish=FakePublish([record]),
    )

    assert svc.backfill() == 2

    first = reviews.get_by_clip("clip-1")
    second = reviews.get_by_clip("clip-2")
    assert first is not None and first.status is ReviewStatus.PUBLISHED
    assert first.publish_id == "publish-1"
    assert second is not None and second.status is ReviewStatus.READY
    assert second.export_path == str(pending_path)
    assert svc.backfill() == 0
