"""Colour grading for the whole Short: a look preset with an amount, plus sliders.

Stored as `clip.publish["color"]`. The editor, the still-frame preview, the draft preview
and the export all build their filters with `filters()`, so what you see on the graded
still is what the export shows.

As in cutscene's looks module, caller text never becomes FFmpeg arguments: only known
preset names and numbers clamped to each filter's range get through.
"""

from __future__ import annotations

from typing import Any

# key: (label, low, high, neutral)
SLIDERS: dict[str, tuple[str, float, float, float]] = {
    "brightness": ("Brightness", -0.3, 0.3, 0.0),
    "contrast": ("Contrast", 0.5, 1.6, 1.0),
    "saturation": ("Saturation", 0.0, 2.0, 1.0),
    "vibrance": ("Vibrance", -1.0, 1.0, 0.0),
    "temperature": ("Temperature", -1.0, 1.0, 0.0),  # warm +, cool -
    "tint": ("Tint", -1.0, 1.0, 0.0),  # magenta +, green -
    "shadows": ("Shadows", -1.0, 1.0, 0.0),
    "highlights": ("Highlights", -1.0, 1.0, 0.0),
    "fade": ("Fade", 0.0, 1.0, 0.0),  # lifted blacks
    "sharpen": ("Sharpen", 0.0, 1.0, 0.0),
    "vignette": ("Vignette", 0.0, 1.0, 0.0),
    "grain": ("Grain", 0.0, 1.0, 0.0),
}

# A preset: slider values (at amount 1) and an optional split tone (colorbalance:
# shadows rs/gs/bs, highlights rh/gh/bh). Tuned on gameplay, which is often flat and grey.
PRESETS: dict[str, tuple[str, dict[str, float], tuple[float, ...]]] = {
    "none": ("None", {}, ()),
    "vivid": ("Vivid gaming", {"contrast": 1.12, "saturation": 1.3, "vibrance": 0.35,
                               "sharpen": 0.35}, ()),
    "cinematic": ("Cinematic teal & orange", {"contrast": 1.15, "saturation": 1.05,
                                              "shadows": -0.25, "vignette": 0.35},
                  (-0.08, 0.0, 0.1, 0.1, 0.02, -0.08)),
    "noir": ("Noir", {"saturation": 0.0, "contrast": 1.3, "shadows": -0.3, "vignette": 0.5,
                      "grain": 0.25}, ()),
    "warm": ("Golden hour", {"temperature": 0.55, "saturation": 1.08, "highlights": 0.15}, ()),
    "cool": ("Cold steel", {"temperature": -0.5, "contrast": 1.1, "saturation": 0.9}, ()),
    "vintage": ("Vintage film", {"fade": 0.45, "saturation": 0.8, "temperature": 0.25,
                                 "grain": 0.4, "vignette": 0.3}, ()),
    "bleach": ("Bleach bypass", {"saturation": 0.45, "contrast": 1.35, "sharpen": 0.3}, ()),
    "neon": ("Neon night", {"contrast": 1.18, "saturation": 1.45, "tint": 0.3,
                            "vibrance": 0.4}, (0.0, -0.04, 0.12, 0.08, -0.03, 0.06)),
    "dramatic": ("Dramatic", {"contrast": 1.28, "saturation": 0.9, "shadows": -0.45,
                              "highlights": 0.2, "vignette": 0.6}, ()),
    "horror": ("Horror", {"saturation": 0.55, "contrast": 1.22, "tint": -0.35,
                          "shadows": -0.4, "vignette": 0.7, "grain": 0.3}, ()),
}  # fmt: skip


