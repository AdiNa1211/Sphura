from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from sphura.domain.models import new_id, utcnow
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase

# exporting: the Short changed since its last export (start/end screens, cuts...), so it is
# exported again before the upload: YouTube always gets the Short as it is now
ACTIVE = ("exporting", "queued", "uploading", "processing", "finishing")
_JSON = ("meta", "warnings", "stats")


@dataclass(slots=True)
class Publish:
    kind: str
    source_id: str
    file_path: str
    file_key: str
    title: str
    meta: dict[str, Any]
    status: str = "queued"
    step: str = ""
    progress: float = 0.0
    size_bytes: int = 0
    sent_bytes: int = 0
    session_uri: str | None = None
    video_id: str | None = None
    channel_id: str = ""
    channel_title: str = ""
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=lambda: utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: utcnow().isoformat())
    published_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_COLS = [f.name for f in fields(Publish)]


def _row(r: Any) -> Publish:
    d = dict(r)
    for k in _JSON:
        d[k] = json.loads(d[k] or ("[]" if k == "warnings" else "{}"))
    return Publish(**d)


def _db(k: str, v: Any) -> Any:
    return json.dumps(v) if k in _JSON else v


class SqlitePublishRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def add(self, p: Publish) -> None:
        with self._db.tx() as c:
            marks = ", ".join("?" * len(_COLS))
            c.execute(
                f"INSERT INTO publishes ({', '.join(_COLS)}) VALUES ({marks})",
                [_db(k, getattr(p, k)) for k in _COLS],
            )

    def update(self, p: Publish, **changes: Any) -> None:
        changes["updated_at"] = utcnow().isoformat()
        for k, v in changes.items():
            setattr(p, k, v)
        with self._db.tx() as c:
            c.execute(
                f"UPDATE publishes SET {', '.join(f'{k}=?' for k in changes)} WHERE id=?",
                [*(_db(k, v) for k, v in changes.items()), p.id],
            )

    def get(self, pid: str) -> Publish | None:
        r = self._db.conn.execute("SELECT * FROM publishes WHERE id=?", (pid,)).fetchone()
        return _row(r) if r else None

    def all(self) -> list[Publish]:
        rows = self._db.conn.execute("SELECT * FROM publishes ORDER BY created_at DESC")
        return [_row(r) for r in rows.fetchall()]

    def of_source(self, kind: str, source_id: str) -> list[Publish]:
        rows = self._db.conn.execute(
            "SELECT * FROM publishes WHERE kind=? AND source_id=? ORDER BY created_at DESC",
            (kind, source_id),
        )
        return [_row(r) for r in rows.fetchall()]

    def interrupted(self) -> list[Publish]:
        q = f"SELECT * FROM publishes WHERE status IN ({', '.join('?' * len(ACTIVE))})"
        return [_row(r) for r in self._db.conn.execute(q, ACTIVE).fetchall()]
