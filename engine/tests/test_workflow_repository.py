from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from sphura.domain.models import (
    ReviewItem,
    ReviewStatus,
    Workflow,
    WorkflowStage,
    WorkflowStatus,
    utcnow,
)
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase
from sphura.infrastructure.persistence.sqlite.reviews import (
    SqliteReviewRepository,
    SqliteWorkflowRepository,
)


@pytest.fixture()
def db(tmp_path: Path) -> SqliteDatabase:
    database = SqliteDatabase(tmp_path / "sphura.db")
    database.conn.execute(
        "INSERT INTO projects (id, name, mode, status, created_at) VALUES (?, ?, ?, ?, ?)",
        ("proj-1", "Test stream", "auto", "ready", utcnow().isoformat()),
    )
    database.conn.execute(
        "INSERT INTO media_assets (id, project_id, source_uri, storage_kind, container, "
        "size_bytes, fingerprint, original_name, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "asset-1",
            "proj-1",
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
            "proj-1",
            "asset-1",
            "Clip one",
            "{}",
            utcnow().isoformat(),
            utcnow().isoformat(),
        ),
    )
    return database


def workflow(**changes: object) -> Workflow:
    values: dict[str, object] = {
        "project_id": "proj-1",
        "source_path": "D:/stream.mp4",
        "selection": "shorts",
        "stage": WorkflowStage.ANALYZING,
        "options": {"top": 4, "styles": ["meme"]},
    }
    values.update(changes)
    return Workflow(**values)  # type: ignore[arg-type]


def review(**changes: object) -> ReviewItem:
    values: dict[str, object] = {
        "project_id": "proj-1",
        "workflow_id": None,
        "clip_id": "clip-1",
        "candidate_id": "cand-1",
        "title": "Clip one",
        "style": "meme",
        "status": ReviewStatus.PROCESSING,
        "stage": "queued",
        "clip_version": 1,
    }
    values.update(changes)
    return ReviewItem(**values)  # type: ignore[arg-type]


def test_migration_creates_workflow_and_review_tables(db: SqliteDatabase) -> None:
    version = db.conn.execute("PRAGMA user_version").fetchone()[0]
    assert version >= 13
    tables = {
        row["name"]
        for row in db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    assert {"workflows", "review_items"} <= tables


def test_workflow_round_trip_and_processing_lookup(db: SqliteDatabase) -> None:
    repo = SqliteWorkflowRepository(db)
    run = workflow()
    repo.add(run)

    loaded = repo.get(run.id)
    assert loaded is not None
    assert loaded.status is WorkflowStatus.PROCESSING
    assert loaded.stage is WorkflowStage.ANALYZING
    assert loaded.options == {"top": 4, "styles": ["meme"]}
    assert repo.processing_for_project("proj-1") is not None

    assert repo.transition(run.id, WorkflowStatus.PROCESSING, status=WorkflowStatus.REVIEW)
    assert repo.processing_for_project("proj-1") is None
    loaded = repo.get(run.id)
    assert loaded is not None and loaded.status is WorkflowStatus.REVIEW
    assert repo.list_recent()[0].id == run.id


def test_workflow_transition_is_conditional(db: SqliteDatabase) -> None:
    repo = SqliteWorkflowRepository(db)
    run = workflow()
    repo.add(run)

    assert not repo.transition(run.id, WorkflowStatus.FAILED, status=WorkflowStatus.REVIEW)
    assert repo.transition(run.id, WorkflowStatus.PROCESSING, status=WorkflowStatus.REVIEW)
    assert not repo.transition(run.id, WorkflowStatus.PROCESSING, status=WorkflowStatus.FAILED)


def test_review_round_trip_filters_and_counts(db: SqliteDatabase) -> None:
    repo = SqliteReviewRepository(db)
    item = review()
    repo.add(item)

    loaded = repo.get(item.id)
    assert loaded is not None
    assert loaded.status is ReviewStatus.PROCESSING
    assert loaded.clip_version == 1
    assert repo.get_by_clip("clip-1") is not None

    assert repo.transition(
        item.id, ReviewStatus.PROCESSING, status=ReviewStatus.READY, stage="rendered"
    )
    loaded = repo.get(item.id)
    assert loaded is not None and loaded.status is ReviewStatus.READY
    assert repo.list(statuses={ReviewStatus.READY})[0].id == item.id
    assert repo.list(statuses={ReviewStatus.FAILED}) == []
    assert repo.list(project_id="other") == []

    counts = repo.counts()
    assert counts[ReviewStatus.READY] == 1
    assert counts[ReviewStatus.PUBLISHED] == 0
    assert repo.counts("proj-1")[ReviewStatus.READY] == 1


def test_review_clip_is_unique_and_survives_clip_delete(db: SqliteDatabase) -> None:
    repo = SqliteReviewRepository(db)
    item = review()
    repo.add(item)

    with pytest.raises(sqlite3.IntegrityError):
        repo.add(review(clip_id="clip-1", title="Duplicate"))

    db.conn.execute("DELETE FROM clips WHERE id = ?", ("clip-1",))
    loaded = repo.get(item.id)
    assert loaded is not None
    assert loaded.clip_id is None
    assert loaded.title == "Clip one"


def test_review_transition_is_conditional(db: SqliteDatabase) -> None:
    repo = SqliteReviewRepository(db)
    item = review()
    repo.add(item)

    assert not repo.transition(item.id, ReviewStatus.READY, status=ReviewStatus.APPROVED)
    assert repo.transition(item.id, ReviewStatus.PROCESSING, status=ReviewStatus.FAILED)
    assert not repo.transition(item.id, ReviewStatus.PROCESSING, status=ReviewStatus.READY)
