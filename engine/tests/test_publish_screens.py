"""Start/end screens reach YouTube: a Short edited after its export (screens set, screen
changed) is exported again before the upload, and a changed screen updates every Short
using it, so the export check notices."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from test_editor import real_clip

from sphura.application.clips import ClipService, final_key
from sphura.application.publish import PublishService, file_key
from sphura.domain.models import Job, JobStatus, JobType
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase
from sphura.infrastructure.persistence.sqlite.publish import SqlitePublishRepository
from sphura.infrastructure.persistence.sqlite.repositories import SqliteClipRepository


def _export(clip: Any, out: Path, body: bytes) -> None:
    out.write_bytes(body)
    out.with_name(out.name + ".key").write_text(json.dumps({"key": final_key(clip)}))


class FakeClips:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}

    def rerender(self, clip_id: str) -> Job:
        j = Job(type=JobType.RENDER, project_id="p", payload={"clip_id": clip_id})
        self.jobs[j.id] = j
        return j

    def job(self, job_id: str) -> Job:
        return self.jobs[job_id]


def _service(tmp_path: Path, clip: Any, out: Path) -> tuple[PublishService, FakeClips]:
    repo = SimpleNamespace(get=lambda _id: clip, output_of=lambda _id: str(out))
    fake = FakeClips()
    svc = PublishService(SqlitePublishRepository(SqliteDatabase(tmp_path / "p.db")), tmp_path,
                         fake, repo, None, None, None)  # fmt: skip
    svc.status = lambda: {"connected": True, "expired": None, "channel": {"id": "c"}}  # type: ignore[method-assign]
    svc.quota = lambda: {"uploads": 0}  # type: ignore[method-assign]
    svc._meta = lambda req: {"body": {"snippet": {"title": "T"}}}  # type: ignore[method-assign]
    svc._thumbs_known = lambda kind, sid: []  # type: ignore[method-assign]
    return svc, fake


def test_a_short_edited_after_export_is_exported_again_then_uploaded(tmp_path: Path) -> None:
    clip, _ = real_clip("cc56bf")
    out = tmp_path / "short.mp4"
    _export(clip, out, b"old export, no screens")
    clip.publish = {**clip.publish, "screens": {"end": {"id": "e1", "path": "x.mp4",
                                                        "duration_s": 1.5, "rev": 1}}}  # fmt: skip
    svc, fake = _service(tmp_path, clip, out)
    view = svc.publish({"confirmed": True, "kind": "clip", "source_id": clip.id,
                        "file_key": file_key(out)})  # fmt: skip
    assert view["status"] == "exporting" and len(fake.jobs) == 1
    p = svc._get(view["id"])
    # The export finishes: the new file (with the screens) is the one that gets uploaded
    _export(clip, out, b"new export with start and end screens")
    fake.jobs[p.meta["export_job"]].status = JobStatus.SUCCEEDED
    live = {"stop": SimpleNamespace(wait=lambda s: False), "shutdown": False}
    assert svc._await_export(p, live) is True
    assert (
        p.status == "queued" and p.file_key == file_key(out) and p.size_bytes == out.stat().st_size
    )


def test_a_current_export_is_uploaded_as_it_is(tmp_path: Path) -> None:
    clip, _ = real_clip("cc56bf")
    out = tmp_path / "short.mp4"
    _export(clip, out, b"current")
    svc, fake = _service(tmp_path, clip, out)
    view = svc.publish({"confirmed": True, "kind": "clip", "source_id": clip.id})
    assert view["status"] == "queued" and not fake.jobs and view["file_key"] == file_key(out)


def test_an_export_that_fails_fails_the_publish(tmp_path: Path) -> None:
    clip, _ = real_clip("cc56bf")
    out = tmp_path / "short.mp4"
    _export(clip, out, b"old")
    clip.title += " edited"
    svc, fake = _service(tmp_path, clip, out)
    p = svc._get(svc.publish({"confirmed": True, "kind": "clip", "source_id": clip.id})["id"])
    j = fake.jobs[p.meta["export_job"]]
    j.status, j.error = JobStatus.FAILED, "disk full"
    live = {"stop": SimpleNamespace(wait=lambda s: False), "shutdown": False}
    assert svc._await_export(p, live) is False and p.status == "failed" and "disk full" in p.error


def test_a_changed_screen_updates_the_shorts_that_use_it(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "c.db")
    db.conn.execute("PRAGMA foreign_keys=OFF")  # no project row: only the clip matters here
    repo = SqliteClipRepository(db)
    clip, _ = real_clip("cc56bf")
    clip.publish = {**clip.publish, "screens": {"end": {"id": "e1", "path": "e1.mp4",
                                                        "duration_s": 1.9, "rev": 3}}}  # fmt: skip
    repo.save(clip)
    before = final_key(repo.get(clip.id))
    svc = SimpleNamespace(_clips=repo)
    screen = {"id": "e1", "kind": "end", "duration_s": 1.5, "rev": 4, "title": "Sub*scribe"}
    assert ClipService.sync_screen(svc, screen) == 1  # type: ignore[arg-type]
    got = repo.get(clip.id).publish["screens"]["end"]
    assert got["duration_s"] == 1.5 and got["rev"] == 4 and got["title"] == "Subscribe"
    assert final_key(repo.get(clip.id)) != before  # its export is now out of date
    assert ClipService.sync_screen(svc, screen) == 0  # type: ignore[arg-type]
