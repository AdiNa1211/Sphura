"""Storage Manager: where SPHURA's disk space goes. Scans the real files (no estimates) in
every place SPHURA writes or reads, sorts each into a category and says which project,
Short, reel or download uses it. Read-only: nothing here deletes anything."""

from __future__ import annotations

import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sphura.config import Settings
from sphura.domain.errors import SphuraError

log = logging.getLogger(__name__)

CATEGORIES: dict[str, tuple[str, str]] = {  # id -> (label, what it is)
    "footage": ("Original footage",
                "The recordings your streams were made from. SPHURA reads them in place."),
    "downloads": ("Downloads", "Other videos in your download folders."),
    "renders": ("Exported Shorts & reels",
                "The finished Shorts and reels SPHURA plays and uploads."),
    "exports": ("Exported copies", "Copies of finished Shorts in Videos\\SPHURA."),
    "music_ai": ("AI music", "Music made or fitted for each Short."),
    "voice": ("Voice-overs & voice tests",
              "Narration audio, voice previews and benchmark clips."),
    "drafts": ("Editor previews",
               "Preview renders from the editor. Always made again when needed."),
    "proxy": ("Stream audio",
              "Audio extracted from each recording, used for analysis, waveforms and mixing."),
    "analysis": ("Analysis data", "Transcripts, signals and other results of analysing a stream."),
    "thumbs": ("Thumbnails & images", "Moment, download and lore thumbnails."),
    "temp": ("Temporary & unfinished", "Job scratch files and unfinished downloads."),
    "music_lib": ("Your music library", "Tracks in your SPHURA music folder."),
    "models": ("AI models, engines & tools",
               "Speech, voice and music models, their engines, ffmpeg and yt-dlp."),
    "app": ("App data", "The database, settings and small caches."),
}  # fmt: skip
_KINDS = {"renders": "renders", "proxy": "proxy", "music": "music_ai", "drafts": "drafts",
          "analysis": "analysis", "thumbs": "thumbs", "tmp": "temp", "voice": "voice"}  # fmt: skip
_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: junctions and symlinks are never followed


@dataclass(slots=True)
class Entry:
    path: str
    size: int
    modified: float
    created: float | None
    category: str
    used_by: str | None


def norm(p: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(p)))


