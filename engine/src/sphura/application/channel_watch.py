"""Watches one YouTube channel's streams: new ones are downloaded and opened as SPHURA
projects, so their Shorts plans are ready to review. Nothing is rendered or published."""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from sphura.application.downloads import MAX_HOURS, DownloadManager
from sphura.domain.errors import SphuraError

log = logging.getLogger(__name__)

CHECK_EVERY_S = 6 * 3600  # a stream shows up for download hours after it ends
TICK_S = 30
FIRST_RUN_TAKE = 2  # the newest streams only: the channel's whole history is not wanted
MAX_PER_CHECK = 5
MIN_DURATION_S = 600  # shorter is a test stream or a clip, not a session worth cutting


def streams_url(channel: str) -> str:
    """A channel link, @handle or bare name as its streams tab. Tracking parameters go."""
    c = channel.strip().split("?")[0].rstrip("/")
    if not c:
        return ""
    if not c.startswith("http"):
        c = f"https://www.youtube.com/{c if c.startswith('@') else '@' + c}"
    c = c.replace("://youtube.com", "://www.youtube.com")
    return c if c.endswith("/streams") else f"{c}/streams"


class ChannelWatcher:
    def __init__(self, downloads: DownloadManager, data_dir: Path) -> None:
        self._dl = downloads
        self._path = data_dir / "channel_watch.json"
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "url": "", "enabled": False, "last_check": 0.0, "last_error": "", "started": False,
            "seen": [], "pending": {}, "done": [], "auto_analyze": False, "v": 2,
        }  # fmt: skip
        with contextlib.suppress(OSError, ValueError):
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            if saved.get("v", 1) < 2:  # automatic used to be the default; now it's a choice
                saved.update(auto_analyze=False, v=2)
            self._state.update(saved)

    # ---------- lifecycle ----------

    def start(self) -> None:
        self._closing.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="channel-watch")
        self._thread.start()

    def stop(self) -> None:
        self._closing.set()
        self._wake.set()
        if self._thread:
            self._thread.join(5)

    # ---------- settings ----------

    def status(self) -> dict[str, Any]:
        with self._lock:
            s = self._state
            return {"url": s["url"], "enabled": s["enabled"], "last_check": s["last_check"],
                    "last_error": s["last_error"], "waiting": len(s["pending"]),
                    "auto_analyze": bool(s["auto_analyze"]),
                    "to_analyze": sum(1 for d in s["done"] if d.get("analysis") == "waiting"),
                    "done": s["done"][-10:]}  # fmt: skip

    def configure(
        self, url: str | None, enabled: bool | None, auto_analyze: bool | None = None
    ) -> dict[str, Any]:
        with self._lock:
            if url is not None:
                new = streams_url(url)
                if url.strip() and not new:
                    raise SphuraError("That doesn't look like a YouTube channel")
                if new != self._state["url"]:
                    self._state.update(url=new, started=False, seen=[], pending={})
            if enabled is not None:
                self._state["enabled"] = bool(enabled)
            if auto_analyze is not None:
                self._state["auto_analyze"] = bool(auto_analyze)
            self._save()
        self._wake.set()
        return self.status()

    def run_now(self) -> None:
        with self._lock:
            self._state["last_check"] = 0.0
        self._wake.set()

    # ---------- work ----------

    def _loop(self) -> None:
        while not self._closing.is_set():
            self._wake.wait(TICK_S)
            self._wake.clear()
            if self._closing.is_set():
                break
            try:
                with self._lock:
                    on = bool(self._state["enabled"] and self._state["url"])
                    due = time.time() - float(self._state["last_check"]) >= CHECK_EVERY_S
                if on and due:
                    self.check()
                if on:
                    self._open_finished()
            except Exception:
                log.exception("channel watch failed")

    def check(self) -> None:
        """One look at the channel: queue every stream not seen before."""
        with self._lock:
            url, seen, first = (
                self._state["url"],
                set(self._state["seen"]),
                not self._state["started"],
            )
        try:
            listing = self._dl.preview(url, playlist=True)
            error = ""
        except SphuraError as e:
            listing, error = {}, str(e)
        with self._lock:
            self._state["last_check"] = time.time()
            self._state["last_error"] = error
            if error:
                return self._save()
        entries = [e for e in listing.get("entries", []) if e.get("id")]  # newest first
        fresh = [e for e in entries if e["id"] not in seen]
        take = [e for e in fresh if self._wanted(e)]
        if first:
            take = take[:FIRST_RUN_TAKE]
            skipped = [e["id"] for e in fresh if e not in take and not e.get("unavailable")]
        else:
            take, skipped = take[:MAX_PER_CHECK], []
        if take:
            self._dl.add(take, None, "Channel watch", workflow=False)
        with self._lock:
            self._state["started"] = True
            self._state["seen"] = sorted(seen | {e["id"] for e in take} | set(skipped))
            for t in take:
                self._state["pending"][t["id"]] = {"title": t.get("title", t["id"])}
            self._save()
        if take:
            log.info("channel watch: %d new stream(s) queued", len(take))

    @staticmethod
    def _wanted(e: dict[str, Any]) -> bool:
        if e.get("unavailable"):  # live, still processing or private: look again next time
            return False
        d = float(e.get("duration_s") or 0)
        return MIN_DURATION_S <= d <= MAX_HOURS * 3600

    def _analysing(self) -> bool:
        return any(i.get("editing") == "analysing" for i in self._dl.items())

    def _open_finished(self) -> None:
        """A finished download becomes a project. With automatic analysis its analysis starts
        (one at a time) and the Shorts plans are then ready under Make Shorts; otherwise it
        waits until you start the analysis yourself."""
        with self._lock:
            pending = dict(self._state["pending"])
            auto = bool(self._state["auto_analyze"])
        busy = self._analysing()
        done = {d.video_id: d for d in self._dl.completed() if d.video_id in pending}
        for vid, d in done.items():
            if auto and busy:  # one analysis at a time: two at once share the GPU and both crawl
                break
            try:
                project_id = self._dl.edit(d.id) if auto else self._dl.link(d.id)
            except SphuraError as e:
                log.warning("channel watch could not open %s: %s", vid, e)
                continue
            busy = busy or auto
            entry = {"title": pending[vid]["title"], "project_id": project_id, "at": time.time(),
                     "download_id": d.id}  # fmt: skip
            if not auto:
                entry["analysis"] = "waiting"
            with self._lock:
                self._state["pending"].pop(vid, None)
                self._state["done"].append(entry)
                self._save()
        if auto and not busy:
            self.analyze_next()

    def analyze_next(self, project_id: str | None = None) -> str | None:
        """Start the analysis of the oldest project that is waiting for it (or the named one).
        Returns its project id, or None when nothing is waiting."""
        with self._lock:
            waiting = [d for d in self._state["done"] if d.get("analysis") == "waiting"
                       and (project_id is None or d["project_id"] == project_id)]  # fmt: skip
        if not waiting:
            return None
        if self._analysing():
            raise SphuraError("Another analysis is running. Wait for it to finish.")
        entry = waiting[0]
        self._dl.edit(entry["download_id"])
        with self._lock:
            entry["analysis"] = "started"
            self._save()
        return str(entry["project_id"])

    def _save(self) -> None:
        self._path.write_text(json.dumps(self._state), encoding="utf-8")
