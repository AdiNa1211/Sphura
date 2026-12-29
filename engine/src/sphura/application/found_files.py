"""Recordings that were renamed or moved are found again by themselves.

A recording is known by its content (size, first and last bytes), not by its name. When its file
is not where it was, the places it most likely went are looked through and the new path is kept."""

from __future__ import annotations

import contextlib
import itertools
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from sphura.application.ingest import fast_fingerprint
from sphura.domain.models import MediaAsset
from sphura.ports.repositories import MediaAssetRepository
from sphura.ports.storage import SourceReader

log = logging.getLogger(__name__)
DEEP, MOST_FOLDERS = 3, 400  # how far around the old place is looked
AGAIN_S = 15.0  # a file that wasn't found is looked for again after this long


class FoundAssets:
    """The media repository, with paths that follow a renamed or moved file."""

    def __init__(self, inner: MediaAssetRepository, reader: SourceReader) -> None:
        self._inner, self._reader = inner, reader
        self._missed: dict[str, float] = {}
        self._lock = threading.Lock()

    def add(self, asset: MediaAsset) -> None:
        self._inner.add(asset)

    def update(self, asset: MediaAsset) -> None:
        self._inner.update(asset)

    def find_by_fingerprint(self, fingerprint: str) -> list[MediaAsset]:
        return self._inner.find_by_fingerprint(fingerprint)

    def get(self, asset_id: str) -> MediaAsset | None:
        a = self._inner.get(asset_id)
        return self._follow(a) if a is not None else None

    def list_for_project(self, project_id: str) -> list[MediaAsset]:
        return [self._follow(a) for a in self._inner.list_for_project(project_id)]

    def _follow(self, a: MediaAsset) -> MediaAsset:
        if os.path.isfile(a.source_uri):
            return a
        with self._lock:
            if time.monotonic() - self._missed.get(a.id, -AGAIN_S) < AGAIN_S:
                return a
            now = self._inner.get(a.id)  # another thread may have found it meanwhile
            if now is not None and os.path.isfile(now.source_uri):
                return now
            new = self._search(a)
            if new is None:
                self._missed[a.id] = time.monotonic()
                return a
            log.info("%s is now %s", a.source_uri, new)
            a.source_uri = new
            self._inner.update(a)
            return a

    def _search(self, a: MediaAsset) -> str | None:
        for path in _nearby(Path(a.source_uri), a.size_bytes):
            try:
                if fast_fingerprint(self._reader, path, a.size_bytes) == a.fingerprint:
                    return path
            except OSError:
                continue
        return None


def _nearby(old: Path, size: int) -> Iterator[str]:
    """Files of exactly this size in and around the old folder. Only sizes are read, so a few
    hundred folders take a moment."""
    seen: set[str] = set()
    for folder in _folders(old.parent):
        if folder in seen:
            continue
        seen.add(folder)
        try:
            with os.scandir(folder) as found:
                for f in found:
                    if f.is_file() and f.stat().st_size == size:
                        yield str(Path(f.path))
        except OSError:
            continue


def _folders(home: Path) -> Iterator[str]:
    """The old folder first, then outwards from it: nearest folders first, a few levels deep."""
    top = home
    while not top.is_dir() and top != top.parent:
        top = top.parent  # a renamed folder: start from what is still there
    queue = [(str(top), 0), (str(top.parent), DEEP - 1)]
    for folder, _ in itertools.islice(_grow(queue), MOST_FOLDERS):
        yield folder


def _grow(queue: list[tuple[str, int]]) -> Iterator[tuple[str, int]]:
    while queue:
        folder, deep = queue.pop(0)
        yield folder, deep
        if deep >= DEEP:
            continue
        with contextlib.suppress(OSError), os.scandir(folder) as found:
            queue += [(f.path, deep + 1) for f in found if f.is_dir()]