def _linked(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


class StorageService:
    def __init__(self, settings: Settings, roots: Callable[[], list[tuple[Path, str]]],
                 refs: Callable[[], References]) -> None:  # fmt: skip
        self._settings = settings
        self._roots = roots  # (folder, label) pairs that exist today
        self._refs = refs
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"status": "idle"}
        self._entries: list[Entry] = []
        self._cancel = threading.Event()

    # ---------- scanning ----------

    def scan(self) -> dict[str, Any]:
        with self._lock:
            if self._state.get("status") == "running":
                return self.status()
            self._cancel.clear()
            self._state = {"status": "running", "files": 0, "bytes": 0, "current": "",
                           "started_at": datetime.now(UTC).isoformat(), "errors": 0}  # fmt: skip
        threading.Thread(target=self._scan, daemon=True, name="storage-scan").start()
        return self.status()

    def cancel(self) -> dict[str, Any]:
        self._cancel.set()
        return self.status()

    def _scan(self) -> None:
        st = self._state
        try:
            refs = self._refs()
            found: dict[str, Entry] = {}
            errors: list[str] = []
            for root, _label in self._roots():
                for e in self._walk(root, refs, errors):
                    if e.path not in found:  # folders can overlap (a download folder inside D:)
                        found[e.path] = e
                        st["files"] += 1
                        st["bytes"] += e.size
            for src in refs.sources:  # recordings outside every folder above
                if src not in found and (f := self._file(Path(src), refs, errors)) is not None:
                    found[src] = f
            if self._cancel.is_set():
                st.update(status="cancelled")
                return
            self._entries = list(found.values())
            st.update(status="done", finished_at=datetime.now(UTC).isoformat(),
                      errors=len(errors), error_paths=errors[:20], current="")  # fmt: skip
        except Exception as e:
            log.exception("storage scan failed")
            st.update(status="failed", error=str(e) or type(e).__name__)

    def _walk(self, root: Path, refs: References, errors: list[str]) -> Iterator[Entry]:
        """Every file under root, iteratively; links and junctions aren't followed."""
        stack = [root]
        n = 0
        while stack:
            if self._cancel.is_set():
                return
            d = stack.pop()
            self._state["current"] = str(d)
            try:
                with os.scandir(d) as it:
                    items = list(it)
            except OSError as e:
                errors.append(f"{d}: {e.strerror or e}")
                continue
            for item in items:
                try:
                    s = item.stat(follow_symlinks=False)
                except OSError as e:
                    errors.append(f"{item.path}: {e.strerror or e}")
                    continue
                if _linked(s):
                    continue
                if stat.S_ISDIR(s.st_mode):
                    stack.append(Path(item.path))
                elif stat.S_ISREG(s.st_mode):
                    yield self._entry(item.path, s, refs)
                    n += 1
                    if n % 2000 == 0:
                        time.sleep(0)  # let the server answer progress requests

    def _file(self, p: Path, refs: References, errors: list[str]) -> Entry | None:
        try:
            s = p.stat()
        except OSError as e:
            if p.parent.exists():  # a missing drive is normal; a missing file worth noting
                errors.append(f"{p}: {e.strerror or e}")
            return None
        return self._entry(str(p), s, refs)

    def _entry(self, path: str, s: os.stat_result, refs: References) -> Entry:
        key = norm(path)
        created = getattr(s, "st_birthtime", None) or (s.st_ctime if os.name == "nt" else None)
        return Entry(
            key, s.st_size, s.st_mtime, created, self._category(key, refs), refs.used_by(key)
        )

    def _category(self, key: str, refs: References) -> str:
        if key in refs.sources:
            return "footage"
        for base, cat in refs.areas:
            if key.startswith(base):
                if cat == "data":
                    return _data_category(key[len(base) :])
                if cat == "downloads" and os.sep + ".sphura-partial" + os.sep in key:
                    return "temp"
                return cat
        return "app"

    # ---------- results ----------

    def status(self) -> dict[str, Any]:
        st = dict(self._state)
        if st.get("status") in ("done", "cancelled") or self._entries:
            st["summary"] = self.summary()
        return st

    def summary(self) -> dict[str, Any]:
        by: dict[str, list[int]] = {}
        for e in self._entries:
            v = by.setdefault(e.category, [0, 0])
            v[0] += e.size
            v[1] += 1
        cats = [{"id": k, "label": CATEGORIES[k][0], "about": CATEGORIES[k][1],
                 "bytes": by[k][0], "files": by[k][1]}
                for k in sorted(by, key=lambda k: -by[k][0])]  # fmt: skip
        big = sorted(self._entries, key=lambda e: -e.size)[:20]
        return {"bytes": sum(c["bytes"] for c in cats), "files": len(self._entries),
                "categories": cats, "largest": [_row(e) for e in big],
                "roots": [{"path": str(p), "label": lab} for p, lab in self._roots()]}  # fmt: skip

    def files(self, category: str | None = None, q: str = "", sort: str = "size",
              offset: int = 0, limit: int = 200) -> dict[str, Any]:  # fmt: skip
        if category and category not in CATEGORIES:
            raise SphuraError("unknown storage category")
        q = q.strip().lower()
        rows = [e for e in self._entries if (not category or e.category == category)
                and (not q or q in e.path.lower() or q in (e.used_by or "").lower())]  # fmt: skip
        key: dict[str, Callable[[Entry], Any]] = {
            "size": lambda e: -e.size,
            "oldest": lambda e: e.modified,
            "recent": lambda e: -e.modified,
            "name": lambda e: os.path.basename(e.path),
            "type": lambda e: (os.path.splitext(e.path)[1], -e.size),
        }
        rows.sort(key=key.get(sort, key["size"]))
        page = rows[offset : offset + max(1, min(limit, 1000))]
        return {"total": len(rows), "bytes": sum(e.size for e in rows),
                "items": [_row(e) for e in page]}  # fmt: skip


