"""Effects as editable blocks on the timeline.

One table says, for every effect the renderer knows, how it shows on the timeline and which
of its settings you can change. The editor, the save check and the renderer all read the
same stored effect dicts (`clip.effects`); nothing here is a second effect system.

Times are on the pre-speed timeline (cold open included), like speed pieces.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

POINT, RANGE, WHOLE = "point", "range", "whole"
MIN_LEN_S = 0.04
SFX_SHOW_S = 0.3  # a sound has no length of its own; this is only how wide its block is drawn


@dataclass(frozen=True, slots=True)
class Param:
    key: str
    label: str
    lo: float
    hi: float
    default: float
    step: float = 0.01
    choices: tuple[str, ...] = ()  # a pick-list instead of a slider


@dataclass(frozen=True, slots=True)
class Kind:
    label: str
    group: str  # motion | hit | look | sound: sets the block's colour
    shape: str  # POINT (t_s + dur_s), RANGE (start_s..end_s) or WHOLE (the whole Short)
    params: tuple[Param, ...] = ()
    length_s: float = 0.2  # length of a new block


KINDS: dict[str, Kind] = {
    "punch": Kind(
        "Zoom punch",
        "motion",
        POINT,
        (
            Param("zoom", "Zoom", 1.02, 1.6, 1.1),
            Param("shake", "Camera shake", 0, 1, 1, 1),
        ),
        0.45,
    ),
    "push": Kind("Push-in", "motion", RANGE, (Param("zoom", "Zoom", 0.01, 0.3, 0.07),), 2.0),
    "flash": Kind("Flash", "hit", POINT, (Param("strength", "Brightness", 0.1, 1.0, 0.6),), 0.1),
    "rgb": Kind("RGB split", "hit", POINT, (Param("shift", "Split (px)", 1, 30, 7, 1),), 0.15),
    "glitch": Kind(
        "Glitch",
        "hit",
        POINT,
        (
            Param("shift", "Split (px)", 2, 40, 16, 1),
            Param("noise", "Noise", 0, 60, 28, 1),
        ),
        0.16,
    ),
    "pixel": Kind(
        "Pixel smear", "hit", POINT, (Param("block", "Block size (px)", 8, 96, 36, 1),), 0.2
    ),
    "ghost": Kind("Motion trail", "look", RANGE, (), 1.0),
    "vignette": Kind("Vignette", "look", RANGE, (Param("angle", "Strength", 0.3, 1.2, 0.75),), 1.0),
    "letterbox": Kind(
        "Letterbox bars", "look", RANGE, (Param("bar", "Bar height", 0.04, 0.2, 0.1),), 3.0
    ),
    "grade": Kind(
        "Colour grade",
        "look",
        WHOLE,
        (
            Param("contrast", "Contrast", 0.7, 1.6, 1.08),
            Param("saturation", "Saturation", 0.0, 2.0, 1.18),
            Param("gamma", "Gamma", 0.7, 1.3, 0.98),
            Param("tint", "Tint", 0, 1, 0, 1, ("none", "cool")),
        ),
        0.0,
    ),
    "duck": Kind("Game audio dip", "sound", RANGE, (Param("db", "Dip (dB)", 3, 24, 9, 0.5),), 0.4),
    "sfx": Kind(
        "Sound effect",
        "sound",
        POINT,
        (
            Param("kind", "Sound", 0, 0, 0, 1, ("hit", "whoosh", "riser", "boom")),
            Param("gain_db", "Volume (dB)", -24, 6, -4, 0.5),
        ),
        SFX_SHOW_S,
    ),
}
EDITABLE = tuple(KINDS)


def spec() -> dict[str, Any]:
    """What the editor needs to draw and edit each effect."""
    return {
        t: {"label": k.label, "group": k.group, "shape": k.shape, "length_s": k.length_s,
            "params": [{"key": p.key, "label": p.label, "lo": p.lo, "hi": p.hi,
                        "default": p.default, "step": p.step, "choices": list(p.choices)}
                       for p in k.params]}
        for t, k in KINDS.items()
    }  # fmt: skip


def _value(e: dict[str, Any], p: Param) -> float | str:
    if p.choices:
        raw = e.get(p.key)
        if p.key == "tint":
            return "cool" if raw == "cool" else "none"
        return raw if raw in p.choices else p.choices[0]
    raw = e.get(p.key, p.default)
    if p.key == "shake":
        raw = 1 if raw else 0
    return float(raw)


def to_block(e: dict[str, Any]) -> dict[str, Any] | None:
    """A stored effect as a timeline block; None for types that aren't editable here."""
    k = KINDS.get(e.get("type", ""))
    if k is None or e.get("lore"):  # Lore detail zooms follow their line, not the timeline
        return None
    if k.shape == POINT:
        a = float(e.get("t_s", 0.0))
        b = a + (SFX_SHOW_S if e["type"] == "sfx" else float(e.get("dur_s", k.length_s)))
    elif k.shape == RANGE:
        a, b = float(e["start_s"]), float(e["end_s"])
    else:
        a, b = 0.0, 0.0
    return {
        "type": e["type"], "start_s": round(a, 3), "end_s": round(b, 3),
        "params": {p.key: _value(e, p) for p in k.params},
        "owner": e.get("owner", "ai"), "src_s": e.get("src_s"), "ref": e.get("ref"),
    }  # fmt: skip


def from_block(b: dict[str, Any], total_s: float) -> dict[str, Any] | None:
    """A block from the editor as a stored effect, clamped to what the renderer can do.
    None when it isn't a known effect or has no length left."""
    t = b.get("type")
    k = KINDS.get(t) if isinstance(t, str) else None
    if k is None:
        return None
    e: dict[str, Any] = {"type": t}
    given = b.get("params") or {}
    for p in k.params:
        v = given.get(p.key, p.default)
        if p.choices:
            if p.key == "tint":
                if v == "cool":
                    e["tint"] = "cool"
            else:
                e[p.key] = v if v in p.choices else p.choices[0]
        elif p.key == "shake":
            e["shake"] = bool(v)
        else:
            e[p.key] = round(min(max(float(v), p.lo), p.hi), 3)
    if k.shape == WHOLE:
        pass
    else:
        a = min(max(float(b.get("start_s", 0.0)), 0.0), max(total_s - MIN_LEN_S, 0.0))
        end = min(max(float(b.get("end_s", a + k.length_s)), a + MIN_LEN_S), total_s)
        if end - a < MIN_LEN_S - 1e-6:
            return None
        if k.shape == POINT:
            e["t_s"] = round(a, 3)
            if t != "sfx":
                e["dur_s"] = round(end - a, 3)
        else:
            e["start_s"], e["end_s"] = round(a, 3), round(end, 3)
    if b.get("ref"):
        e["ref"] = str(b["ref"])
    if b.get("owner") == "user":
        e["owner"] = "user"
        e["src_s"] = None if b.get("src_s") is None else round(float(b["src_s"]), 3)
    return e
