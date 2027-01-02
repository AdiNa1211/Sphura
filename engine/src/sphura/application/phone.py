"""Tells your phone when long work ends, through the free ntfy app. Off until you turn it on.
Only a title and a status leave the PC: never video, paths or error details."""

from __future__ import annotations

import json
import logging
import queue
import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sphura.domain.errors import SphuraError
from sphura.domain.events import JobProgressEvent
from sphura.domain.models import Job, JobStatus, JobType
from sphura.ports.repositories import JobRepository

log = logging.getLogger(__name__)
SERVER = "https://ntfy.sh"
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # none that look alike: it is typed on a phone
Post = Callable[[str, dict[str, Any], int], Any]  # url, body, retries


def new_topic() -> str:
    """The name is the only key to the messages, so it is long and random."""
    parts = ("".join(secrets.choice(LETTERS) for _ in range(4)) for _ in range(4))
    return "sphura-" + "-".join(parts)


class PhoneService:
    def __init__(self, data_dir: Path, jobs: JobRepository, queries: Any, post: Post) -> None:
        self._file = data_dir / "phone.json"
        self._jobs, self._queries, self._post = jobs, queries, post
        self._out: queue.Queue[Callable[[], tuple[str, str] | None]] = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def settings(self) -> dict[str, Any]:
        try:
            s = json.loads(self._file.read_text(encoding="utf-8"))
            return {"enabled": bool(s["enabled"]), "topic": str(s["topic"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {"enabled": False, "topic": ""}

    def save(self, enabled: bool, renew: bool = False) -> dict[str, Any]:
        """renew: a new topic name, for when someone else got to know the old one."""
        topic = self.settings()["topic"]
        s = {"enabled": enabled, "topic": new_topic() if renew or not topic else topic}
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps(s), encoding="utf-8")
        return s

    def test(self) -> None:
        s = self.settings()
        if not s["enabled"]:
            raise SphuraError("Turn phone alerts on first")
        try:
            self._send(s["topic"], "SPHURA is connected", "You'll hear here when work is done", 0)
        except Exception as e:
            log.warning("phone test failed: %s", e)
            raise SphuraError("Couldn't reach ntfy.sh. Check the internet of this PC.") from e

    # ------------------------------------------------------------ what is told

    def on_job(self, e: JobProgressEvent) -> None:
        """Called for every step of every job, so it only looks at the end of one."""
        if e.status in (JobStatus.SUCCEEDED, JobStatus.FAILED):
            self._tell(lambda: self._job_note(e.job_id))

    def fights_found(self, project_id: str) -> None:
        self._tell(lambda: ("Boss fights found", self._name(project_id)))

    def video_done(self, title: str, ok: bool) -> None:
        said = "Boss ranking video ready" if ok else "A boss ranking video couldn't be made"
        self._tell(lambda: (said, title))

    def short_failed(self, title: str) -> None:
        self._tell(lambda: ("A Short couldn't be made", f"{title}. Open SPHURA to see why."))

    def _job_note(self, job_id: str) -> tuple[str, str] | None:
        job = self._jobs.get(job_id)
        if job is None or job.payload.get("draft"):
            return None
        ok = job.status == JobStatus.SUCCEEDED
        if job.type == JobType.RENDER:
            title = "Short saved" if job.payload.get("deliver") else "Short ready"
            return (title if ok else "A Short failed to render", self._short(job))
        name = self._name(job.project_id)
        if job.type == JobType.ANALYZE:
            return ("Stream analysed" if ok else "The analysis of a stream failed", name)
        if job.type == JobType.LORE_INDEX:
            return ("Lore footage indexed" if ok else "Indexing lore footage failed", name)
        return None

    def _short(self, job: Job) -> str:
        clip = self._queries.clip(str(job.payload.get("clip_id")))
        return clip.title or self._name(job.project_id)

    def _name(self, project_id: str) -> str:
        return str(self._queries.project(project_id).name)

    # ------------------------------------------------------------ sending

    def _tell(self, note: Callable[[], tuple[str, str] | None]) -> None:
        if not self.settings()["enabled"]:
            return
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="phone")
                self._thread.start()
        self._out.put(note)

    def _run(self) -> None:
        while True:
            note = self._out.get()
            try:
                said, s = note(), self.settings()
                if said and s["enabled"]:
                    self._send(s["topic"], *said, 4)
            except Exception as e:  # a missed alert must never disturb the work
                log.warning("phone alert not sent: %s", e)

    def _send(self, topic: str, title: str, text: str, retries: int) -> None:
        self._post(SERVER, {"topic": topic, "title": title, "message": text[:300]}, retries)
