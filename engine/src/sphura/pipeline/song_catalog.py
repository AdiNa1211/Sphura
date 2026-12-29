"""The verified song catalog: real songs with their licence, read from data/songs.json.

Metadata only (no audio). Every entry was checked on its source page; nothing here is
written by an AI, and the matcher can only return what is listed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CATALOG_FILE = Path(__file__).resolve().parent.parent / "data" / "songs.json"
LICENCE_LABELS = {
    "free_no_credit": "Free, no credit needed",
    "safe_with_credit": "Free with credit",
    "commercial": "Copyrighted: claims likely",
    "unknown": "Licence unknown",
}
SAFE = ("free_no_credit", "safe_with_credit")


@dataclass(frozen=True, slots=True)
class Song:
    id: str
    title: str
    artists: str
    genre: str
    bpm: int | None
    length_s: int | None
    moods: tuple[str, ...]
    source: str
    url: str
    licence: str
    licence_note: str
    credit: str
    checked: str

    @property
    def safe(self) -> bool:
        return self.licence in SAFE

    @property
    def name(self) -> str:
        return f"{self.artists} - {self.title}"


@lru_cache(maxsize=1)
def catalog() -> tuple[Song, ...]:
    raw = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    return tuple(
        Song(
            id=s["id"], title=s["title"], artists=s["artists"], genre=s["genre"],
            bpm=s.get("bpm"), length_s=s.get("length_s"), moods=tuple(s.get("moods") or ()),
            source=s["source"], url=s["url"], licence=s["licence"],
            licence_note=s.get("licence_note", ""), credit=s.get("credit", ""),
            checked=s.get("checked", ""),
        )
        for s in raw["songs"]
    )  # fmt: skip
