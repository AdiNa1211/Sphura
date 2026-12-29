"""Trends: what is going round right now, how hot it still is, and which of our forms fits it.

A trend here is a format (how a video is told), not a topic or a song. The starting set was
researched by hand with its sources; a refresh measures it again on YouTube and looks for new
formats: a phrase that many different channels suddenly use in their titles."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from sphura.pipeline.trend_forms import FORM_NOTES

SEED_FILE = Path(__file__).resolve().parent.parent / "data" / "trends.json"
STAGES = ("rising", "peaking", "steady", "fading")
HEAT = {"rising": 1.0, "peaking": 0.8, "steady": 0.6, "fading": 0.3}
STALE_DAYS = 21  # a trend nobody has confirmed for this long is treated as fading
GONE_DAYS = 45  # and for this long, it is dropped
WINDOW_H = 72.0  # "now": what was uploaded in the last three days
RISE, HOLD = 1.25, 0.7  # this window against an earlier reading
MIN_CHANNELS = 3  # fewer channels than this is one creator's series, not a trend
# Broad looks across categories, so formats from outside gaming are found too
LOOKS = ("pov #shorts", "skit #shorts", "storytime #shorts", "animation meme #shorts",
         "roblox story #shorts", "edit #shorts", "football #shorts", "challenge #shorts",
         "trend #shorts")  # fmt: skip


@lru_cache(maxsize=1)
def seed() -> tuple[dict[str, Any], ...]:
    data = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    return tuple(data["trends"])


def _age_days(iso: str, today: date) -> float:
    try:
        return (today - date.fromisoformat(iso[:10])).days
    except ValueError:
        return 1e6


def stage_of(t: dict[str, Any], today: date) -> str | None:
    """The stage to show today; None when the trend is over."""
    if (end := t.get("ends")) and _age_days(end, today) > 0:
        return None
    age = _age_days(str(t.get("checked") or ""), today)
    if age > GONE_DAYS:
        return None
    stage = t.get("stage") if t.get("stage") in STAGES else "steady"
    return "fading" if age > STALE_DAYS else str(stage)


def heat(t: dict[str, Any], today: date) -> float:
    s = stage_of(t, today)
    return HEAT[s] if s else 0.0


# ---------------------------------------------------------------- measuring


def _hours(published: str, now: datetime) -> float:
    try:
        at = datetime.fromisoformat(published.replace("Z", "+00:00"))
    except ValueError:
        return 1e6
    return max((now - at).total_seconds() / 3600, 1.0)


def flat(item: dict[str, Any]) -> dict[str, Any]:
    """The few fields we need of a YouTube API video."""
    sn, st = item.get("snippet") or {}, item.get("statistics") or {}
    return {"id": item.get("id", ""), "title": sn.get("title", ""),
            "channel": sn.get("channelTitle", ""), "published": sn.get("publishedAt", ""),
            "views": int(st.get("viewCount") or 0)}  # fmt: skip


def measure(videos: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """One reading: views a day of the ten strongest recent uploads, and how many channels."""
    recent = [v for v in videos if _hours(v["published"], now) <= WINDOW_H]
    pace = sorted((v["views"] / (_hours(v["published"], now) / 24) for v in recent), reverse=True)
    return {"at": now.isoformat(timespec="seconds"), "pace": round(sum(pace[:10])),
            "channels": len({v["channel"] for v in recent}), "videos": len(recent)}  # fmt: skip


def judge(history: list[dict[str, Any]], old_stage: str) -> tuple[str, float | None]:
    """(stage, growth) from the readings. Growth compares the same three-day window with one
    taken two or more days ago; with no earlier reading the researched stage stands."""
    if not history:
        return old_stage, None
    now = history[-1]
    if now["channels"] < MIN_CHANNELS:
        return "fading", None
    t = datetime.fromisoformat(now["at"])
    before = [h for h in history[:-1] if (t - datetime.fromisoformat(h["at"])).days >= 2]
    if not before or not before[-1]["pace"]:
        return old_stage, None
    growth = now["pace"] / before[-1]["pace"]
    stage = "rising" if growth >= RISE else "peaking" if growth >= HOLD else "fading"
    return stage, round(growth, 2)


def examples(videos: list[dict[str, Any]], n: int = 4) -> list[dict[str, Any]]:
    """The most viewed, one per channel."""
    out: list[dict[str, Any]] = []
    for v in sorted(videos, key=lambda v: -v["views"]):
        if all(v["channel"] != o["channel"] for o in out):
            out.append({"platform": "YouTube", "video_id": v["id"], "title": v["title"][:110],
                        "url": f"https://www.youtube.com/shorts/{v['id']}",
                        "channel": v["channel"], "views": v["views"],
                        "published": v["published"][:10]})  # fmt: skip
        if len(out) == n:
            break
    return out


# ---------------------------------------------------------------- discovering

_STOP = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "at", "for", "with", "my", "your",
    "his", "her", "our", "their", "this", "that", "these", "those", "is", "are", "was", "be",
    "been", "it", "its", "i", "you", "he", "she", "we", "they", "me", "him", "us", "them", "do",
    "does", "did", "not", "no", "so", "if", "as", "by", "from", "up", "out", "off", "over",
    "all", "just", "how", "what", "when", "who", "why", "which", "can", "will", "new", "best",
    "top", "part", "episode", "ep", "vs", "shorts", "short", "youtube", "viral", "trending",
    "trend", "video", "videos", "funny", "fyp", "foryou", "subscribe", "like", "watch", "full",
    "official", "live", "hd", "4k",
}  # fmt: skip


def _words(title: str) -> list[str]:
    t = re.sub(r"#\S+|https?://\S+|\|.*$", " ", title.lower())
    return re.findall(r"[a-z0-9']+", t)


def phrases(videos: list[dict[str, Any]], known: list[str]) -> list[dict[str, Any]]:
    """Phrases of 3 to 6 words that several channels put in recent titles, strongest first.
    That is how a new format shows up: people copy its first line."""
    seen: dict[tuple[str, ...], dict[str, dict[str, Any]]] = defaultdict(dict)
    for v in videos:
        w = _words(v["title"])
        for n in range(3, 7):
            for i in range(len(w) - n + 1):
                g = tuple(w[i : i + n])
                if sum(1 for x in g if x not in _STOP) >= 1:
                    best = seen[g].get(v["channel"])
                    if best is None or v["views"] > best["views"]:
                        seen[g][v["channel"]] = v
    found: list[dict[str, Any]] = []
    for g, by in seen.items():
        text = " ".join(g)
        if len(by) < MIN_CHANNELS or any(k in text or text in k for k in known if k):
            continue
        vids = sorted(by.values(), key=lambda v: -v["views"])
        score = len(by) * math.log10(sum(v["views"] for v in vids) + 10)
        found.append({"phrase": text, "channels": len(by), "videos": vids[:6], "score": score})
    found.sort(key=lambda f: (-f["score"], -len(f["phrase"])))
    out: list[dict[str, Any]] = []
    for f in found:  # "in this town everybody" and "this town everybody gets" are one thing
        ids = {v["id"] for v in f["videos"]}
        if not any(len(ids & {v["id"] for v in o["videos"]}) >= 2 for o in out):
            out.append(f)
    return out[:12]


EXPLAIN_SYSTEM = (
    "You study viral short videos for a gaming editor. You get phrases that many channels "
    "suddenly share in their titles, with example titles and views. For each phrase decide "
    "whether it is a FORMAT (a way of telling a video that others can copy) or only a topic, a "
    "product, a person or a song. Judge only from what is given; do not invent facts."
)


def explain_schema() -> dict[str, Any]:
    text = {"type": "string"}
    return {
        "type": "object", "required": ["trends"],
        "properties": {"trends": {"type": "array", "items": {
            "type": "object",
            "required": ["n", "is_format", "name", "mechanic", "why", "gaming", "form"],
            "properties": {
                "n": {"type": "integer"}, "is_format": {"type": "boolean"}, "name": text,
                "mechanic": text, "why": text, "gaming": text,
                "form": {"type": "string", "enum": [*FORM_NOTES, "ai", "none"]}}}}},
    }  # fmt: skip


def explain_prompt(found: list[dict[str, Any]]) -> str:
    rows = [
        f'{i + 1}. "{f["phrase"]}" ({f["channels"]} channels): '
        + " / ".join(f"{v['title'][:80]} [{v['views']:,} views]" for v in f["videos"][:4])
        for i, f in enumerate(found)
    ]
    forms = "\n".join(f"- {k}: {v}" for k, v in FORM_NOTES.items())
    return (
        "Phrases:\n"
        + "\n".join(rows)
        + "\n\nForms our editor can already cut:\n"
        + forms
        + "\n- ai: a clear format, but none of the above\n- none: cannot be told with gameplay\n\n"
        "For each phrase: name (short), mechanic (how the video is built, one sentence), why (why "
        "people watch it, one sentence), gaming (how to retell it with real clips of an action "
        "game, one sentence), form."
    )


def adopt(
    found: list[dict[str, Any]], answer: dict[str, Any], now: datetime
) -> list[dict[str, Any]]:
    """New trends from the model's reading. It can only name phrases it was given."""
    out = []
    for r in answer.get("trends") or []:
        i = r.get("n")
        if not isinstance(i, int) or not 1 <= i <= len(found) or not r.get("is_format"):
            continue
        f, form = found[i - 1], str(r.get("form"))
        out.append(_found(f, now) | {
            "name": str(r.get("name") or f["phrase"])[:60],
            "mechanic": str(r.get("mechanic") or "")[:240], "why": str(r.get("why") or "")[:240],
            "gaming": str(r.get("gaming") or "")[:240],
            "form": form if form in (*FORM_NOTES, "ai") else "",
        })  # fmt: skip
    return out


