"""The creative director: the LLM invents an edit nobody wrote a recipe for.

It reads the story bible as text and answers with a screenplay in the same shot language the
recipes use. Everything it says is checked against the recording (times, lengths, sound names,
speeds) and anything off is dropped, so a confused model gives a plainer edit, never a
broken one."""

from __future__ import annotations

import json
import logging
from typing import Any

from sphura.pipeline.screenplay import Card, Screenplay, Shot, fit_to
from sphura.pipeline.sfx import SOUNDS
from sphura.pipeline.story import Bible
from sphura.ports.ai import LLMProvider, LLMRequest

log = logging.getLogger(__name__)
MAX_SHOTS, MAX_SHOT_S, MAX_TEXT = 14, 20.0, 34

SYSTEM = (
    "You are a professional YouTube gaming editor. You are given what happened in one stream "
    "recording. Invent ONE edit with a clear concept that a viewer would not expect: a story "
    "shape, a joke format, a structure borrowed from somewhere else. Not a plain highlight reel. "
    "Use only moments from the list. Every time is in seconds of the recording. Cut hard: "
    "short shots, speed changes that mean something, sounds that match what is on screen, a "
    "few words of on-screen text per shot at most. Never invent events that are not listed."
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "logline": {"type": "string"},
        "title": {"type": "string"},
        "why": {"type": "array", "items": {"type": "string"}},
        "shots": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "a": {"type": "number"},
                    "b": {"type": "number"},
                    "speed": {"type": "number"},
                    "slow_at": {"type": "number"},
                    "freeze_at": {"type": "number"},
                    "punch_at": {"type": "number"},
                    "sfx": {"type": "string", "enum": [*SOUNDS, "none"]},
                    "sfx_at": {"type": "number"},
                    "text": {"type": "string"},
                    "text_at": {"type": "number"},
                },
                "required": ["a", "b"],
            },
        },
    },
    "required": ["name", "logline", "shots"],
}


def _num(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        return min(max(float(v), lo), hi)
    except (TypeError, ValueError):
        return default


def parse(raw: dict[str, Any], bible: Bible) -> Screenplay | None:
    shots: list[Shot] = []
    for s in (raw.get("shots") or [])[:MAX_SHOTS]:
        if not isinstance(s, dict):
            continue
        a = _num(s.get("a"), 0.0, bible.duration_s, -1.0)
        b = _num(s.get("b"), 0.0, bible.duration_s, -1.0)
        if a < 0 or b - a < 0.6:
            continue
        b = min(b, a + MAX_SHOT_S)
        shot = Shot(a, b, speed=round(_num(s.get("speed"), 0.25, 4.0, 1.0), 2))
        if (t := s.get("slow_at")) is not None:
            t = _num(t, a, b, a)
            shot.ramps.append((t - 0.4, t + 1.2, 0.35))
        if (t := s.get("freeze_at")) is not None:
            shot.freezes.append(_num(t, a, b, a))
        if (t := s.get("punch_at")) is not None:
            shot.punches.append((_num(t, a, b, a), 1.22, True))
        if s.get("sfx") in SOUNDS:
            shot.sfx.append((_num(s.get("sfx_at"), a, b, a), str(s["sfx"]), -6.0))
        text = str(s.get("text") or "").strip()[:MAX_TEXT]
        if text:
            shot.cards.append(Card(text, _num(s.get("text_at"), a, b, a + 0.2), 1.6, "hook", 0.5))
        shots.append(shot)
    if len(shots) < 3:
        return None
    return fit_to(
        Screenplay(
            "wildcard", str(raw.get("name") or "AI Director")[:40],
            str(raw.get("logline") or "")[:200], shots,
            title=str(raw.get("title") or raw.get("name") or "")[:90], fit=0.6,
            why=[str(w)[:140] for w in (raw.get("why") or [])[:6]],
        ),
        bible.duration_s,
    )  # fmt: skip


def direct(
    llm: LLMProvider | None, bible: Bible, seed: int = 0, brief: str = ""
) -> Screenplay | None:
    """`brief`: a format to follow (a trend's mechanic) instead of inventing one."""
    if llm is None or not bible.beats:
        return None
    prompt = (
        f"{bible.digest()}\n\nWrite one edit, 25 to 55 seconds long. Concept first (name, "
        f"logline: what the viewer gets and why it works), then the shots. Variation {seed}."
        + (f"\nUse this format, retold with the events above: {brief}" if brief else "")
    )
    try:
        resp = llm.complete(
            LLMRequest(system=SYSTEM, prompt=prompt, json_schema=SCHEMA, max_tokens=1800)
        )
        return parse(json.loads(resp.text), bible)
    except Exception as e:
        log.warning("the creative director failed with %s: %s", llm.info.name, e)
        return None
