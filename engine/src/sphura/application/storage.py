"""Storage Manager: where SPHURA's disk space goes. Scans the real files (no estimates) in
every place SPHURA writes or reads, sorts each into a category and says which project,
Short, reel or download uses it. Cleanup suggestions follow fixed rules (never age alone);
deletes take scan IDs, re-check every file and go to the Recycle Bin."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sphura.config import Settings
from sphura.domain.errors import SphuraError
from sphura.infrastructure.storage.trash import TrashError, send_to_trash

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
    "temp": ("Temporary & unfinished",
             "Job scratch files, unfinished downloads and AI-upscaled parts."),
    "music_lib": ("Your music library", "Tracks in your SPHURA music folder."),
    "audio": ("Imported timeline audio",
              "Music and sounds you imported onto a Short's timeline."),
    "models": ("AI models, engines & tools",
               "Speech, voice and music models, their engines, ffmpeg and yt-dlp."),
    "app": ("App data", "The database, settings and small caches."),
}  # fmt: skip
_KINDS = {"renders": "renders", "proxy": "proxy", "music": "music_ai", "drafts": "drafts",
          "analysis": "analysis", "thumbs": "thumbs", "tmp": "temp", "voice": "voice",
          "audio": "audio", "superres": "temp"}  # fmt: skip
_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: junctions and symlinks are never followed
# Only these can be deleted from the Storage page; footage, downloads, models, the music
# library and app data never can
DELETABLE = {"renders", "exports", "music_ai", "voice", "drafts", "thumbs", "temp"}
_VOLATILE = {"tmp", "drafts", ".sphura-partial"}  # always re-listed, never taken from the cache
_DUP_CATS = {"renders", "exports", "music_ai", "voice", "drafts"}
_DUP_MIN = 1 << 20  # exact duplicates are only looked for among files of 1 MB and more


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
        self._byid: dict[str, Entry] = {}
        self._suggestions: list[dict[str, Any]] = []
        self._dirs: dict[str, dict[str, Any]] = {}  # folder -> {m: mtime, f: files, d: subfolders}
        self._hashes: dict[str, list[Any]] = {}  # path -> [size, mtime, sha1]
        self._cancel = threading.Event()
        self._cache = settings.data_dir / "storage_scan.json"
        self._load_cache()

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
            entries = list(found.values())
            st["current"] = "Comparing possible duplicates"
            dups = self._duplicates(entries)
            if self._cancel.is_set():
                st.update(status="cancelled")
                return
            self._set(entries, suggest(entries, refs, dups))
            st.update(status="done", finished_at=datetime.now(UTC).isoformat(),
                      errors=len(errors), error_paths=errors[:20], current="")  # fmt: skip
            self._save_cache()
        except Exception as e:
            log.exception("storage scan failed")
            st.update(status="failed", error=str(e) or type(e).__name__)

    def _walk(self, root: Path, refs: References, errors: list[str]) -> Iterator[Entry]:
        """Every file under root, iteratively; links and junctions aren't followed. A folder
        whose modification time hasn't changed since the last scan is taken from the cache."""
        stack = [root]
        n = 0
        while stack:
            if self._cancel.is_set():
                return
            d = stack.pop()
            self._state["current"] = str(d)
            key = norm(d)
            try:
                mtime = os.stat(d, follow_symlinks=False).st_mtime
            except OSError as e:
                errors.append(f"{d}: {e.strerror or e}")
                continue
            old = self._dirs.get(key)
            if old and old["m"] == mtime and not _VOLATILE & set(key.split(os.sep)):
                stack += [Path(x) for x in old["d"]]
                for name, size, mt, ct in old["f"]:
                    yield self._entry_of(os.path.join(key, name), size, mt, ct, refs)
                continue
            try:
                with os.scandir(d) as it:
                    items = list(it)
            except OSError as e:
                errors.append(f"{d}: {e.strerror or e}")
                continue
            files: list[list[Any]] = []
            subs: list[str] = []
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
                    subs.append(norm(item.path))
                elif stat.S_ISREG(s.st_mode):
                    ent = self._entry(item.path, s, refs)
                    files.append([item.name, ent.size, ent.modified, ent.created])
                    yield ent
                    n += 1
                    if n % 2000 == 0:
                        time.sleep(0)  # let the server answer progress requests
            self._dirs[key] = {"m": mtime, "f": files, "d": subs}

    def _file(self, p: Path, refs: References, errors: list[str]) -> Entry | None:
        try:
            s = p.stat()
        except OSError as e:
            if p.parent.exists():  # a missing drive is normal; a missing file worth noting
                errors.append(f"{p}: {e.strerror or e}")
            return None
        return self._entry(str(p), s, refs)

    def _entry(self, path: str, s: os.stat_result, refs: References) -> Entry:
        created = getattr(s, "st_birthtime", None) or (s.st_ctime if os.name == "nt" else None)
        return self._entry_of(path, s.st_size, s.st_mtime, created, refs)

    def _entry_of(self, path: str, size: int, mtime: float, created: float | None,
                  refs: References) -> Entry:  # fmt: skip
        key = norm(path)
        return Entry(key, size, mtime, created, self._category(key, refs), refs.used_by(key))

    def _duplicates(self, entries: list[Entry]) -> dict[str, str]:
        """Exact copies among SPHURA's own outputs: same size first, then the same SHA-1.
        Returns path -> group hash for every file that has a twin."""
        by_size: dict[int, list[Entry]] = {}
        for e in entries:
            if e.category in _DUP_CATS and e.size >= _DUP_MIN:
                by_size.setdefault(e.size, []).append(e)
        out: dict[str, str] = {}
        for group in by_size.values():
            if len(group) < 2:
                continue
            hashed: dict[str, list[str]] = {}
            for e in group:
                if self._cancel.is_set():
                    return out
                h = self._sha1(e)
                if h:
                    hashed.setdefault(h, []).append(e.path)
            for h, paths in hashed.items():
                if len(paths) > 1:
                    out.update(dict.fromkeys(paths, h))
        return out

    def _sha1(self, e: Entry) -> str | None:
        old = self._hashes.get(e.path)
        if old and old[0] == e.size and old[1] == e.modified:
            return str(old[2])
        h = hashlib.sha1(usedforsecurity=False)
        try:
            with open(e.path, "rb") as f:
                while chunk := f.read(1 << 20):
                    h.update(chunk)
        except OSError:
            return None
        self._hashes[e.path] = [e.size, e.modified, h.hexdigest()]
        return h.hexdigest()

    def _set(self, entries: list[Entry], suggestions: list[dict[str, Any]]) -> None:
        self._entries = entries
        self._byid = {fid(e.path): e for e in entries}
        self._suggestions = suggestions

    # ---------- cache: results survive a restart; unchanged folders aren't listed again ----------

    def _load_cache(self) -> None:
        try:
            c = json.loads(self._cache.read_text(encoding="utf-8"))
            if c.get("v") != 1:
                return
            self._dirs, self._hashes = c.get("dirs") or {}, c.get("hashes") or {}
            entries = [Entry(*row) for row in c.get("entries") or []]
            self._set(entries, c.get("suggestions") or [])
            self._state = {
                "status": "done",
                "finished_at": c.get("finished_at"),
                "cached": True,
                "errors": c.get("errors", 0),
                "error_paths": c.get("error_paths", []),
            }
        except (OSError, ValueError, TypeError):
            pass

    def _save_cache(self) -> None:
        st = self._state
        data = {
            "v": 1,
            "finished_at": st.get("finished_at"),
            "errors": st.get("errors", 0),
            "error_paths": st.get("error_paths", []),
            "dirs": self._dirs,
            "hashes": self._hashes,
            "entries": [
                [e.path, e.size, e.modified, e.created, e.category, e.used_by]
                for e in self._entries
            ],
            "suggestions": self._suggestions,
        }
        tmp = self._cache.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self._cache)
        except OSError:
            log.warning("couldn't save the storage scan cache", exc_info=True)

    # ---------- cleanup ----------

    def delete(self, ids: list[str], in_use_ok: bool = False) -> dict[str, Any]:
        """Send scanned files to the Recycle Bin after re-checking each one against the disk and
        a fresh read of the database. Never folders, never outside SPHURA's folders."""
        if self._state.get("status") == "running":
            raise SphuraError("wait for the scan to finish")
        refs = self._refs()
        roots = [norm(p).rstrip(os.sep) + os.sep for p, _ in self._roots()]
        done: list[str] = []
        freed = 0
        skipped: list[dict[str, str]] = []
        for i in dict.fromkeys(ids):
            e = self._byid.get(i)
            if e is None:
                skipped.append({"name": i, "reason": "not in the last scan; rescan first"})
                continue
            why = self._refuse(e, refs, roots, in_use_ok)
            if not why:
                try:
                    send_to_trash(e.path)
                except TrashError as err:
                    why = str(err)
            if why:
                skipped.append({"name": os.path.basename(e.path), "path": e.path, "reason": why})
                continue
            done.append(e.path)
            freed += e.size
        if done:
            gone = set(done)
            entries = [e for e in self._entries if e.path not in gone]
            self._set(entries, suggest(entries, refs, {}))
            for d in {norm(os.path.dirname(p)) for p in done}:
                self._dirs.pop(d, None)
            self._save_cache()
        return {"deleted": len(done), "freed": freed, "skipped": skipped}

    def _refuse(self, e: Entry, refs: References, roots: list[str], in_use_ok: bool) -> str | None:
        if e.category not in DELETABLE:
            return "this kind of file isn't deleted from SPHURA"
        try:
            real = norm(os.path.realpath(e.path))
            s = os.stat(e.path, follow_symlinks=False)
        except OSError:
            return "already gone"
        if real != e.path or _linked(s) or not stat.S_ISREG(s.st_mode):
            return "a link or not a plain file"
        if not any(real.startswith(r) for r in roots):
            return "outside SPHURA's folders"
        if s.st_size != e.size or abs(s.st_mtime - e.modified) > 1:
            return "changed since the scan; rescan first"
        if refs.project_of(e.path) in refs.busy:
            return "a job is running for its stream"
        if (e.path in refs.named or e.path in refs.drafts) and not in_use_ok:
            return f"still used by {refs.named.get(e.path) or 'its Short (current preview)'}"
        return None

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
        st["suggestions"] = self._suggestions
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