def spot_schema() -> dict[str, Any]:
    text = {"type": "string"}
    item = {"name": text, "mechanic": text, "why": text, "gaming": text,
            "videos": {"type": "array", "items": {"type": "integer"}},
            "tellable": {"type": "boolean"}}  # fmt: skip
    return {"type": "object", "required": ["formats"], "properties": {"formats": {
        "type": "array", "items": {"type": "object", "required": list(item),
                                   "properties": item}}}}  # fmt: skip


def spot_prompt(videos: list[dict[str, Any]], news: list[str], known: list[str]) -> str:
    rows = [f"{i + 1}. {v['title'][:90]} [{v['views']:,} views, {v['channel'][:24]}]"
            for i, v in enumerate(videos)]  # fmt: skip
    return "\n".join([
        "This week's most viewed Shorts:", *rows,
        *(["", "Trend news:", *(f"- {n[:120]}" for n in news[:20])] if news else []), "",
        "Already known: " + "; ".join(known[:30]), "",
        "Name up to 5 storytelling FORMATS that at least three different channels above are using "
        "right now: a way to build a video (a rule, a role, a structure, a kind of twist), not a "
        "topic, a game, a song or a person. For each: name (short), mechanic (how such a video is "
        "built, one or two sentences a writer can copy), why (why people watch to the end), videos "
        "(the numbers above that prove it), gaming (how real gameplay clips could tell it), "
        "tellable (can it be told with narration over gameplay?). Fewer is better than a guess.",
    ])  # fmt: skip