def _num(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x:  # NaN
        return default
    return round(min(max(x, lo), hi), 3)


def clean(c: Any) -> dict[str, Any]:
    """A stored grade from the editor or the assistant: unknown keys dropped, values
    clamped. {} means no grade."""
    if not isinstance(c, dict):
        return {}
    out: dict[str, Any] = {}
    preset = c.get("preset")
    if preset in PRESETS and preset != "none":
        out["preset"] = preset
        out["amount"] = _num(c.get("amount", 1.0), 0.0, 1.0, 1.0)
    for k, (_, lo, hi, neutral) in SLIDERS.items():
        if k in c:
            v = _num(c[k], lo, hi, neutral)
            if abs(v - neutral) > 1e-3:
                out[k] = v
    return out


def values(c: dict[str, Any]) -> tuple[dict[str, float], tuple[float, ...]]:
    """Effective slider values (preset scaled by its amount, then the sliders' own offsets)
    and the split tone."""
    c = clean(c)
    got = {k: s[3] for k, s in SLIDERS.items()}
    tone: tuple[float, ...] = ()
    if c.get("preset"):
        _, vals, split = PRESETS[c["preset"]]
        amt = float(c.get("amount", 1.0))
        for k, v in vals.items():
            got[k] = got[k] + (v - got[k]) * amt
        tone = tuple(x * amt for x in split)
    for k, (_, lo, hi, neutral) in SLIDERS.items():
        if k in c:  # the sliders move on from the preset
            got[k] = min(max(got[k] + c[k] - neutral, lo), hi)
    return got, tone


def filters(c: dict[str, Any] | None) -> list[str]:
    """FFmpeg filters for the grade, in order; [] when nothing is set."""
    if not c or not clean(c):
        return []
    v, tone = values(c)
    out: list[str] = []
    t = v["temperature"]
    if abs(t) > 1e-3:  # 6500 K is neutral; lower Kelvin warms the picture
        out.append(f"colortemperature=temperature={6500 * 2 ** (-t * 0.75):.0f}:mix=0.8")
    rs, gs, bs, rh, gh, bh = tone or (0.0,) * 6
    tint = v["tint"]
    rm, gm, bm = tint * 0.06, -tint * 0.12, tint * 0.06
    if any(abs(x) > 1e-3 for x in (rs, gs, bs, rh, gh, bh, rm, gm, bm)):
        out.append(
            f"colorbalance=rs={rs:.3f}:gs={gs:.3f}:bs={bs:.3f}:rm={rm:.3f}:gm={gm:.3f}"
            f":bm={bm:.3f}:rh={rh:.3f}:gh={gh:.3f}:bh={bh:.3f}"
        )
    b, k, s = v["brightness"], v["contrast"], v["saturation"]
    if abs(b) > 1e-3 or abs(k - 1) > 1e-3 or abs(s - 1) > 1e-3:
        out.append(f"eq=brightness={b:.3f}:contrast={k:.3f}:saturation={s:.3f}")
    sh, hl, fade = v["shadows"], v["highlights"], v["fade"]
    if abs(sh) > 1e-3 or abs(hl) > 1e-3 or fade > 1e-3:
        lo = 0.12 * fade
        q1 = min(max(0.25 + sh * 0.09, 0.02), 0.48)
        q3 = min(max(0.75 + hl * 0.09, 0.52), 0.98)
        out.append(f"curves=m='0/{lo:.3f} 0.25/{q1:.3f} 0.75/{q3:.3f} 1/1'")
    vib = v["vibrance"]
    if abs(vib) > 1e-3:
        out.append(f"vibrance=intensity={vib:.3f}")
    if v["sharpen"] > 1e-3:
        out.append(f"unsharp=5:5:{v['sharpen'] * 1.2:.3f}")
    if v["vignette"] > 1e-3:
        out.append(f"vignette=angle={0.15 + v['vignette'] * 0.55:.3f}")
    if v["grain"] > 1e-3:
        out.append(f"noise=alls={round(v['grain'] * 22)}:allf=t")
    return out


def spec() -> dict[str, Any]:
    """What the editor needs to draw the Colour tab."""
    return {
        "sliders": [
            {"key": k, "label": lab, "lo": lo, "hi": hi, "neutral": n}
            for k, (lab, lo, hi, n) in SLIDERS.items()
        ],
        "presets": [{"key": k, "label": p[0]} for k, p in PRESETS.items()],
    }
