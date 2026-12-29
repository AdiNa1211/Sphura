"""Editable sound clips on the death and kill tracks: stored in recording time so they
keep their place against the footage when cuts move, and turned into SFX events and
game-audio ducking at render."""

from __future__ import annotations

import uuid
from typing import Any

from sphura.domain.models import Clip
from sphura.pipeline import sfx

ROLES = ("death", "kill", "custom")
DEFAULT_KIND = {"death": "sad_trombone", "kill": "victory_hit"}
DEFAULT_GAIN_DB = {"death": -3.0, "kill": -2.0, "custom": 0.0}
DUCK_DB = {"death": 9.0, "kill": 6.0, "custom": 6.0}  # how far the game dips under each
LEAD_S = 0.05  # a death sound starts just before the screen goes red


def kinds_for(role: str) -> dict[str, str]:
    return sfx.KILL_SOUNDS if role == "kill" else sfx.DEATH_SOUNDS


def from_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The planner's death and kill moments as sound clips placed on them. A death is
    sounded a little early and a boss kill on the beat its bar empties."""
    out: list[dict[str, Any]] = []
    for e in events:
        role = e.get("role")
        if role not in DEFAULT_KIND:
            continue
        kind = DEFAULT_KIND[role]
        lead = sfx.ONSET_S.get(kind, 0.0) + (LEAD_S if role == "death" else 0.0)
        out.append(
            {"id": uuid.uuid4().hex[:8], "role": role, "kind": kind,
             "src_s": round(max(0.0, float(e["src_s"]) - lead), 3), "trim_s": 0.0,
             "dur_s": None, "gain_db": DEFAULT_GAIN_DB[role], "duck": True}
        )  # fmt: skip
    return out


def sanitize(items: list[dict[str, Any]], src_len: float) -> list[dict[str, Any]]:
    out = []
    for x in items[:60]:
        role = str(x["role"]) if x.get("role") in ROLES else "custom"
        kind = str(x.get("kind") or "")
        if kind not in sfx.SOUNDS:
            kind = DEFAULT_KIND.get(role, "hit")
        full = sfx.length_s(kind)
        trim = min(max(float(x.get("trim_s") or 0.0), 0.0), full - 0.05)
        dur = x.get("dur_s")
        dur = None if dur is None else min(max(float(dur), 0.05), full - trim)
        out.append({
            "id": str(x.get("id") or uuid.uuid4().hex[:8])[:12], "role": role, "kind": kind,
            "src_s": round(min(max(float(x.get("src_s") or 0.0), 0.0), src_len), 3),
            "trim_s": round(trim, 3), "dur_s": None if dur is None else round(dur, 3),
            "gain_db": round(min(max(float(x.get("gain_db") or 0.0), -30.0), 12.0), 1),
            "duck": x.get("duck") is not False, "muted": bool(x.get("muted")),
        })  # fmt: skip
    return out


def render_events(clip: Clip) -> tuple[list[dict[str, Any]], list[tuple[float, float, float]]]:
    """(SFX events on the output timeline, (start, end, depth_db) game-audio dips)."""
    events: list[dict[str, Any]] = []
    spans: list[tuple[float, float, float]] = []
    total = clip.output_duration_s
    for s in clip.publish.get("sounds") or []:
        if s.get("muted") or s.get("kind") not in sfx.SOUNDS:
            continue
        a = clip.to_output_time(clip.from_source_time(float(s["src_s"])))
        if a >= total:
            continue
        dur = s.get("dur_s")
        length = sfx.length_s(s["kind"]) - float(s.get("trim_s") or 0.0)
        length = length if dur is None else min(length, float(dur))
        events.append({"kind": s["kind"], "out_s": a, "gain_db": float(s.get("gain_db") or 0.0),
                       "trim_s": float(s.get("trim_s") or 0.0), "dur_s": dur})  # fmt: skip
        if s.get("duck", True):
            # The dip covers the sound's body, not its long tail
            spans.append((a, a + min(length, 1.6), DUCK_DB.get(s.get("role", "custom"), 6.0)))
    for e in clip.effects:
        if e.get("type") == "duck":
            a = clip.to_output_time(float(e["start_s"]))
            b = clip.to_output_time(float(e["end_s"]))
            if b > a and a < total:
                spans.append((a, b, float(e.get("db", 9.0))))
    return events, spans
