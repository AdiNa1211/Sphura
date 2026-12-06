from __future__ import annotations

from pathlib import Path

from sphura.application.downloads import DownloadManager
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase
from sphura.infrastructure.persistence.sqlite.downloads import (
    Download,
    SqliteDownloadRepository,
)


class FakeYT:
    def ready(self) -> bool:
        return True

    def update_if_stale(self) -> None:
        pass


def manager(tmp_path: Path) -> tuple[DownloadManager, SqliteDownloadRepository]:
    db = SqliteDatabase(tmp_path / "sphura.db")
    repo = SqliteDownloadRepository(db)
    dm = DownloadManager(repo, FakeYT(), None, None, None, None, tmp_path, lambda *a: [])  # type: ignore[arg-type]
    return dm, repo


def test_download_stores_the_workflow_intent(tmp_path: Path) -> None:
    dm, repo = manager(tmp_path)

    result = dm.add(
        [{"id": "wftest12345", "title": "A stream"}], None, None, workflow=True
    )

    assert result["added"] == 1
    saved = repo.all()[0]
    assert saved.workflow == 1
    assert dm.items()[0]["workflow"] == 1


def test_plain_download_does_not_start_a_workflow(tmp_path: Path) -> None:
    dm, repo = manager(tmp_path)

    dm.add([{"id": "plain12345", "title": "A stream"}], None, None)

    assert repo.all()[0].workflow == 0


def test_workflow_intent_is_consumed_once(tmp_path: Path) -> None:
    dm, repo = manager(tmp_path)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"x")
    d = Download(
        video_id="once12345",
        url="https://www.youtube.com/watch?v=once12345",
        title="A stream",
        quality="best",
        status="completed",
        file_path=str(video),
        workflow=1,
    )
    repo.add(d)
    started: list[str] = []
    dm.workflow_start = lambda item: started.append(item.id)  # type: ignore[assignment]

    dm._run_workflow(d.id)
    dm._run_workflow(d.id)

    assert started == [d.id]
    assert repo.get(d.id).workflow == 0  # type: ignore[union-attr]


def test_workflow_is_not_started_before_the_download_finishes(tmp_path: Path) -> None:
    dm, repo = manager(tmp_path)
    d = Download(
        video_id="early12345",
        url="https://www.youtube.com/watch?v=early12345",
        title="A stream",
        quality="best",
        status="downloading",
        workflow=1,
    )
    repo.add(d)
    started: list[str] = []
    dm.workflow_start = lambda item: started.append(item.id)  # type: ignore[assignment]

    dm._run_workflow(d.id)

    assert started == []
    assert repo.get(d.id).workflow == 1  # type: ignore[union-attr]


def test_retrying_a_failed_download_keeps_the_workflow_intent(tmp_path: Path) -> None:
    dm, repo = manager(tmp_path)
    d = Download(
        video_id="retry12345",
        url="https://www.youtube.com/watch?v=retry12345",
        title="A stream",
        quality="best",
        status="failed",
    )
    repo.add(d)

    dm.add([{"id": "retry12345", "title": "A stream"}], None, None, workflow=True)

    saved = repo.get(d.id)
    assert saved is not None and saved.status == "queued" and saved.workflow == 1


def test_attach_project_links_the_download(tmp_path: Path) -> None:
    dm, repo = manager(tmp_path)
    d = Download(
        video_id="link12345",
        url="https://www.youtube.com/watch?v=link12345",
        title="A stream",
        quality="best",
        status="completed",
    )
    repo.add(d)

    dm.attach_project(d.id, "proj-1")

    assert repo.get(d.id).project_id == "proj-1"  # type: ignore[union-attr]
