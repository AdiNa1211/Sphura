"""Keyframed motion of the whole picture: scale, pan and rotation, with easing.

Stored as `clip.publish["motion"]` = {prop: [{"t": s, "v": value, "ease": name}, ...]}.
Times are on the Short's own timeline (after speed changes, before any start screen).
A keyframe's `ease` shapes the move from it to the next keyframe.

The curves follow Remotion's interpolate/Easing and its default spring (damping 10,
mass 1, stiffness 100: damping ratio 0.5), written here in closed form. The same
maths runs in the editor (CSS transform on the preview) and here as an FFmpeg
expression for exports, so the preview and the file move alike.
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import Any

# prop: (label, low, high, neutral, unit)
PROPS: dict[str, tuple[str, float, float, float, str]] = {
    "scale": ("Zoom", 1.0, 3.0, 1.0, "x"),
    "x": ("Pan left/right", -1.0, 1.0, 0.0, ""),
    "y": ("Pan up/down", -1.0, 1.0, 0.0, ""),
    "rotation": ("Rotate", -30.0, 30.0, 0.0, "°"),
}
EASES: dict[str, str] = {
    "linear": "Linear",
    "ease_in": "Ease in",
    "ease_out": "Ease out",
    "ease_in_out": "Ease in-out",
    "spring": "Spring",
    "hold": "Hold",
}
MAX_KEYS = 60  # per property
_SPRING_T = 1.2  # seconds of spring time a whole move covers (settled by then)
_Z, _W0 = 0.5, 10.0
_WD = _W0 * math.sqrt(1 - _Z * _Z)


def ease(name: str, p: float) -> float:
    """Progress 0..1 through a move, shaped by an easing curve."""
    p = min(max(p, 0.0), 1.0)
    if name == "ease_in":
        return p**3
    if name == "ease_out":
        return 1 - (1 - p) ** 3
    if name == "ease_in_out":
        return 4 * p**3 if p < 0.5 else 1 - (-2 * p + 2) ** 3 / 2
    if name == "spring":
        t = p * _SPRING_T
        return 1 - math.exp(-_Z * _W0 * t) * (
            math.cos(_WD * t) + _Z * _W0 / _WD * math.sin(_WD * t)
        )
    if name == "hold":
        return 1.0 if p >= 1 else 0.0
    return p


def _ease_expr(name: str, p: str) -> str:
    if name == "ease_in":
        return f"pow({p},3)"
    if name == "ease_out":
        return f"(1-pow(1-{p},3))"
    if name == "ease_in_out":
        return f"if(lt({p},0.5),4*pow({p},3),1-pow(2-2*{p},3)/2)"
    if name == "spring":
        t = f"({p}*{_SPRING_T})"
        k = _Z * _W0 / _WD
        return f"(1-exp(-{_Z * _W0:g}*{t})*(cos({_WD:.6f}*{t})+{k:.6f}*sin({_WD:.6f}*{t})))"
    if name == "hold":
        return f"gte({p},1)"
    return p


def clean(m: Any, length_s: float = 1e9) -> dict[str, list[dict[str, Any]]]:
    """Keyframes from the editor or the assistant: known props only, values clamped,
    sorted by time, one per instant. Props with no keyframes are left out."""
    if not isinstance(m, dict):
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for prop, (_, lo, hi, _n, _u) in PROPS.items():
        keys = m.get(prop)
        if not isinstance(keys, list):
            continue
        got: dict[float, dict[str, Any]] = {}
        for k in keys[: MAX_KEYS * 2]:
            if not isinstance(k, dict):
                continue
            try:
                t = round(min(max(float(k["t"]), 0.0), length_s), 3)
                v = round(min(max(float(k["v"]), lo), hi), 3)
            except (KeyError, TypeError, ValueError):
                continue
            if t != t or v != v:
                continue
            got[t] = {
                "t": t,
                "v": v,
                "ease": k.get("ease") if k.get("ease") in EASES else "ease_in_out",
            }
        if got:
            out[prop] = [got[t] for t in sorted(got)][:MAX_KEYS]
    return out


def value(keys: list[dict[str, Any]], t: float, neutral: float) -> float:
    if not keys:
        return neutral
    if t <= keys[0]["t"]:
        return float(keys[0]["v"])
    for a, b in pairwise(keys):
        if t < b["t"]:
            p = (t - a["t"]) / max(b["t"] - a["t"], 1e-6)
            return float(a["v"] + (b["v"] - a["v"]) * ease(a["ease"], p))
    return float(keys[-1]["v"])


def expr(keys: list[dict[str, Any]], neutral: float, var: str = "t") -> str:
    """The same curve as `value`, as an FFmpeg expression of time."""
    if not keys:
        return f"{neutral:g}"
    out = f"{keys[-1]['v']:g}"
    for a, b in reversed(list(pairwise(keys))):
        d = max(b["t"] - a["t"], 1e-6)
        p = f"(({var}-{a['t']:g})/{d:g})"
        seg = f"({a['v']:g}+({b['v'] - a['v']:g})*{_ease_expr(a['ease'], p)})"
        out = f"if(lt({var},{b['t']:g}),{seg},{out})"
    return f"if(lt({var},{keys[0]['t']:g}),{keys[0]['v']:g},{out})"


def moves(m: dict[str, Any] | None) -> bool:
    """Whether the keyframes change the picture at all."""
    for prop, keys in clean(m).items():
        n = PROPS[prop][3]
        if any(abs(k["v"] - n) > 1e-3 for k in keys):
            return True
    return False


def filters(m: dict[str, Any] | None, w: int, h: int) -> str:
    """',scale..,rotate..,crop..' for a w x h picture; '' when nothing moves.
    Scale and rotate are about the centre; pan moves within the zoomed picture's spare
    room (x = 1: the right edge), so it never shows past the frame edge."""
    if not moves(m):
        return ""
    c = clean(m)
    s = expr(c.get("scale", []), 1.0)
    x = expr(c.get("x", []), 0.0)
    y = expr(c.get("y", []), 0.0)
    turn = any(abs(k["v"]) > 1e-3 for k in c.get("rotation", []))
    r = expr(c.get("rotation", []), 0.0)
    if turn:  # zoom in enough that the turned picture still covers the frame
        a = f"(({r})*PI/180)"
        s = f"max({s},cos({a})+{max(w, h) / min(w, h):.4f}*abs(sin({a})))"
    out = f",scale=w='trunc({w}*({s})/2)*2':h='trunc({h}*({s})/2)*2':eval=frame:flags=bicubic"
    if turn:
        out += f",rotate=a='({r})*PI/180':c=black"
    out += f",crop={w}:{h}:x='(iw-ow)/2*(1+({x}))':y='(ih-oh)/2*(1+({y}))'"
    return out


def cover(deg: float, w: int, h: int) -> float:
    """The zoom a picture turned by `deg` needs to still fill a w x h frame."""
    a = math.radians(deg)
    return math.cos(a) + max(w, h) / min(w, h) * abs(math.sin(a))


def spec() -> dict[str, Any]:
    return {
        "props": [
            {"key": k, "label": p[0], "lo": p[1], "hi": p[2], "neutral": p[3], "unit": p[4]}
            for k, p in PROPS.items()
        ],
        "eases": [{"key": k, "label": v} for k, v in EASES.items()],
        "spring": {"t": _SPRING_T, "z": _Z, "w0": _W0},
    }