def spotted(
    videos: list[dict[str, Any]], answer: dict[str, Any], known: list[str], now: datetime
) -> list[dict[str, Any]]:
    """Formats the model found, kept only when three channels in the list really back them."""
    out: list[dict[str, Any]] = []
    taken = {k.lower() for k in known}
    for r in (answer.get("formats") or [])[:5]:
        ids = [i for i in r.get("videos") or [] if isinstance(i, int) and 1 <= i <= len(videos)]
        vids = [videos[i - 1] for i in dict.fromkeys(ids)]
        name = str(r.get("name") or "").strip()[:60]
        if len({v["channel"] for v in vids}) < MIN_CHANNELS or not name or name.lower() in taken:
            continue
        if not r.get("mechanic"):
            continue
        taken.add(name.lower())
        found = {"phrase": name.lower(), "channels": len({v["channel"] for v in vids}),
                 "videos": vids}  # fmt: skip
        out.append(_found(found, now) | {
            "name": name, "mechanic": str(r["mechanic"])[:300],
            "why": str(r.get("why") or "")[:240],
            "gaming": str(r.get("gaming") or "")[:240], "form": "ai" if r.get("tellable") else "",
            "evidence": f"Seen on {found['channels']} channels in this week's most viewed Shorts",
        })  # fmt: skip
    return out


def unread(found: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """The strongest phrases as they are, when no local AI is running to read them."""
    return [_found(f, now) for f in found[:4]]


def _found(f: dict[str, Any], now: datetime) -> dict[str, Any]:
    return {
        "id": "yt-" + re.sub(r"[^a-z0-9]+", "-", f["phrase"]).strip("-"), "name": f["phrase"],
        "phrase": f["phrase"], "platforms": ["YouTube Shorts"], "stage": "rising",
        "mechanic": "", "why": "", "gaming": "", "form": "", "found": True,
        "first_seen": now.date().isoformat(), "checked": now.date().isoformat(),
        "examples": examples(f["videos"]), "sources": [],
        "evidence": f"{f['channels']} channels used this line in the last week",
    }  # fmt: skip


def today() -> date:
    return datetime.now(UTC).date()
