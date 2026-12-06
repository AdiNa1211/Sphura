from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from sphura.domain.models import (
    ReviewItem,
    ReviewStatus,
    Workflow,
    WorkflowStage,
    WorkflowStatus,
    utcnow,
)
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase

_WORKFLOW_COLUMNS = (
    "id",
    "project_id",
    "source_path",
    "status",
    "stage",
    "selection",
    "options",
    "analyze_job_id",
    "error",
    "created_at",
    "updated_at",
    "finished_at",
)

_REVIEW_COLUMNS = (
    "id",
    "workflow_id",
    "project_id",
    "clip_id",
    "candidate_id",
    "title",
    "style",
    "status",
    "stage",
    "render_job_id",
    "export_path",
    "publish_id",
    "clip_version",
    "approved_version",
    "error",
    "note",
    "approved_at",
    "rejected_at",
    "exported_at",
    "published_at",
    "created_at",
    "updated_at",
)

_JSON_COLUMNS = frozenset({"options"})


def _value(column: str, value: Any) -> Any:
    if column in _JSON_COLUMNS:
        return json.dumps(value or {}, ensure_ascii=False)
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _workflow_row(row: Any) -> Workflow:
    return Workflow(
        id=row["id"],
        project_id=row["project_id"],
        source_path=row["source_path"],
        selection=row["selection"],
        status=WorkflowStatus(row["status"]),
        stage=WorkflowStage(row["stage"] or WorkflowStage.INGESTING.value),
        options=json.loads(row["options"] or "{}"),
        analyze_job_id=row["analyze_job_id"],
        error=row["error"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
    )


def _review_row(row: Any) -> ReviewItem:
    return ReviewItem(
        id=row["id"],
        workflow_id=row["workflow_id"],
        project_id=row["project_id"],
        clip_id=row["clip_id"],
        candidate_id=row["candidate_id"],
        title=row["title"],
        style=row["style"],
        status=ReviewStatus(row["status"]),
        stage=row["stage"],
        render_job_id=row["render_job_id"],
        export_path=row["export_path"],
        publish_id=row["publish_id"],
        clip_version=row["clip_version"],
        approved_version=row["approved_version"],
        error=row["error"],
        note=row["note"],
        approved_at=datetime.fromisoformat(row["approved_at"]) if row["approved_at"] else None,
        rejected_at=datetime.fromisoformat(row["rejected_at"]) if row["rejected_at"] else None,
        exported_at=datetime.fromisoformat(row["exported_at"]) if row["exported_at"] else None,
        published_at=datetime.fromisoformat(row["published_at"]) if row["published_at"] else None,
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


class SqliteWorkflowRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def add(self, workflow: Workflow) -> None:
        marks = ", ".join("?" * len(_WORKFLOW_COLUMNS))
        self._db.conn.execute(
            f"INSERT INTO workflows ({', '.join(_WORKFLOW_COLUMNS)}) VALUES ({marks})",
            [_value(c, getattr(workflow, c)) for c in _WORKFLOW_COLUMNS],
        )

    def get(self, workflow_id: str) -> Workflow | None:
        row = self._db.conn.execute(
            "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
        ).fetchone()
        return _workflow_row(row) if row else None

    def processing_for_project(self, project_id: str) -> Workflow | None:
        row = self._db.conn.execute(
            "SELECT * FROM workflows WHERE project_id = ? AND status = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (project_id, WorkflowStatus.PROCESSING.value),
        ).fetchone()
        return _workflow_row(row) if row else None

    def list_recent(self, limit: int = 50) -> list[Workflow]:
        rows = self._db.conn.execute(
            "SELECT * FROM workflows ORDER BY created_at DESC LIMIT ?", (max(1, limit),)
        ).fetchall()
        return [_workflow_row(row) for row in rows]

    def list_processing(self, limit: int = 50) -> list[Workflow]:
        rows = self._db.conn.execute(
            "SELECT * FROM workflows WHERE status = ? ORDER BY created_at LIMIT ?",
            (WorkflowStatus.PROCESSING.value, max(1, limit)),
        ).fetchall()
        return [_workflow_row(row) for row in rows]

    def update(self, workflow: Workflow) -> None:
        workflow.updated_at = utcnow()
        assignments = ", ".join(f"{c} = ?" for c in _WORKFLOW_COLUMNS if c != "id")
        with self._db.tx() as conn:
            conn.execute(
                f"UPDATE workflows SET {assignments} WHERE id = ?",
                [
                    *(_value(c, getattr(workflow, c)) for c in _WORKFLOW_COLUMNS if c != "id"),
                    workflow.id,
                ],
            )

    def transition(
        self,
        workflow_id: str,
        expected: WorkflowStatus | tuple[WorkflowStatus, ...],
        **changes: object,
    ) -> bool:
        wanted = (expected,) if isinstance(expected, WorkflowStatus) else expected
        unknown = set(changes) - set(_WORKFLOW_COLUMNS)
        if unknown:
            raise ValueError(f"unknown workflow columns: {', '.join(sorted(unknown))}")
        changes.setdefault("updated_at", utcnow())
        assignments = ", ".join(f"{c} = ?" for c in changes)
        marks = ", ".join("?" * len(wanted))
        with self._db.tx() as conn:
            cur = conn.execute(
                f"UPDATE workflows SET {assignments} "
                f"WHERE id = ? AND status IN ({marks})",
                [
                    *(_value(c, value) for c, value in changes.items()),
                    workflow_id,
                    *(s.value for s in wanted),
                ],
            )
            return cur.rowcount > 0


class SqliteReviewRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def add(self, item: ReviewItem) -> None:
        marks = ", ".join("?" * len(_REVIEW_COLUMNS))
        self._db.conn.execute(
            f"INSERT INTO review_items ({', '.join(_REVIEW_COLUMNS)}) VALUES ({marks})",
            [_value(c, getattr(item, c)) for c in _REVIEW_COLUMNS],
        )

    def get(self, item_id: str) -> ReviewItem | None:
        row = self._db.conn.execute(
            "SELECT * FROM review_items WHERE id = ?", (item_id,)
        ).fetchone()
        return _review_row(row) if row else None

    def get_by_clip(self, clip_id: str) -> ReviewItem | None:
        row = self._db.conn.execute(
            "SELECT * FROM review_items WHERE clip_id = ?", (clip_id,)
        ).fetchone()
        return _review_row(row) if row else None

    def update(self, item: ReviewItem) -> None:
        item.updated_at = utcnow()
        assignments = ", ".join(f"{c} = ?" for c in _REVIEW_COLUMNS if c != "id")
        with self._db.tx() as conn:
            conn.execute(
                f"UPDATE review_items SET {assignments} WHERE id = ?",
                [
                    *(_value(c, getattr(item, c)) for c in _REVIEW_COLUMNS if c != "id"),
                    item.id,
                ],
            )

    def list(
        self,
        project_id: str | None = None,
        statuses: set[ReviewStatus] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ReviewItem]:
        where: list[str] = []
        args: list[Any] = []
        if project_id:
            where.append("project_id = ?")
            args.append(project_id)
        if statuses:
            marks = ", ".join("?" * len(statuses))
            where.append(f"status IN ({marks})")
            args.extend(s.value for s in statuses)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self._db.conn.execute(
            f"SELECT * FROM review_items {clause} "
            "ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
            [*args, max(1, limit), max(0, offset)],
        ).fetchall()
        return [_review_row(row) for row in rows]

    def counts(self, project_id: str | None = None) -> dict[ReviewStatus, int]:
        counts = {status: 0 for status in ReviewStatus}
        if project_id:
            rows = self._db.conn.execute(
                "SELECT status, COUNT(*) AS n FROM review_items WHERE project_id = ? "
                "GROUP BY status",
                (project_id,),
            ).fetchall()
        else:
            rows = self._db.conn.execute(
                "SELECT status, COUNT(*) AS n FROM review_items GROUP BY status"
            ).fetchall()
        for row in rows:
            counts[ReviewStatus(row["status"])] = int(row["n"])
        return counts

    def transition(
        self,
        item_id: str,
        expected: ReviewStatus | tuple[ReviewStatus, ...],
        **changes: object,
    ) -> bool:
        wanted = (expected,) if isinstance(expected, ReviewStatus) else expected
        unknown = set(changes) - set(_REVIEW_COLUMNS)
        if unknown:
            raise ValueError(f"unknown review columns: {', '.join(sorted(unknown))}")
        changes.setdefault("updated_at", utcnow())
        assignments = ", ".join(f"{c} = ?" for c in changes)
        marks = ", ".join("?" * len(wanted))
        with self._db.tx() as conn:
            cur = conn.execute(
                f"UPDATE review_items SET {assignments} "
                f"WHERE id = ? AND status IN ({marks})",
                [
                    *(_value(c, value) for c, value in changes.items()),
                    item_id,
                    *(s.value for s in wanted),
                ],
            )
            return cur.rowcount > 0