def _row(e: Entry) -> dict[str, Any]:
    name = os.path.basename(e.path)
    return {"name": name, "path": e.path, "folder": os.path.dirname(e.path), "bytes": e.size,
            "type": (os.path.splitext(name)[1][1:] or "file").lower(), "modified": e.modified,
            "created": e.created, "category": e.category, "used_by": e.used_by}  # fmt: skip


def _data_category(rel: str) -> str:
    """A file in SPHURA's data folder, by where it sits."""
    parts = rel.strip(os.sep).split(os.sep)
    if len(parts) >= 4 and parts[0] == "workspace" and parts[1] == "projects":
        return _KINDS.get(parts[3], "app")
    if parts[0] in ("models", "tools"):
        return "models"
    if parts[0] == "thumbnails" or parts[:2] == ["lore", "thumbs"]:
        return "thumbs"
    if parts[0] in ("voice_cache", "voice_bench") or parts[0].startswith("voice_preview"):
        return "voice"
    return "app"


@dataclass(slots=True)
class References:
    """What SPHURA's database says each file is for. Paths are normalised (norm)."""

    sources: set[str]  # original recordings
    named: dict[str, str]  # path -> "Short · title", "Download · title", ...
    projects: dict[str, str]  # project id -> name
    clips: dict[str, str]  # clip id -> title (previews are named after their clip)
    areas: list[tuple[str, str]]  # (folder prefix ending in a separator, category or "data")
    outputs: dict[str, str]  # file name of an exported Short -> its title (copies keep the name)

    def used_by(self, key: str) -> str | None:
        if key in self.named:
            return self.named[key]
        parts = key.split(os.sep)
        if "projects" in parts:  # <data>/workspace/projects/<id>/<kind>/<file>
            i = parts.index("projects")
            if len(parts) > i + 3 and len(parts[i + 1]) == 32:
                pid, name = parts[i + 1], parts[-1]
                clip = self.clips.get(name.split(".")[0])
                if parts[i + 2] == "drafts" and clip:
                    return f"Preview · {clip}"
                if pid in self.projects:
                    return f"Stream · {self.projects[pid]}"
                return "No stream (deleted)"
        if title := self.outputs.get(os.path.basename(key)):
            return f"Copy of Short · {title}"
        return None


def _paths(v: Any) -> Iterator[str]:
    """Absolute file paths stored anywhere inside a clip's effects (music, voice-over...)."""
    if isinstance(v, dict):
        for x in v.values():
            yield from _paths(x)
    elif isinstance(v, list):
        for x in v:
            yield from _paths(x)
    elif isinstance(v, str) and len(v) > 3 and os.path.isabs(v) and os.path.splitext(v)[1]:
        yield v


def build_references(queries: Any, downloads: Any, reels: Any,
                     areas: list[tuple[Path, str]]) -> References:  # fmt: skip
    """queries: QueryService; downloads / reels: their repositories (all())."""
    sources: set[str] = set()
    named: dict[str, str] = {}
    projects: dict[str, str] = {}
    clips: dict[str, str] = {}
    outputs: dict[str, str] = {}
    for p in queries.list_projects(100000):
        projects[p.id] = p.name
        for a in queries.assets(p.id):
            sources.add(norm(a.source_uri))
            named[norm(a.source_uri)] = f"Recording · {p.name}"
        for c, out in queries.clips(p.id):
            clips[c.id] = c.title
            if out:
                named[norm(out)] = f"Short · {c.title}"
                outputs[os.path.basename(norm(out))] = c.title
            for path in _paths(c.effects):
                named.setdefault(norm(path), f"Short · {c.title}")
    for d in downloads.all():
        for path in (d.file_path, d.thumbnail_path):
            if path:
                named.setdefault(norm(path), f"Download · {d.title}")
    for r in reels.all():
        name = r.get("name") or "Highlight reel"
        if out := (r.get("output") or {}).get("path"):
            named[norm(out)] = f"Reel · {name}"
        for s in r.get("sources") or []:
            if s.get("path"):
                named.setdefault(norm(s["path"]), f"Reel source · {name}")
    pre = [(norm(p).rstrip(os.sep) + os.sep, cat) for p, cat in areas]
    areas_sorted = sorted(pre, key=lambda x: -len(x[0]))
    return References(sources, named, projects, clips, areas_sorted, outputs)