def fid(path: str) -> str:
    return hashlib.sha1(path.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def _row(e: Entry) -> dict[str, Any]:
    name = os.path.basename(e.path)
    return {
        "id": fid(e.path),
        "name": name,
        "path": e.path,
        "folder": os.path.dirname(e.path),
        "bytes": e.size,
        "deletable": e.category in DELETABLE,
        "type": (os.path.splitext(name)[1][1:] or "file").lower(),
        "modified": e.modified,
        "created": e.created,
        "category": e.category,
        "used_by": e.used_by,
        "in_use": bool(e.used_by) and not (e.used_by or "").startswith(("Stream ·", "No stream")),
    }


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
    drafts: set[str] = field(default_factory=set)  # each Short's current preview and its sidecar
    busy: set[str] = field(default_factory=set)  # projects with a queued or running job
    candidates: set[str] = field(default_factory=set)  # moment ids that still exist
    partials: set[str] = field(default_factory=set)  # video ids whose unfinished download is kept

    def project_of(self, key: str) -> str | None:
        parts = key.split(os.sep)
        if "projects" in parts:
            i = parts.index("projects")
            if len(parts) > i + 2 and len(parts[i + 1]) == 32:
                return parts[i + 1]
        return None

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


def build_references(queries: Any, downloads: Any, reels: Any, areas: list[tuple[Path, str]],
                     draft_info: Callable[[Any], Path] | None = None) -> References:  # fmt: skip
    """queries: QueryService; downloads / reels: their repositories (all());
    draft_info: a clip -> its current preview file."""
    sources: set[str] = set()
    named: dict[str, str] = {}
    projects: dict[str, str] = {}
    clips: dict[str, str] = {}
    outputs: dict[str, str] = {}
    drafts: set[str] = set()
    candidates: set[str] = set()
    busy = {j.project_id for j in queries.recent_jobs(datetime.now(UTC))}
    for p in queries.list_projects(100000):
        projects[p.id] = p.name
        for a in queries.assets(p.id):
            sources.add(norm(a.source_uri))
            named[norm(a.source_uri)] = f"Recording · {p.name}"
        candidates.update(c.id for c in queries.candidates(p.id))
        for c, out in queries.all_clips(p.id):
            clips[c.id] = c.title
            if draft_info is not None:
                cur = norm(draft_info(c))
                drafts.update({cur, norm(os.path.join(os.path.dirname(cur), c.id + ".json"))})
            if out:
                named[norm(out)] = f"Short · {c.title}"
                outputs[os.path.basename(norm(out))] = c.title
            for path in _paths(c.effects):
                named.setdefault(norm(path), f"Short · {c.title}")
    partials = {
        d.video_id
        for d in downloads.all()
        if d.status in ("queued", "downloading", "paused", "failed")
    }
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
    return References(
        sources, named, projects, clips, areas_sorted, outputs, drafts, busy, candidates, partials
    )


# ---------- cleanup suggestions: fixed rules, never age alone ----------

SUGGESTIONS: dict[str, tuple[str, str, str]] = {  # id -> (title, why, badge)
    "drafts": (
        "Old editor previews",
        "Previews of Shorts that were deleted, and older previews replaced by a newer one.",
        "Safe",
    ),
    "temp": (
        "Temporary files",
        "Scratch files of finished jobs. No job is running for these streams.",
        "Safe",
    ),
    "partials": (
        "Abandoned downloads",
        "Unfinished pieces of downloads that were completed, cancelled or removed.",
        "Safe",
    ),
    "copies": (
        "Exported copies identical to a render",
        "Byte-for-byte the same as a Short SPHURA keeps in its data folder. The render stays.",
        "Safe",
    ),
    "orphans": (
        "AI music and voice-overs nothing uses",
        "Made for an older version of a Short; no Short refers to them now.",
        "Safe after reference check",
    ),
    "renders": (
        "Renders of deleted or replaced Shorts",
        "No Short or reel points to these files any more.",
        "Safe after reference check",
    ),
    "thumbs": (
        "Thumbnails of moments that no longer exist",
        "Left over from an earlier analysis of the stream.",
        "Safe",
    ),
    "dups": (
        "Other exact duplicates",
        "The same file stored twice among SPHURA's outputs. One copy of each stays.",
        "Confirm",
    ),
}


def suggest(entries: list[Entry], refs: References, dups: dict[str, str]) -> list[dict[str, Any]]:
    """Group deletable files by rule. A file is suggested by at most one rule."""
    picked: dict[str, list[Entry]] = {k: [] for k in SUGGESTIONS}
    taken: set[str] = set()
    renders_by_hash = {
        h for p, h in dups.items() if refs.project_of(p) and "renders" in p.split(os.sep)
    }

    def add(rule: str, e: Entry) -> None:
        if e.path not in taken and e.category in DELETABLE:
            taken.add(e.path)
            picked[rule].append(e)

    for e in entries:
        parts = e.path.split(os.sep)
        named = e.path in refs.named
        busy = refs.project_of(e.path) in refs.busy
        kind = parts[parts.index("projects") + 2] if refs.project_of(e.path) else ""
        if busy:
            continue
        if kind == "drafts" and e.path not in refs.drafts:
            add("drafts", e)
        elif kind == "tmp":
            add("temp", e)
        elif e.category == "temp" and ".sphura-partial" in parts:
            vid = (
                parts[parts.index(".sphura-partial") + 1]
                if len(parts) > parts.index(".sphura-partial") + 1
                else ""
            )
            if vid not in refs.partials:
                add("partials", e)
        elif e.category == "exports" and dups.get(e.path) in renders_by_hash:
            add("copies", e)
        elif kind in ("music", "voice") and not named:
            add("orphans", e)
        elif kind == "renders" and not named:
            add("renders", e)
        elif kind == "thumbs" and os.path.splitext(parts[-1])[0] not in refs.candidates:
            add("thumbs", e)
    seen: set[str] = set()  # remaining duplicates: keep the first (oldest) of each group
    for e in sorted((e for e in entries if e.path in dups), key=lambda e: e.modified):
        h = dups[e.path]
        if h not in seen:
            seen.add(h)
        elif not (e.path in refs.named or e.path in refs.drafts):
            add("dups", e)
    out = []
    for k, (title, why, badge) in SUGGESTIONS.items():
        if items := picked[k]:
            items.sort(key=lambda e: -e.size)
            out.append(
                {
                    "id": k,
                    "title": title,
                    "why": why,
                    "badge": badge,
                    "files": len(items),
                    "bytes": sum(e.size for e in items),
                    "ids": [fid(e.path) for e in items],
                    "sample": [_row(e) for e in items[:50]],
                }
            )
    return out
