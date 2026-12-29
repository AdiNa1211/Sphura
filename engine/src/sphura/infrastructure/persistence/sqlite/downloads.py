from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

from sphura.domain.models import new_id, utcnow
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase

ACTIVE = ("queued", "downloading", "paused")


@dataclass(slots=True)
class Download:
    video_id: str
    url: str
    title: str
    quality: str
    channel: str = ""
    duration_s: float = 0.0
    thumbnail_url: str = ""
    thumbnail_path: str | None = None
    playlist_title: str | None = None
    status: str = "queued"
    progress: float = 0.0
    error: str | None = None
    file_path: str | None = None
    size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    project_id: str | None = None
    workflow: int = 0  # when it is downloaded: 1 analyse and make Shorts, 2 analyse only
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=lambda: utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: utcnow().isoformat())
    completed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_COLS = [f.name for f in fields(Download)]


class SqliteDownloadRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def add(self, d: Download) -> None:
        marks = ", ".join("?" * len(_COLS))
        with self._db.tx() as c:
            c.execute(
                f"INSERT INTO downloads ({', '.join(_COLS)}) VALUES ({marks})",
                [getattr(d, k) for k in _COLS],
            )

    def update(self, d: Download, **changes: Any) -> None:
        changes["updated_at"] = utcnow().isoformat()
        for k, v in changes.items():
            setattr(d, k, v)
        with self._db.tx() as c:
            c.execute(
                f"UPDATE downloads SET {', '.join(f'{k}=?' for k in changes)} WHERE id=?",
                [*changes.values(), d.id],
            )

    def get(self, download_id: str) -> Download | None:
        row = self._db.conn.execute("SELECT * FROM downloads WHERE id=?", (download_id,)).fetchone()
        return Download(**dict(row)) if row else None

    def all(self) -> list[Download]:
        rows = self._db.conn.execute("SELECT * FROM downloads ORDER BY created_at").fetchall()
        return [Download(**dict(r)) for r in rows]

    def by_video(self, video_id: str) -> list[Download]:
        rows = self._db.conn.execute("SELECT * FROM downloads WHERE video_id=?", (video_id,))
        return [Download(**dict(r)) for r in rows.fetchall()]

    def delete(self, download_id: str) -> None:
        with self._db.tx() as c:
            c.execute("DELETE FROM downloads WHERE id=?", (download_id,))

    def activity(self, project_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Per stream: its analyses and unfinished jobs (all the cards read) and whether any current
        Short has an export. Two queries for the whole library instead of several per card."""
        out: dict[str, dict[str, Any]] = {p: {"jobs": [], "shorts": False} for p in project_ids}
        if not project_ids:
            return out
        marks = ", ".join("?" * len(project_ids))
        for r in self._db.conn.execute(
            f"SELECT project_id, type, status, progress, created_at FROM jobs"
            f" WHERE project_id IN ({marks})"
            " AND (type = 'analyze' OR status IN ('queued', 'running')) ORDER BY created_at",
            project_ids,
        ):
            out[r["project_id"]]["jobs"].append(dict(r))
        for r in self._db.conn.execute(
            f"SELECT DISTINCT c.project_id FROM clips c WHERE c.project_id IN ({marks})"
            " AND c.output_path IS NOT NULL AND c.output_path != ''"
            " AND (substr(c.candidate_id, 1, 5) = 'lore:'"
            " OR c.candidate_id IN (SELECT id FROM candidates WHERE project_id = c.project_id))",
            project_ids,
        ):
            out[r["project_id"]]["shorts"] = True
        return out

    def interrupted_to_queued(self) -> int:
        """After a crash or restart, downloads that were running resume from where they were."""
        with self._db.tx() as c:
            return c.execute(
                "UPDATE downloads SET status='queued' WHERE status='downloading'"
            ).rowcount
