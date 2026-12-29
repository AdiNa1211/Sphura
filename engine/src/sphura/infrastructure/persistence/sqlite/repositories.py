from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any

from sphura.domain.clip_codec import clip_from_dict, clip_to_dict
from sphura.domain.models import (
    AudioStream,
    Clip,
    Container,
    EditingMode,
    HighlightCandidate,
    Job,
    JobStatus,
    JobType,
    MediaAsset,
    MediaInfo,
    Project,
    ProjectStatus,
    StorageKind,
    TimeRange,
    VideoStream,
    utcnow,
)
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase
from sphura.pipeline.candidate_map import Span, match_spans
from sphura.pipeline.judge import judgement_from_dict, judgement_to_dict
from sphura.pipeline.preferences import Rating


def _ts(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def _media_info_to_json(info: MediaInfo | None) -> str | None:
    return json.dumps(asdict(info)) if info else None


def _media_info_from_json(s: str | None) -> MediaInfo | None:
    if not s:
        return None
    d: dict[str, Any] = json.loads(s)
    return MediaInfo(
        duration_s=d["duration_s"],
        video=tuple(VideoStream(**v) for v in d["video"]),
        audio=tuple(AudioStream(**a) for a in d["audio"]),
        format_name=d["format_name"],
        bit_rate=d.get("bit_rate"),
    )


class SqliteProjectRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    @staticmethod
    def _row(r: sqlite3.Row) -> Project:
        return Project(
            id=r["id"],
            name=r["name"],
            mode=EditingMode(r["mode"]),
            status=ProjectStatus(r["status"]),
            created_at=datetime.fromisoformat(r["created_at"]),
        )

    def add(self, project: Project) -> None:
        self._db.conn.execute(
            "INSERT INTO projects (id, name, mode, status, created_at) VALUES (?, ?, ?, ?, ?)",
            (project.id, project.name, project.mode, project.status, _ts(project.created_at)),
        )

    def get(self, project_id: str) -> Project | None:
        r = self._db.conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row(r) if r else None

    def list(self, limit: int = 100) -> list[Project]:
        rows = self._db.conn.execute(
            "SELECT * FROM projects ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._row(r) for r in rows]

    def update(self, project: Project) -> None:
        self._db.conn.execute(
            "UPDATE projects SET name = ?, mode = ?, status = ? WHERE id = ?",
            (project.name, project.mode, project.status, project.id),
        )


class SqliteMediaAssetRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    @staticmethod
    def _row(r: sqlite3.Row) -> MediaAsset:
        return MediaAsset(
            id=r["id"],
            project_id=r["project_id"],
            source_uri=r["source_uri"],
            storage_kind=StorageKind(r["storage_kind"]),
            container=Container(r["container"]),
            size_bytes=r["size_bytes"],
            fingerprint=r["fingerprint"],
            original_name=r["original_name"],
            sha256=r["sha256"],
            media_info=_media_info_from_json(r["media_info"]),
            created_at=datetime.fromisoformat(r["created_at"]),
        )

    def add(self, asset: MediaAsset) -> None:
        self._db.conn.execute(
            """INSERT INTO media_assets (id, project_id, source_uri, storage_kind, container,
                 size_bytes, fingerprint, original_name, sha256, media_info, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                asset.id,
                asset.project_id,
                asset.source_uri,
                asset.storage_kind,
                asset.container,
                asset.size_bytes,
                asset.fingerprint,
                asset.original_name,
                asset.sha256,
                _media_info_to_json(asset.media_info),
                _ts(asset.created_at),
            ),
        )

    def get(self, asset_id: str) -> MediaAsset | None:
        r = self._db.conn.execute("SELECT * FROM media_assets WHERE id = ?", (asset_id,)).fetchone()
        return self._row(r) if r else None

    def list_for_project(self, project_id: str) -> list[MediaAsset]:
        rows = self._db.conn.execute(
            "SELECT * FROM media_assets WHERE project_id = ? ORDER BY created_at", (project_id,)
        ).fetchall()
        return [self._row(r) for r in rows]

    def find_by_fingerprint(self, fingerprint: str) -> list[MediaAsset]:
        rows = self._db.conn.execute(
            "SELECT * FROM media_assets WHERE fingerprint = ?", (fingerprint,)
        ).fetchall()
        return [self._row(r) for r in rows]

    def update(self, asset: MediaAsset) -> None:
        self._db.conn.execute(
            "UPDATE media_assets SET source_uri = ?, sha256 = ?, media_info = ? WHERE id = ?",
            (asset.source_uri, asset.sha256, _media_info_to_json(asset.media_info), asset.id),
        )


class SqliteJobRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    @staticmethod
    def _row(r: sqlite3.Row) -> Job:
        return Job(
            id=r["id"],
            project_id=r["project_id"],
            type=JobType(r["type"]),
            status=JobStatus(r["status"]),
            stage=r["stage"],
            progress=r["progress"],
            payload=json.loads(r["payload"]),
            result=json.loads(r["result"]) if r["result"] else None,
            error=r["error"],
            attempts=r["attempts"],
            created_at=datetime.fromisoformat(r["created_at"]),
            started_at=_dt(r["started_at"]),
            finished_at=_dt(r["finished_at"]),
        )

    def add(self, job: Job) -> None:
        self._db.conn.execute(
            """INSERT INTO jobs (id, project_id, type, status, stage, progress, payload, result,
                 error, attempts, created_at, started_at, finished_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                job.id,
                job.project_id,
                job.type,
                job.status,
                job.stage,
                job.progress,
                json.dumps(job.payload),
                json.dumps(job.result) if job.result is not None else None,
                job.error,
                job.attempts,
                _ts(job.created_at),
                _ts(job.started_at),
                _ts(job.finished_at),
            ),
        )

    def get(self, job_id: str) -> Job | None:
        r = self._db.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row(r) if r else None

    def status_of(self, job_id: str) -> JobStatus | None:
        r = self._db.conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return JobStatus(r["status"]) if r else None

    def list_for_project(self, project_id: str) -> list[Job]:
        rows = self._db.conn.execute(
            "SELECT * FROM jobs WHERE project_id = ? ORDER BY created_at", (project_id,)
        ).fetchall()
        return [self._row(r) for r in rows]

    def recent(self, since: datetime) -> list[Job]:
        """Unfinished jobs plus those that finished after `since`, oldest first."""
        # UNION lets each half use its own index (status, finished_at) instead of a scan
        rows = self._db.conn.execute(
            "SELECT * FROM jobs WHERE status IN ('queued', 'running') "
            "UNION SELECT * FROM jobs WHERE finished_at >= ? ORDER BY created_at",
            (_ts(since),),
        ).fetchall()
        return [self._row(r) for r in rows]

    def update(self, job: Job) -> None:
        self._db.conn.execute(
            """UPDATE jobs SET status = ?, stage = ?, progress = ?, result = ?, error = ?,
                 attempts = ?, started_at = ?, finished_at = ?, heartbeat_at = ?
               WHERE id = ?""",
            (
                job.status,
                job.stage,
                job.progress,
                json.dumps(job.result) if job.result is not None else None,
                job.error,
                job.attempts,
                _ts(job.started_at),
                _ts(job.finished_at),
                _ts(utcnow()),
                job.id,
            ),
        )

    def claim_next(self, previews_only: bool = False, exports_only: bool = False) -> Job | None:
        now = _ts(utcnow())
        only = ""  # an export you asked for goes before renders for review
        if previews_only or exports_only:
            only = "AND type = 'render' AND coalesce(json_extract(payload, '$.draft'), 0) = "
            only += "1" if previews_only else "0"
        with self._db.tx() as c:
            r = c.execute(
                f"""UPDATE jobs SET status = 'running', started_at = ?, heartbeat_at = ?,
                     attempts = attempts + 1
                   WHERE id = (SELECT id FROM jobs WHERE status = 'queued' {only}
                               ORDER BY coalesce(json_extract(payload, '$.deliver'), 0) DESC,
                                        created_at LIMIT 1)
                   RETURNING *""",
                (now, now),
            ).fetchone()
        return self._row(r) if r else None

    def heartbeat(self, job_id: str) -> None:
        self._db.conn.execute(
            "UPDATE jobs SET heartbeat_at = ? WHERE id = ?", (_ts(utcnow()), job_id)
        )

    def update_progress(self, job_id: str, stage: str | None, progress: float) -> None:
        self._db.conn.execute(
            "UPDATE jobs SET stage = ?, progress = ?, heartbeat_at = ? WHERE id = ?",
            (stage, progress, _ts(utcnow()), job_id),
        )

    def try_cancel(self, job_id: str) -> bool:
        cur = self._db.conn.execute(
            """UPDATE jobs SET status = 'cancelled', finished_at = ?
               WHERE id = ? AND status IN ('queued', 'running')""",
            (_ts(utcnow()), job_id),
        )
        return cur.rowcount == 1

    def stop_interrupted(self, types: tuple[JobType, ...]) -> int:
        marks = ",".join("?" * len(types))
        cur = self._db.conn.execute(
            f"""UPDATE jobs SET status = 'cancelled', finished_at = ?
                WHERE status IN ('queued', 'running') AND type IN ({marks})""",
            (_ts(utcnow()), *(str(t) for t in types)),
        )
        return cur.rowcount

    def requeue_stale(self, older_than_s: float) -> int:
        cutoff = _ts(utcnow() - timedelta(seconds=older_than_s))
        cur = self._db.conn.execute(
            """UPDATE jobs SET status = 'queued', stage = NULL
               WHERE status = 'running' AND (heartbeat_at IS NULL OR heartbeat_at < ?)""",
            (cutoff,),
        )
        return cur.rowcount


KEPT_PREFIX = "kept:"  # clips whose moment could not be matched uniquely after a re-analysis


def _carry_over(c: Any, asset_id: str, candidates: list[HighlightCandidate]) -> dict[str, int]:
    """Point clips, queue items and Keep/Skip votes at their moment in the fresh analysis.
    A unique match moves them; a doubtful clip is marked `kept:` so nothing deletes it;
    no overlap leaves them alone."""
    rows = c.execute(
        "SELECT id, start_s, end_s, peak_s FROM candidates WHERE asset_id = ?", (asset_id,)
    ).fetchall()
    old = [Span(r["id"], r["start_s"], r["end_s"], r["peak_s"]) for r in rows]
    new = [Span(x.id, x.range.start_s, x.range.end_s, x.peak_s) for x in candidates]
    counts = {"mapped": 0, "ambiguous": 0, "gone": 0}
    matches = match_spans(old, new)
    for old_id, m in matches.items():
        if m.verdict == "mapped" and m.new_id:
            # Your Keep/Skip votes follow the moment too (a vote on the new id wins)
            c.execute(
                "UPDATE OR IGNORE feedback SET candidate_id = ? WHERE candidate_id = ?",
                (m.new_id, old_id),
            )
    for old_id, m in matches.items():
        clips = c.execute(
            "SELECT id, edl FROM clips WHERE asset_id = ? AND candidate_id = ?", (asset_id, old_id)
        ).fetchall()
        if not clips:
            continue
        counts[m.verdict] += len(clips)
        if m.verdict == "mapped" and m.new_id:
            for clip in clips:
                edl = json.loads(clip["edl"])
                edl["candidate_id"] = m.new_id
                c.execute(
                    "UPDATE clips SET candidate_id = ?, edl = ? WHERE id = ?",
                    (m.new_id, json.dumps(edl, ensure_ascii=False), clip["id"]),
                )
            c.execute(
                "UPDATE review_items SET candidate_id = ? WHERE candidate_id = ?",
                (m.new_id, old_id),
            )
        elif m.verdict == "ambiguous":
            c.execute(
                "UPDATE clips SET candidate_id = ? WHERE asset_id = ? AND candidate_id = ?",
                (KEPT_PREFIX + old_id, asset_id, old_id),
            )
    return counts


class SqliteCandidateRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def replace_for_asset(
        self, asset_id: str, candidates: list[HighlightCandidate]
    ) -> dict[str, int]:
        now = _ts(utcnow())
        with self._db.tx() as c:
            carried = _carry_over(c, asset_id, candidates)
            c.execute("DELETE FROM candidates WHERE asset_id = ?", (asset_id,))
            c.executemany(
                """INSERT INTO candidates (id, project_id, asset_id, start_s, end_s, peak_s,
                     signal_score, peak_score, drivers, features, judgement, compare_score,
                     created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        x.id,
                        x.project_id,
                        x.asset_id,
                        x.range.start_s,
                        x.range.end_s,
                        x.peak_s,
                        x.signal_score,
                        x.peak_score,
                        json.dumps(list(x.drivers)),
                        json.dumps(x.features),
                        json.dumps(judgement_to_dict(x.judgement)) if x.judgement else None,
                        x.compare_score,
                        now,
                    )
                    for x in candidates
                ],
            )
        return carried

    def list_for_project(self, project_id: str) -> list[HighlightCandidate]:
        rows = self._db.conn.execute(
            "SELECT * FROM candidates WHERE project_id = ? ORDER BY start_s", (project_id,)
        ).fetchall()
        return [
            HighlightCandidate(
                id=r["id"],
                project_id=r["project_id"],
                asset_id=r["asset_id"],
                range=TimeRange(r["start_s"], r["end_s"]),
                peak_s=r["peak_s"],
                signal_score=r["signal_score"],
                peak_score=r["peak_score"],
                drivers=tuple(json.loads(r["drivers"])),
                features=json.loads(r["features"]),
                judgement=judgement_from_dict(json.loads(r["judgement"]))
                if r["judgement"]
                else None,
                compare_score=r["compare_score"],
            )
            for r in rows
        ]


class SqliteClipRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def save(self, clip: Clip) -> None:
        now = _ts(utcnow())
        self._db.conn.execute(
            """INSERT INTO clips (id, project_id, asset_id, candidate_id, title, edl, version,
                 created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET title = excluded.title, edl = excluded.edl,
                 version = excluded.version, updated_at = excluded.updated_at""",
            (
                clip.id,
                clip.project_id,
                clip.asset_id,
                clip.candidate_id,
                clip.title,
                json.dumps(clip_to_dict(clip), ensure_ascii=False),
                clip.version,
                now,
                now,
            ),
        )

    def shelf(self, project_id: str | None = None) -> list[tuple[Clip, str | None, str]]:
        """Every clip (of one project, or all), newest first: clip, rendered file, made when."""
        where, args = ("WHERE project_id = ?", (project_id,)) if project_id else ("", ())
        rows = self._db.conn.execute(
            f"SELECT edl, output_path, created_at FROM clips {where} ORDER BY created_at DESC", args
        ).fetchall()
        return [(clip_from_dict(json.loads(r["edl"])), r["output_path"], r["created_at"])
                for r in rows]  # fmt: skip

    def titles(self, clip_ids: list[str]) -> dict[str, str]:
        """Titles only, from the column: no EDL decoding."""
        if not clip_ids:
            return {}
        marks = ", ".join("?" * len(clip_ids))
        rows = self._db.conn.execute(
            f"SELECT id, title FROM clips WHERE id IN ({marks})", clip_ids
        ).fetchall()
        return {r["id"]: r["title"] for r in rows}

    def get(self, clip_id: str) -> Clip | None:
        r = self._db.conn.execute("SELECT edl FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return clip_from_dict(json.loads(r["edl"])) if r else None

    def list_for_project(self, project_id: str) -> list[Clip]:
        rows = self._db.conn.execute(
            "SELECT edl FROM clips WHERE project_id = ? ORDER BY created_at", (project_id,)
        ).fetchall()
        return [clip_from_dict(json.loads(r["edl"])) for r in rows]

    def find_by_candidate(
        self,
        candidate_id: str,
        style: str | None = None,
        fmt: str | None = None,
        plan: str | None = None,
    ) -> Clip | None:
        """`fmt`: a format Short ("Formats that get views") is a separate clip from the
        plain Short of the same moment and style; None finds only plain ones. `plan`: a
        planned Short (story + variant), likewise kept apart from the others."""
        rows = self._db.conn.execute(
            "SELECT edl FROM clips WHERE candidate_id = ? ORDER BY updated_at DESC",
            (candidate_id,),
        ).fetchall()
        for r in rows:
            clip = clip_from_dict(json.loads(r["edl"]))
            if (
                (style is None or clip.style == style)
                and (clip.publish.get("trend") or {}).get("format") == fmt
                and (clip.publish.get("plan") or {}).get("key") == plan
            ):
                return clip
        return None

    def with_text(self, text: str) -> list[Clip]:
        """Clips whose edit list mentions `text` (an id): a cheap pre-filter, callers check."""
        rows = self._db.conn.execute(
            "SELECT edl FROM clips WHERE instr(edl, ?) > 0", (text,)
        ).fetchall()
        return [clip_from_dict(json.loads(r["edl"])) for r in rows]

    def set_output(self, clip_id: str, path: str) -> None:
        self._db.conn.execute(
            "UPDATE clips SET output_path = ?, rendered_at = ? WHERE id = ?",
            (path, _ts(utcnow()), clip_id),
        )

    def delete(self, clip_id: str) -> None:
        self._db.conn.execute("DELETE FROM clips WHERE id = ?", (clip_id,))

    def delete_except(self, project_id: str, candidate_ids: set[str]) -> int:
        rows = self._db.conn.execute(
            "SELECT id, candidate_id, version FROM clips WHERE project_id = ?", (project_id,)
        ).fetchall()
        keep = self._worth_keeping(project_id)
        # Lore Shorts aren't cut from a highlight, and `kept:` ones lost their moment
        # ambiguously: both stay. So does anything edited, reviewed or published.
        stale = [
            r["id"]
            for r in rows
            if r["candidate_id"]  # an edit of the whole stream isn't cut from a moment
            and r["candidate_id"] not in candidate_ids
            and not str(r["candidate_id"]).startswith(("lore:", KEPT_PREFIX))
            and r["version"] <= 1
            and r["id"] not in keep
        ]
        self._db.conn.executemany("DELETE FROM clips WHERE id = ?", [(i,) for i in stale])
        return len(stale)

    def _worth_keeping(self, project_id: str) -> set[str]:
        """Clips in the Review Queue or with a finished upload."""
        conn = self._db.conn
        queued = conn.execute(
            "SELECT clip_id FROM review_items WHERE project_id = ? AND clip_id IS NOT NULL",
            (project_id,),
        ).fetchall()
        uploaded = conn.execute(
            "SELECT source_id FROM publishes WHERE kind = 'clip' AND status = 'done'"
        ).fetchall()
        return {r[0] for r in queued} | {r[0] for r in uploaded}

    def output_of(self, clip_id: str) -> str | None:
        r = self._db.conn.execute(
            "SELECT output_path FROM clips WHERE id = ?", (clip_id,)
        ).fetchone()
        return str(r["output_path"]) if r and r["output_path"] else None


class SqliteFeedbackRepository:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def rate(self, project_id: str, rating: Rating) -> None:
        self._db.conn.execute(
            """INSERT INTO feedback (candidate_id, project_id, good, traits, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(candidate_id) DO UPDATE SET good = excluded.good,
                 traits = excluded.traits, created_at = excluded.created_at""",
            (
                rating.candidate_id,
                project_id,
                int(rating.good),
                json.dumps(list(rating.traits)),
                _ts(utcnow()),
            ),
        )

    def set_override(self, trait: str, likes: bool | None) -> None:
        if likes is None:
            self._db.conn.execute("DELETE FROM taste_overrides WHERE trait = ?", (trait,))
            return
        self._db.conn.execute(
            """INSERT INTO taste_overrides (trait, likes, created_at) VALUES (?, ?, ?)
               ON CONFLICT(trait) DO UPDATE SET likes = excluded.likes""",
            (trait, int(likes), _ts(utcnow())),
        )

    def overrides(self) -> dict[str, bool]:
        rows = self._db.conn.execute("SELECT trait, likes FROM taste_overrides").fetchall()
        return {r["trait"]: bool(r["likes"]) for r in rows}

    def all(self) -> list[Rating]:
        rows = self._db.conn.execute("SELECT * FROM feedback").fetchall()
        return [
            Rating(r["candidate_id"], bool(r["good"]), tuple(json.loads(r["traits"]))) for r in rows
        ]
