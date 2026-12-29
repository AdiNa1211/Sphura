"""Ranks the verified catalog for a Short: playbook rules first, the local LLM re-ranks.

The LLM can only answer with catalog ids, and anything else it says is dropped, so a
recommendation is always a real, checked song.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from sphura.pipeline.effects import MusicTrack
from sphura.pipeline.music_brief import Brief, as_prompt
from sphura.pipeline.song_catalog import LICENCE_LABELS, Song, catalog
from sphura.ports.ai import LLMProvider, LLMRequest

log = logging.getLogger(__name__)

TOP_N = 8
RERANK_N = 15
# Genre keyword -> mood -> points: an editor's playbook for gaming Shorts
GENRE_FIT: dict[str, dict[str, float]] = {
    "brazilian phonk": {"combat": 30, "boss": 22, "dark": 14, "light": 12, "story": 2},
    "phonk": {"boss": 30, "dark": 30, "combat": 26, "light": 8, "story": 6},
    "witch house": {"dark": 28, "boss": 24, "story": 20, "combat": 10, "light": 2},
    "trap": {"boss": 24, "combat": 24, "dark": 18, "light": 14, "story": 10},
    "dubstep": {"boss": 26, "combat": 24, "dark": 14, "light": 6, "story": 14},
    "drum & bass": {"combat": 28, "boss": 20, "light": 8, "dark": 10, "story": 2},
    "complextro": {"combat": 22, "boss": 16, "light": 14, "dark": 6, "story": 2},
    "house": {"light": 22, "combat": 12, "story": 10, "boss": 8, "dark": 6},
}
MOOD_WORDS = {
    "boss": ("dark", "heavy", "fear", "angry", "scary", "suspense", "gloomy"),
    "dark": ("dark", "gloomy", "mysterious", "fear", "scary"),
    "combat": ("energetic", "restless", "chasing", "angry", "heavy"),
    "light": ("uplifting", "quirky", "laid back", "energetic"),
    "story": ("mysterious", "dreamy", "gloomy", "sentimental"),
}


@dataclass(slots=True)
class Rec:
    song: Song
    score: int
    why: str
    part: str
    path: str | None = None
    start_offset_s: float | None = None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _local(song: Song, tracks: list[MusicTrack]) -> MusicTrack | None:
    """The file in the music folder that is this song (matched on its title)."""
    key = _norm(song.title)
    if len(key) < 4:
        return None
    return next((t for t in tracks if key in _norm(Path(t.path).stem)), None)


def _rules(s: Song, b: Brief) -> tuple[float, list[str]]:
    why: list[str] = []
    pts = 0.0
    g = s.genre.lower()
    fit = next((v for k, v in GENRE_FIT.items() if k in g), {})
    pts += fit.get(b.mood, 8.0)
    if fit.get(b.mood, 0) >= 24:
        why.append(f"{s.genre} suits a {b.mood} moment")
    if s.bpm:
        mid = (b.bpm_lo + b.bpm_hi) / 2
        d = (
            0.0
            if b.bpm_lo <= s.bpm <= b.bpm_hi
            else min(abs(s.bpm - b.bpm_lo), abs(s.bpm - b.bpm_hi))
        )
        pts += max(0.0, 30 - d * 0.9)
        if d == 0:
            why.append(f"{s.bpm} BPM fits the pace")
        elif abs(s.bpm - mid) > 45:
            pts -= 8
        elif s.bpm * 2 and b.bpm_lo <= s.bpm * 2 <= b.bpm_hi:
            pts += 4  # half-time feel
    else:
        pts += 10  # tempo unknown: neither rewarded nor punished much
    hits = sum(1 for m in s.moods if m in MOOD_WORDS.get(b.mood, ()))
    pts += min(15, hits * 4)
    if hits >= 2:
        why.append("moods: " + ", ".join(m for m in s.moods if m in MOOD_WORDS[b.mood])[:40])
    if s.length_s and s.length_s < b.length_s * 0.9:
        pts -= 12
        why.append("shorter than the Short")
    if b.dialogue_share > 0.3 and "feat." in s.title.lower():
        pts -= 10
    if s.safe:
        pts += 10
    return pts, why


def match(
    brief: Brief,
    tracks: list[MusicTrack],
    game: str | None,
    what: str,
    llm: LLMProvider | None,
    safe_only: bool = True,
) -> list[Rec]:
    pool = [s for s in catalog() if s.safe or not safe_only]
    scored: list[Rec] = []
    for s in pool:
        pts, why = _rules(s, brief)
        local = _local(s, tracks)
        if local:
            pts += 6
        scored.append(Rec(s, max(0, min(100, round(pts))), "; ".join(why[:3]) or s.genre,
                          "", local.path if local else None))  # fmt: skip
    scored.sort(key=lambda r: -r.score)
    top = scored[:RERANK_N]
    top = _rerank(top, brief, game, what, llm)[:TOP_N]
    for r in top:
        r.part, r.start_offset_s = _part(r, brief, tracks)
    return top


def _rerank(recs: list[Rec], brief: Brief, game: str | None, what: str,
            llm: LLMProvider | None) -> list[Rec]:  # fmt: skip
    if llm is None or len(recs) < 3:
        return recs
    lines = [f"{r.song.id}: {r.song.name} | {r.song.genre} | "
             f"{r.song.bpm or '?'} BPM | {', '.join(r.song.moods) or 'no mood tags'}"
             for r in recs]  # fmt: skip
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"ranking": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "why": {"type": "string"}},
            "required": ["id", "why"]}}},
        "required": ["ranking"],
    }  # fmt: skip
    try:
        resp = llm.complete(LLMRequest(
            system="You pick music for gaming YouTube Shorts. Rank ONLY the ids given, best "
                   "first, each with a reason of at most 15 words. Never add other songs.",
            prompt=as_prompt(brief, game, what) + "\nSongs:\n" + "\n".join(lines),
            json_schema=schema, max_tokens=500))  # fmt: skip
        order = json.loads(resp.text)["ranking"]
    except Exception as e:
        log.warning("song re-rank failed with %s: %s", getattr(llm.info, "name", "llm"), e)
        return recs
    by_id = {r.song.id: r for r in recs}
    out: list[Rec] = []
    for item in order:
        r = by_id.pop(str(item.get("id")), None)
        if r:
            r.why = str(item.get("why") or r.why).strip()[:140] or r.why
            out.append(r)
    return out + list(by_id.values())


def _part(r: Rec, b: Brief, tracks: list[MusicTrack]) -> tuple[str, float | None]:
    """Which part of the song to use. Exact only when the file is in the music folder."""
    t = next((x for x in tracks if x.path == r.path), None)
    if t is None:
        return "Use the first drop. Add the file to your music folder for the exact start.", None
    if b.key_hit_s is None or t.drop_s <= 0:
        return "Start from the beginning.", None
    off = max(0.0, t.drop_s - b.key_hit_s)
    return (
        f"Start the song at {off:.1f} s so its drop (at {t.drop_s:.1f} s) lands on your "
        f"key hit at {b.key_hit_s:.1f} s."
    ), round(off, 2)


def to_dict(r: Rec) -> dict[str, Any]:
    s = r.song
    return {
        "id": s.id, "title": s.title, "artists": s.artists, "genre": s.genre, "bpm": s.bpm,
        "length_s": s.length_s, "score": r.score, "why": r.why, "part": r.part,
        "licence": s.licence, "licence_label": LICENCE_LABELS.get(s.licence, s.licence),
        "licence_note": s.licence_note, "credit": s.credit, "source": s.source, "url": s.url,
        "search_url": "https://www.youtube.com/results?search_query=" + quote_plus(s.name),
        "in_library": r.path is not None, "path": r.path, "start_offset_s": r.start_offset_s,
    }  # fmt: skip


def rank_library(brief: Brief, tracks: list[MusicTrack]) -> list[dict[str, Any]]:
    """Scores the user's own music files from their analysed sound, best first."""
    songs = catalog()
    out: list[dict[str, Any]] = []
    for t in tracks:
        why: list[str] = []
        pts = 20.0
        bpm = round(60 / t.beat_s) if t.beat_s else 0
        if bpm:
            lo, hi = brief.bpm_lo, brief.bpm_hi
            mid = (lo + hi) / 2
            best = min(
                0.0 if lo <= x <= hi else min(abs(x - lo), abs(x - hi))
                for x in (bpm, bpm * 2, bpm / 2)
            )
            centre = min(abs(x - mid) for x in (bpm, bpm * 2, bpm / 2))
            pts += max(0.0, 35 - best * 1.2 - (centre * 0.3 if best == 0 else 0))
            if best == 0:
                why.append(f"{bpm} BPM fits the pace")
        if brief.mood in ("boss", "dark", "combat"):
            dark = max(0.0, min(1.0, (0.5 - t.brightness) / 0.3))
            pts += 12 * dark
            if dark > 0.5:
                why.append("dark, bassy sound")
        elif t.brightness >= 0.25:
            pts += 8
        build = max(0.0, min(10.0, t.dynamics_db))
        if brief.mood in ("boss", "combat"):
            pts += build
            if build >= 8:
                why.append("builds into a drop")
        if t.length_s >= brief.length_s:
            pts += 5
        else:
            pts -= 15
            why.append("shorter than the Short")
        pts *= 1.15
        key = _norm(t.name)
        known = next((s for s in songs if len(_norm(s.title)) >= 4 and _norm(s.title) in key), None)
        label = LICENCE_LABELS[known.licence] if known else "Not in the catalog: licence unknown"
        out.append({
            "path": t.path, "score": max(0, min(100, round(pts))),
            "why": "; ".join(why[:3]) or "plays at a similar pace",
            "licence_label": label, "safe": bool(known and known.safe),
        })  # fmt: skip
    out.sort(key=lambda r: -r["score"])
    return out
