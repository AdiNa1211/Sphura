"""How a text on the Short looks and moves, past its style: font, outline, shadow, a box
behind it, alignment, horizontal place, and in/out animations. Stored as TextOverlay.look
(only the keys that are set), drawn by libass in exports and mirrored live in the editor.
"""

from __future__ import annotations

import re
from typing import Any

# key -> (label, libass family, bundled file or "", bold). Bundled fonts (OFL) are in
# assets/fonts; the others ship with Windows. Single-weight display fonts must not be
# emboldened, or libass smears them.
FONTS: dict[str, tuple[str, str, str, bool]] = {
    "arial_black": ("Arial Black", "Arial Black", "", True),
    "anton": ("Anton", "Anton", "Anton-Regular.ttf", False),
    "barlow": (
        "Barlow Condensed",
        "Barlow Condensed ExtraBold",
        "BarlowCondensed-ExtraBold.ttf",
        False,
    ),
    "cormorant": (
        "Cormorant (film serif)",
        "Cormorant Garamond Cinema",
        "CormorantGaramond-BoldItalic.ttf",
        False,
    ),
    "knewave": ("Knewave (brush)", "Knewave", "Knewave-Regular.ttf", False),
    "impact": ("Impact", "Impact", "", False),
    "bahnschrift": ("Bahnschrift", "Bahnschrift", "", True),
    "arial": ("Arial", "Arial", "", True),
    "georgia": ("Georgia (serif)", "Georgia", "", True),
    "comic": ("Comic Sans", "Comic Sans MS", "", True),
    "consolas": ("Consolas (mono)", "Consolas", "", True),
}
# CSS em per libass \fs (units per em / (winAscent + winDescent), the height libass sizes
# to), so the editor draws each font at the size the export does
EM: dict[str, float] = {
    "arial_black": 0.709, "anton": 0.577, "barlow": 0.741, "cormorant": 0.725, "knewave": 0.644, "impact": 0.82,  # noqa: E501
    "bahnschrift": 0.833, "arial": 0.895, "georgia": 0.88, "comic": 0.718, "consolas": 0.854,
}  # fmt: skip
ANIM_IN: dict[str, str] = {
    "fade": "Fade in",
    "pop": "Pop",
    "zoom": "Zoom in",
    "slide_up": "Slide up",
    "slide_left": "Slide from the right",
    "bounce": "Bounce",
    "typewriter": "Typewriter",
}
ANIM_OUT: dict[str, str] = {
    "fade": "Fade out",
    "zoom_out": "Shrink away",
    "slide_down": "Slide down",
    "pop_out": "Pop out",
}
ALIGNS = ("left", "center", "right")
ANIM_S = 0.3
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def _num(v: Any, lo: float, hi: float) -> float | None:
    try:
        return round(min(max(float(v), lo), hi), 3)
    except (TypeError, ValueError):
        return None


def clean(raw: Any) -> dict[str, Any]:
    """A look from the editor, checked; unknown or out-of-range keys are dropped."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    if raw.get("font") in FONTS:
        out["font"] = raw["font"]
    for k, lo, hi in (("outline", 0.0, 0.25), ("shadow", 0.0, 0.2), ("bg_a", 0.0, 1.0),
                      ("x", 0.0, 1.0), ("anim_s", 0.1, 2.0), ("spacing", -0.1, 0.5)):  # fmt: skip
        if k in raw and (v := _num(raw[k], lo, hi)) is not None:
            out[k] = v
    for k in ("outline_c", "bg"):
        if isinstance(raw.get(k), str) and _HEX.fullmatch(raw[k]):
            out[k] = raw[k].lower()
    if raw.get("align") in ALIGNS:
        out["align"] = raw["align"]
    if raw.get("in") in ANIM_IN or raw.get("in") == "none":  # none: not even a hook's pop
        out["in"] = raw["in"]
    if raw.get("out") in ANIM_OUT:
        out["out"] = raw["out"]
    return out


def spec() -> dict[str, Any]:
    return {
        "fonts": {
            k: {"label": v[0], "family": v[1], "file": v[2], "bold": v[3], "em": EM[k]}
            for k, v in FONTS.items()
        },
        "in": ANIM_IN,
        "out": ANIM_OUT,
        "anim_s": ANIM_S,
    }


def bundled(looks: list[dict[str, Any]]) -> bool:
    """Whether any of these looks needs a font that ships with SPHURA (fontsdir)."""
    return any(FONTS[lk["font"]][2] for lk in looks if lk.get("font") in FONTS)
