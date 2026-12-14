# ruff: noqa: E501  (ASS lines are long format strings)
"""Start and end screens: a short video with real footage, graded and slowly pushed in, and
typography drawn by libass. Each style is its own composition (type, grade, light, layout),
not a recolour. Titles are fitted with the real glyph widths of the bundled fonts (Anton,
Knewave, Barlow Condensed: all OFL). Made with FFmpeg only; the same file plays in the
editor and is joined to the Short at export."""

from __future__ import annotations

import random
import re
import subprocess
from itertools import combinations
from pathlib import Path
from typing import Any

from sphura.domain.errors import ToolchainError
from sphura.infrastructure.media.ffmpeg.fontmetrics import metrics
from sphura.infrastructure.media.ffmpeg.process import POPEN_FLAGS
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain

W, H, FPS = 1080, 1920, 30
TITLE_FONT, BODY_FONT = (
    "Anton",
    "Arial",
)  # Anton (OFL) is bundled in assets/fonts so every PC draws the same
FONTS = Path(__file__).resolve().parents[3] / "assets" / "fonts"
CHANNEL_GIF = FONTS.parent / "nodzzone_end.gif"  # the channel's own wordmark animation
CHANNEL_BG = "090808"  # its background colour, so the picture melts into the card
CHANNEL_Y = 520  # top of the picture on the card
# accent (RGB hex), dark tint used when there is no footage
THEMES: dict[str, tuple[str, str]] = {
    "ember": ("F26B21", "1A0A02"),
    "gold": ("F2B84B", "171002"),
    "ice": ("6CC8F5", "020D18"),
    "crimson": ("E23B35", "190304"),
    "bone": ("F1ECE2", "0A0A0A"),
    "violet": ("9B5CFF", "0C0418"),
}
THEME_NAMES = tuple(THEMES)
START_STYLES = {
    "versus": "Versus split",
    "impact": "Brush statement",
    "question": "Question headline",
    "poster": "Key-art poster",
    "cinematic": "Film still",
}
END_STYLES = {
    "channel": "NodzZone card",
    "brand": "Brand card",
    "banner": "Painted banner",
    "thanks": "Sign-off",
    "spotlight": "Stacked wordmark",
}
# designs from before the redesign, drawn with their closest new layout
OLD_STYLES = {"start": {"banner": "question", "panel": "cinematic"},
              "end": {"lower": "thanks", "poster": "spotlight"}}  # fmt: skip
RED = "2117E6"  # YouTube red as &HBBGGRR


def _bgr(rgb: str) -> str:
    rgb = rgb.lstrip("#")
    return f"{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}".upper()


def _clean(text: str) -> str:
    t = text.replace("\\", " ").replace("{", "(").replace("}", ")")
    return " ".join(t.split())


def colours(item: dict[str, Any]) -> tuple[str, str]:
    acc, tint = THEMES.get(str(item.get("theme")), THEMES["ember"])
    own = str(item.get("accent") or "").lstrip("#")
    if len(own) == 6:
        try:
            int(own, 16)
            acc = own.upper()
        except ValueError:
            pass
    return acc, tint


def style_of(item: dict[str, Any]) -> str:
    end = item.get("kind") == "end"
    s = str(item.get("style") or "")
    s = OLD_STYLES["end" if end else "start"].get(s, s)
    pool = END_STYLES if end else START_STYLES
    if end and s == "channel" and not CHANNEL_GIF.is_file():
        return "brand"
    return s if s in pool else ("channel" if end and CHANNEL_GIF.is_file() else "brand" if end else "impact")


# --- text layout ----------------------------------------------------------------------


def wrap(
    text: str, width: int, sizes: tuple[int, ...], max_lines: int, k: float = 0.345
) -> tuple[list[str], int]:
    """The biggest font size at which the words fit `width` in at most `max_lines` lines."""
    words = text.split() or [""]
    for size in sizes:
        cap = max(1, int(width / (k * size)))
        lines: list[str] = []
        cur = ""
        for w in words:
            if len(w) > cap:
                lines = []
                break
            if cur and len(cur) + 1 + len(w) > cap:
                lines.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        else:
            lines.append(cur)
            if len(lines) <= max_lines:
                return _balance(lines), size
    return [text], sizes[-1]


def _balance(lines: list[str]) -> list[str]:
    """Moves a word down when the last line is a lone short word under a longer line."""
    if len(lines) > 1:
        a, b = lines[-2].split(), lines[-1].split()
        if len(a) > 1 and len(b) == 1 and len(b[0]) < len(" ".join(a)) * 0.5:
            b = [a.pop(), *b]
            lines[-2:] = [" ".join(a), " ".join(b)]
    return lines


# --- ASS building blocks ---------------------------------------------------------------


def _a(opacity: float) -> str:
    return f"{round((1 - min(max(opacity, 0.0), 1.0)) * 255):02X}"


def _shape(path: str, col: str, op: float = 1.0, tags: str = "", layer: int = 0) -> str:
    return (
        f"Dialogue: {layer},0:00:00.00,9:59:59.00,Shape,,0,0,0,,{{\\an7\\pos(0,0)\\p1\\bord0\\shad0"
        f"\\1c&H{col}&\\1a&H{_a(op)}&{tags}}}{path}{{\\p0}}"
    )


def _rect(x0: float, y0: float, x1: float, y1: float) -> str:
    return f"m {x0:.0f} {y0:.0f} l {x1:.0f} {y0:.0f} {x1:.0f} {y1:.0f} {x0:.0f} {y1:.0f}"


def _rrect(x0: float, y0: float, x1: float, y1: float, r: float) -> str:
    c = r * 0.5523
    return (
        f"m {x0 + r:.0f} {y0:.0f} l {x1 - r:.0f} {y0:.0f} b {x1 - r + c:.0f} {y0:.0f} {x1:.0f} {y0 + r - c:.0f} {x1:.0f} {y0 + r:.0f} "
        f"l {x1:.0f} {y1 - r:.0f} b {x1:.0f} {y1 - r + c:.0f} {x1 - r + c:.0f} {y1:.0f} {x1 - r:.0f} {y1:.0f} "
        f"l {x0 + r:.0f} {y1:.0f} b {x0 + r - c:.0f} {y1:.0f} {x0:.0f} {y1 - r + c:.0f} {x0:.0f} {y1 - r:.0f} "
        f"l {x0:.0f} {y0 + r:.0f} b {x0:.0f} {y0 + r - c:.0f} {x0 + r - c:.0f} {y0:.0f} {x0 + r:.0f} {y0:.0f}"
    )


def _circle(cx: float, cy: float, r: float) -> str:
    c = r * 0.5523
    return (
        f"m {cx - r:.0f} {cy:.0f} b {cx - r:.0f} {cy - c:.0f} {cx - c:.0f} {cy - r:.0f} {cx:.0f} {cy - r:.0f} "
        f"b {cx + c:.0f} {cy - r:.0f} {cx + r:.0f} {cy - c:.0f} {cx + r:.0f} {cy:.0f} "
        f"b {cx + r:.0f} {cy + c:.0f} {cx + c:.0f} {cy + r:.0f} {cx:.0f} {cy + r:.0f} "
        f"b {cx - c:.0f} {cy + r:.0f} {cx - r:.0f} {cy + c:.0f} {cx - r:.0f} {cy:.0f}"
    )


def _bell(cx: float, cy: float, s: float) -> str:
    """A notification bell, `s` = height in pixels."""
    k = s / 56

    def p(x: float, y: float) -> str:
        return f"{cx + x * k:.0f} {cy + y * k:.0f}"

    return (
        f"m {p(-22, 14)} b {p(-22, -8)} {p(-14, -24)} {p(0, -24)} b {p(14, -24)} {p(22, -8)} {p(22, 14)} "
        f"l {p(30, 22)} l {p(-30, 22)} l {p(-22, 14)} m {p(-8, 28)} b {p(-8, 38)} {p(8, 38)} {p(8, 28)}"
    )


def _text(
    x: float,
    y: float,
    text: str,
    size: int,
    col: str = "FFFFFF",
    an: int = 5,
    font: str = TITLE_FONT,
    tags: str = "",
    layer: int = 3,
) -> str:
    bold = "0" if font == TITLE_FONT else "-1"
    soft = "" if font == TITLE_FONT else r"\shad3\4c&H000000&\4a&HA0&"
    return (
        f"Dialogue: {layer},0:00:00.00,9:59:59.00,Text,,0,0,0,,{{\\an{an}\\pos({x:.0f},{y:.0f})\\fn{font}\\b{bold}\\fs{size}"
        f"\\1c&H{col}&\\bord0\\shad0{soft}{tags}}}{text}"
    )


PITCH = 0.78  # line pitch of the caps titles, in font sizes


def _block(
    x: float,
    y_top: float,
    lines: list[str],
    size: int,
    left: bool = False,
    col: str = "FFFFFF",
    tags: str = "",
    move: int = 0,
    ms: tuple[int, int] = (0, 380),
) -> list[str]:
    """Title lines set one event per line, so the leading is ours and not the font's."""
    out = []
    for i, ln in enumerate(lines):
        y = y_top + (i + 0.5) * size * PITCH
        mv = (
            rf"\move({x:.0f},{y + move:.0f},{x:.0f},{y:.0f},{ms[0] + i * 70},{ms[1] + i * 70})"
            if move
            else ""
        )
        out.append(
            _text(
                x,
                y,
                ln,
                size,
                col,
                4 if left else 5,
                tags=rf"\shad5\4c&H000000&\4a&H80&\fad(170,0){mv}{tags}",
            )
        )
    return out


def _fade(y0: int, y1: int, a0: float, a1: float, col: str = "000000") -> list[str]:
    """A vertical gradient (alpha a0 at y0, a1 at y1) as stacked drawbox strips."""
    n = 40
    out: list[str] = []
    for i in range(n):
        ya, yb = y0 + round((y1 - y0) * i / n), y0 + round((y1 - y0) * (i + 1) / n)
        a = a0 + (a1 - a0) * (i + 0.5) / n
        if a > 0.01 and yb > ya:
            out.append(f"drawbox=x=0:y={ya}:w=iw:h={yb - ya}:color=0x{col}@{a:.3f}:t=fill")
    return out


# --- the styles: each returns (ASS events, grading filters for the footage) ------------


# --- design kit: measured type, brush strokes, light, grades ---------------------------

BRUSH, IMPACT, COND = "Knewave", TITLE_FONT, "Barlow Condensed ExtraBold"
FONT_FILES = {
    BRUSH: "Knewave-Regular.ttf",
    IMPACT: "Anton-Regular.ttf",
    COND: "BarlowCondensed-ExtraBold.ttf",
}
LEAD = {BRUSH: 0.86, IMPACT: 0.8, COND: 0.92}  # line pitch, in font sizes
Tok = tuple[str, bool]  # a word and whether it carries the accent


def _width(text: str, size: float, font: str, sp: float = 0.0) -> float:
    m = metrics(str(FONTS / FONT_FILES.get(font, "Anton-Regular.ttf")))
    return (m.width(text, size) if m else len(text) * size * 0.42) + sp * len(text)


def tokens(title: str, upper: bool = True) -> list[Tok]:
    """Words of a title; a word or phrase wrapped in *stars* is drawn in the accent colour."""
    out: list[Tok] = []
    hi = False
    for raw in _clean(title).split():
        w, h = "", False
        for ch in raw:
            if ch == "*":
                hi = not hi
                continue
            w += ch
            h = h or hi
        if w:
            out.append((w.upper() if upper else w, h))
    return out


def _accented(toks: list[Tok], prefer: str = "last") -> list[Tok]:
    """Marks a word when the title has none: VS, else the longest or the last word."""
    if not toks or any(h for _, h in toks):
        return toks
    words = [w for w, _ in toks]
    if any(w.strip(".,!?") in ("VS", "VS.") for w in words):
        pick = {i for i, w in enumerate(words) if w.strip(".,!?") in ("VS", "VS.")}
    elif prefer == "longest":
        pick = {max(range(len(words)), key=lambda i: len(words[i].strip(".,!?")))}
    else:
        pick = {len(words) - 1}
        if len(words) > 2 and len(words[-1]) <= 3:
            pick.add(len(words) - 2)
    return [(w, i in pick) for i, w in enumerate(words)]


def _join(toks: list[Tok]) -> str:
    return " ".join(w for w, _ in toks)


def _paint(toks: list[Tok], col: str, acc: str) -> str:
    out, cur = [], col
    for w, h in toks:
        want = acc if h else col
        out.append((f"{{\\1c&H{want}&}}" if want != cur else "") + w)
        cur = want
    return " ".join(out)


def _split(toks: list[Tok], n: int, font: str, size: float, sp: float) -> list[list[Tok]]:
    """The break into n lines with the narrowest widest line (titles are short)."""
    best: tuple[float, list[list[Tok]]] = (1e9, [toks])
    for cut in combinations(range(1, len(toks)), n - 1):
        parts = [toks[a:b] for a, b in zip((0, *cut), (*cut, len(toks)), strict=True)]
        w = max(_width(_join(p), size, font, sp) for p in parts)
        if w < best[0] - 0.5:
            best = (w, parts)
    return best[1]


def fit(
    toks: list[Tok], font: str, width: float, hi: int, lo: int, max_lines: int, sp: float = 0
) -> tuple[list[list[Tok]], int]:
    """Lines and the biggest size at which the title fits `width` in at most `max_lines`."""
    toks = toks or [("", False)]
    for size in range(hi, lo - 1, -4):
        if max(_width(w, size, font, sp) for w, _ in toks) > width:
            continue
        for n in range(1, min(max_lines, len(toks)) + 1):
            lines = _split(toks, n, font, size, sp)
            if max(_width(_join(p), size, font, sp) for p in lines) <= width:
                return lines, size
    return _split(toks, min(max_lines, len(toks)), font, lo, sp), lo


def _scaled(item: dict[str, Any], size: int, widest: float, room: float = 1000) -> int:
    s = min(max(float(item.get("scale") or 1.0), 0.6), 1.5)
    return round(size * min(s, max(1.0, room / max(widest, 1))))


def _pts(points: list[tuple[float, float]]) -> str:
    (x, y), *rest = points
    return f"m {x:.0f} {y:.0f} l " + " ".join(f"{a:.0f} {b:.0f}" for a, b in rest)


def _brush(
    x0: float, y0: float, x1: float, y1: float, seed: int = 1, rough: float = 0.08,
    skew: float = 0.0,
) -> str:  # fmt: skip
    """A painted stroke: ragged top and bottom edges, a dry-brush tail, a blunt start."""
    r = random.Random(seed)
    h, n = y1 - y0, max(8, int((x1 - x0) / 36))
    top = [(x0 + (x1 - x0) * i / n, y0 + r.uniform(-rough, rough) * h) for i in range(n + 1)]
    bot = [(x0 + (x1 - x0) * i / n, y1 + r.uniform(-rough, rough) * h) for i in range(n + 1)]
    tail = []
    for f in (0.05, 0.22, 0.4, 0.58, 0.76, 0.94):
        tail.append((x1 + r.uniform(0.25, 1.1) * h, y0 + h * f))
        tail.append((x1 + r.uniform(-0.1, 0.12) * h, y0 + h * min(f + 0.09, 1)))
    head = [(x0 - r.uniform(0.05, 0.35) * h, y0 + h * f) for f in (0.9, 0.62, 0.35, 0.1)]
    cy = (y0 + y1) / 2
    return _pts([(x + (cy - y) * skew, y) for x, y in top + tail + bot[::-1] + head])


def _ribbon(cx: float, cy: float, w: float, h: float, skew: float = 0.25) -> str:
    """A slanted banner (parallelogram)."""
    d = h * skew
    return _pts([(cx - w / 2 + d, cy - h / 2), (cx + w / 2 + d, cy - h / 2),
                 (cx + w / 2 - d, cy + h / 2), (cx - w / 2 - d, cy + h / 2)])  # fmt: skip


def _glow(cx: float, cy: float, r: float, col: str, op: float, layer: int = 1) -> list[str]:
    """Soft light behind the type: three blurred discs, brightest at the centre."""
    return [
        _shape(_circle(cx, cy, r * k), col, op * a, rf"\blur{b}\fad(300,0)", layer)
        for k, a, b in ((1.0, 0.3, 70), (0.66, 0.45, 55), (0.36, 0.6, 40))
    ]


def _rot(ox: float, oy: float, deg: float) -> str:
    return rf"\org({ox:.0f},{oy:.0f})\frz{deg:g}" if deg else ""


def _tx(
    x: float, y: float, text: str, size: float, font: str, col: str = "FFFFFF", an: int = 5,
    tags: str = "", layer: int = 6, sp: float = 0, halo: float = 1.0,
    rise: float = 0, t0: int = 0,
) -> list[str]:  # fmt: skip
    """A line of type with a soft dark halo behind it so it reads on any footage."""
    size = round(size)
    at = (
        rf"\move({x:.0f},{y + rise:.0f},{x:.0f},{y:.0f},{t0},{t0 + 380})"
        if rise
        else rf"\pos({x:.0f},{y:.0f})"
    )
    base = rf"\an{an}{at}\fn{font}\fs{size}\b0\i0\fsp{sp:g}\fad({160 + t0 // 2},0)"
    out = []
    if halo:
        plain = re.sub(r"\{[^}]*\}", "", text)
        b = max(6, size * 0.07)
        out.append(
            f"Dialogue: {layer - 1},0:00:00.00,9:59:59.00,Text,,0,0,0,,{{{base}\\1c&H000000&"
            f"\\1a&H{_a(0.55 * halo)}&\\bord{b:.0f}\\3c&H000000&\\3a&H{_a(0.5 * halo)}&"
            f"\\blur{b * 1.6:.0f}\\shad0{tags}}}{plain}"
        )
    out.append(
        f"Dialogue: {layer},0:00:00.00,9:59:59.00,Text,,0,0,0,,{{{base}\\1c&H{col}&"
        f"\\bord{max(1.5, size * 0.012):.1f}\\3c&H000000&\\3a&H60&\\blur0.8\\shad0{tags}}}{text}"
    )
    return out


def _lines(
    lines: list[list[Tok]], x: float, top: float, size: int, font: str, acc: str,
    an: int = 5, col: str = "FFFFFF", tags: str = "", sp: float = 0, rise: float = 40,
    t0: int = 0, step: int = 80,
) -> list[str]:  # fmt: skip
    ev = []
    for i, ln in enumerate(lines):
        y = top + (i + 0.5) * size * LEAD[font]
        ev += _tx(x, y, _paint(ln, col, acc), size, font, col, an, tags, sp=sp, rise=rise,
                  t0=t0 + i * step)  # fmt: skip
    return ev


def _wipe(x0: float, x1: float, t0: int = 0, t1: int = 420) -> str:
    return rf"\clip({x0:.0f},0,{x0:.0f},{H})\t({t0},{t1},\clip({x0:.0f},0,{x1:.0f},{H}))"


def _rgb(acc_rgb: str) -> tuple[float, float, float]:
    return tuple(int(acc_rgb[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _grade(kind: str, acc_rgb: str, dark: float = 0.0) -> list[str]:
    """tint: the footage in one colour (the accent), noir: near black and white, film: graded
    colour with cool shadows and warm highlights."""
    if kind == "tint":

        def c(v: float) -> str:
            return (f"0/0 0.2/{v * 0.1:.3f} 0.55/{v * 0.6 * (1 - dark):.3f} "
                    f"1/{min(1.0, 0.3 + 0.75 * v) * (1 - dark * 0.5):.3f}")  # fmt: skip

        r, g, b = _rgb(acc_rgb)
        return ["hue=s=0.12", "eq=contrast=1.15", f"curves=r='{c(r)}':g='{c(g)}':b='{c(b)}'"]
    if kind == "noir":
        return ["hue=s=0.08", f"eq=contrast=1.3:brightness={-0.06 - dark:.2f}:gamma=0.92"]
    return [
        f"eq=contrast=1.14:saturation=1.05:brightness={-0.04 - dark:.2f}",
        "colorbalance=rs=-0.07:bs=0.09:rh=0.08:gh=0.02:bh=-0.08",
    ]


def _texts(item: dict[str, Any]) -> tuple[str, str]:
    return _clean(str(item.get("sub") or "")).replace("*", ""), _clean(
        str(item.get("tag") or "")
    ).replace("*", "").upper()


def _kicker(x: float, y: float, tag: str, acc: str, an: int = 4, t0: int = 150) -> list[str]:
    """The small game label: tracked caps after a short accent bar."""
    if not tag:
        return []
    size, sp = 44, 6
    w = _width(tag, size, COND, sp)
    if an == 4:
        bar = _shape(_rect(x, y - 4, x + 56, y + 4), acc, 1, _wipe(x, x + 56, t0, t0 + 300), 5)
        return [bar, *_tx(x + 78, y, tag, size, COND, acc, 4, sp=sp, halo=0.7, t0=t0)]
    return [
        _shape(_rect(x - w / 2 - 90, y - 3, x - w / 2 - 30, y + 3), acc, 1, r"\fad(300,0)", 5),
        _shape(_rect(x + w / 2 + 30, y - 3, x + w / 2 + 90, y + 3), acc, 1, r"\fad(300,0)", 5),
        *_tx(x, y, tag, size, COND, acc, 5, sp=sp, halo=0.7, t0=t0),
    ]


# --- start screens: five layouts, each its own composition ------------------------------


def _start_impact(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Bold statement: a stacked brush-lettered claim, tilted, low on a one-colour frame."""
    sub, tag = _texts(item)
    toks = _accented(tokens(str(item.get("title") or "")))
    lines, size = fit(toks, BRUSH, 880, 230, 110, 4)
    size = _scaled(item, size, max(_width(_join(p), size, BRUSH) for p in lines))
    h = len(lines) * size * LEAD[BRUSH]
    bottom = 1400 - (110 if sub else 0)
    top = bottom - h
    rot = _rot(540, top + h / 2, 4)
    last = _width(_join(lines[-1]), size, BRUSH)
    ev = _glow(820, 430, 520, acc, 0.55)
    ev.append(_shape(_brush(40, top - 60, 1040, bottom + 50, 7, 0.05), "000000", 0.38,
                     rf"\blur18{rot}\fad(250,0)", 2))  # fmt: skip
    ev.append(_shape(_brush(70, bottom - size * 0.12, 70 + min(last + 60, 960), bottom + 34, 3),
                     acc, 1, rf"\blur1{rot}" + _wipe(40, 1080, 200, 620), 3))  # fmt: skip
    ev += _lines(lines, 80, top, size, BRUSH, acc, 4, tags=rot, rise=50)
    ev += _kicker(80, top - 60, tag, acc)
    if sub:
        ev += _tx(80, bottom + 110, sub.upper(), 62, COND, "FFFFFF", 4, sp=2, t0=320)
    return ev, [*_grade("tint", rgb), *_fade(0, 420, 0.55, 0.0), *_fade(820, 1920, 0.0, 0.8),
                "vignette=angle=PI/4"]  # fmt: skip


def _start_question(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Question headline: condensed caps at the top, the key word painted big in the accent."""
    sub, tag = _texts(item)
    toks = _accented(tokens(str(item.get("title") or "")), "longest")
    i = next(k for k, (_, hi) in enumerate(toks) if hi)
    j = i
    while j + 1 < len(toks) and toks[j + 1][1]:
        j += 1
    before, word, after = toks[:i], [(w, False) for w, _ in toks[i : j + 1]], toks[j + 1 :]
    plain = [(w, False) for w, _ in before + after]
    _, size = fit(plain or [("A", False)], IMPACT, 940, 170, 92, 4)
    size = _scaled(item, size, 940)
    b_lines = fit(before, IMPACT, 940, size, min(size, 92), 3)[0] if before else []
    a_lines = fit(after, IMPACT, 940, size, min(size, 92), 2)[0] if after else []
    w_lines, wsize = fit(word, BRUSH, 960, 300, 120, 2)
    wsize = _scaled(item, wsize, max(_width(_join(p), wsize, BRUSH) for p in w_lines))
    y = 250.0
    ev = _kicker(540, y - 40, tag, acc, 5) if tag else []
    ev += _lines(b_lines, 540, y, size, IMPACT, acc, rise=-30)
    y += len(b_lines) * size * LEAD[IMPACT] + 10
    wh = len(w_lines) * wsize * LEAD[BRUSH]
    rot = _rot(540, y + wh / 2, 3)
    ww = max(_width(_join(p), wsize, BRUSH) for p in w_lines)
    ev.append(_shape(_brush(540 - ww / 2 - 40, y + wh * 0.12, 540 + ww / 2 + 20, y + wh * 0.92,
                            11, 0.07), "000000", 0.55, rf"\blur10{rot}\fad(300,0)", 2))  # fmt: skip
    ev += _lines(w_lines, 540, y, wsize, BRUSH, acc, col=acc,
                 tags=rf"{rot}\fscx70\fscy70\t(120,360,\fscx100\fscy100)", rise=0, t0=180)  # fmt: skip
    y += wh + 10
    ev += _lines(a_lines, 540, y, size, IMPACT, acc, rise=-30, t0=260)
    y += len(a_lines) * size * LEAD[IMPACT]
    if sub:
        sy = max(y + 120, 1380)
        sw = min(_width(sub.upper(), 58, COND, 2) + 120, 1000)
        ev.append(_shape(_ribbon(540, sy, sw, 104, 0.3), "0B0B0B", 0.82, r"\fad(300,0)", 3))
        ev.append(_shape(_rect(540 - sw / 2 + 12, sy - 52, 540 - sw / 2 + 24, sy + 52), acc, 1,
                         r"\fad(300,0)", 4))  # fmt: skip
        ev += _tx(540, sy + 2, sub.upper(), 58, COND, "FFFFFF", sp=2, halo=0, t0=340)
    return ev, [*_grade("noir", rgb), *_fade(0, 1050, 0.8, 0.0), *_fade(1250, 1920, 0.0, 0.6),
                "vignette=angle=PI/4"]  # fmt: skip


def _start_cinematic(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Film still: letterboxed, colour-graded footage, title set low and left like a credit."""
    sub, tag = _texts(item)
    toks = _accented(tokens(str(item.get("title") or "")))
    lines, size = fit(toks, IMPACT, 900, 240, 110, 3, sp=2)
    size = _scaled(item, size, max(_width(_join(p), size, IMPACT, 2) for p in lines))
    bottom = 1560 - (100 if sub else 0)
    top = bottom - len(lines) * size * LEAD[IMPACT]
    ev = [_shape(_rect(0, 0, W, 170), "000000", 1, r"\move(0,-170,0,0,0,420)", 8),
          _shape(_rect(0, 1750, W, H), "000000", 1, r"\move(0,170,0,0,0,420)", 8)]  # fmt: skip
    ev += _lines(lines, 76, top, size, IMPACT, acc, 4, sp=2, rise=36)
    ev += _kicker(80, top - 46, tag, acc)
    if sub:
        ev += _tx(80, bottom + 70, sub, 60, COND, "EDEDED", 4, sp=1, t0=300)
    return ev, [*_grade("film", rgb), *_fade(760, 1750, 0.0, 0.88), "vignette=angle=PI/5"]


def _start_poster(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Key-art poster: a pool of light behind a centred brush title and a slanted ribbon."""
    sub, tag = _texts(item)
    toks = _accented(tokens(str(item.get("title") or "")))
    lines, size = fit(toks, BRUSH, 900, 250, 110, 4)
    size = _scaled(item, size, max(_width(_join(p), size, BRUSH) for p in lines))
    h = len(lines) * size * LEAD[BRUSH]
    cy = 900
    top = cy - h / 2
    rot = _rot(540, cy, 5)
    ev = _glow(540, cy - h / 2 - 40, 560, acc, 0.75)
    ev += _lines(lines, 540, top, size, BRUSH, acc,
                 tags=rf"{rot}\fscx88\fscy88\t(0,320,\fscx100\fscy100)", rise=0, step=90)  # fmt: skip
    if tag:
        ev += _kicker(540, top - 90, tag, acc, 5)
    if sub:
        sy = cy + h / 2 + 120
        sw = min(_width(sub.upper(), 62, COND, 2) + 130, 1020)
        ev.append(_shape(_brush(540 - sw / 2, sy - 56, 540 + sw / 2, sy + 56, 5, 0.06, 0.15),
                         acc, 1, rf"{_rot(540, sy, 5)}" + _wipe(0, W, 250, 650), 3))  # fmt: skip
        ev += _tx(540, sy + 2, sub.upper(), 62, COND, "FFFFFF", sp=2, halo=0.4,
                  tags=_rot(540, sy, 5), t0=420)  # fmt: skip
    return ev, [*_grade("tint", rgb, dark=0.2), *_fade(0, 1920, 0.25, 0.45),
                "vignette=angle=PI/3"]  # fmt: skip


def _start_versus(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Two games stacked: each name painted on its half, a brush VS across the seam."""
    sub, tag = _texts(item)
    names = [n.strip() for n in re.split(r"\s+VS\.?\s+|\s*/\s*", tag) if n.strip()][:2]
    title = str(item.get("title") or "")
    if len(names) < 2:
        parts = [p for p in re.split(r"\s+vs\.?\s+", title.replace("*", ""), flags=re.I) if p]
        names = [p.upper() for p in parts[:2]] if len(parts) >= 2 else []
    ev: list[str] = []
    ev.append(_shape(_brush(-20, 880, 1100, 1040, 21, 0.06, 0.12), "000000", 0.82,
                     rf"\blur4{_rot(540, 960, 4)}" + _wipe(-60, 1180, 0, 360), 4))  # fmt: skip
    ev.append(_shape(_brush(-20, 950, 1100, 970, 9, 0.2, 0.0), acc, 1,
                     rf"{_rot(540, 960, 4)}" + _wipe(-60, 1180, 60, 420), 5))  # fmt: skip
    ev += _tx(540, 962, "VS", 260, BRUSH, acc, tags=rf"{_rot(540, 960, 4)}\fscx60\fscy60"
              r"\t(150,380,\fscx100\fscy100)", layer=8, t0=150)  # fmt: skip
    if len(names) == 2:
        for k, (n, x) in enumerate(((names[0], 70), (names[1], 1010))):
            ls, sz = fit(tokens(n), BRUSH, 900, 170, 80, 2)
            sz = _scaled(item, sz, 900)
            hh = len(ls) * sz * LEAD[BRUSH]
            top = (800 - hh) if k == 0 else 1130
            for i, ln in enumerate(ls):
                y = top + (i + 0.5) * sz * LEAD[BRUSH]
                ev += _tx(x, y, _join(ln), sz, BRUSH, "FFFFFF", 4 if k == 0 else 6,
                          tags=_rot(540, 960, 4), rise=40 if k == 0 else -40, t0=k * 160)  # fmt: skip
    else:
        ls, sz = fit(_accented(tokens(title)), IMPACT, 920, 170, 90, 2)
        ev += _lines(ls, 540, 250, sz, IMPACT, acc)
    if sub:
        sy = 1480
        sw = min(_width(sub.upper(), 58, COND, 2) + 120, 1000)
        ev.append(_shape(_ribbon(540, sy, sw, 100, 0.3), acc, 1, r"\fad(300,0)", 5))
        ev += _tx(540, sy + 2, sub.upper(), 58, COND, "FFFFFF", sp=2, halo=0.3, t0=380)
    return ev, [*_grade("film", rgb), *_fade(0, 520, 0.5, 0.0), *_fade(1250, 1920, 0.0, 0.6)]


# --- end screens: the NodzZone wordmark and a clear Subscribe ---------------------------


def _wordmark_parts(item: dict[str, Any]) -> tuple[str, str]:
    name = _clean(str(item.get("title") or "NodzZone")).replace("*", "") or "NodzZone"
    if " " in name:
        a, b = name.split(" ", 1)
        return a, b
    i = next((k for k in range(1, len(name)) if name[k].isupper()), len(name) // 2)
    return name[:i], name[i:]


def _wordmark(
    item: dict[str, Any], cx: float, cy: float, width: float, acc: str, deg: float = 5,
    hi: int = 260, an: int = 5, underline: bool = True,
) -> tuple[list[str], float]:  # fmt: skip
    """ "Nodz" white, "Zone" in the accent, brush lettered, with a painted underline."""
    a, b = _wordmark_parts(item)
    size = hi
    while size > 100 and _width(a + b, size, BRUSH) > width:
        size -= 4
    size = _scaled(item, size, _width(a + b, size, BRUSH))
    w = _width(a + b, size, BRUSH)
    x0 = cx - w / 2 if an == 5 else cx
    rot = _rot(x0 + w / 2, cy, deg)
    ev = []
    if underline:
        uy = cy + size * 0.36
        ev.append(_shape(_brush(x0 + w * 0.08, uy, x0 + w * 1.02, uy + size * 0.13, 4, 0.12),
                         acc, 1, rot + _wipe(x0 - 40, x0 + w + 160, 250, 650), 3))  # fmt: skip
    ev += _tx(x0, cy, f"{a}{{\\1c&H{acc}&}}{b}", size, BRUSH, "FFFFFF", 4,
              tags=rf"{rot}\fscx90\fscy90\t(0,300,\fscx100\fscy100)", layer=7)  # fmt: skip
    return ev, size


def _subscribe(
    cx: float, cy: float, w: float, h: float, t0: int = 300, deg: float = 0
) -> list[str]:
    """The red Subscribe pill with a bell, a soft shadow and one pulse."""
    x0, y0, x1, y1 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
    path = _rrect(x0, y0, x1, y1, h / 2)
    rot = _rot(cx, cy, deg)
    pop = rf"{rot}\fad({t0 // 2},0)\fscx85\fscy85\t({t0},{t0 + 260},\fscx100\fscy100)"
    size = round(h * 0.48)
    lw = _width("SUBSCRIBE", size, COND, 4)
    iw = h * 0.42
    gx = cx - (iw + h * 0.2 + lw) / 2
    return [
        _shape(
            _rrect(x0 + 6, y0 + 14, x1 + 6, y1 + 14, h / 2),
            "000000",
            0.55,
            rf"\blur14{rot}\fad({t0},0)",
            5,
        ),
        _shape(
            path,
            "FFFFFF",
            0,
            rf"{rot}\bord0\3c&HFFFFFF&\3a&H50&\t({t0 + 500},{t0 + 1200},\bord30\3a&HFF&)",
            5,
        ),
        _shape(path, RED, 1, pop, 6),
        _shape(_bell(gx + iw / 2, cy - 2, iw), "FFFFFF", 1, pop, 7),
        *_tx(
            gx + iw + h * 0.2,
            cy + 2,
            "SUBSCRIBE",
            size,
            COND,
            "FFFFFF",
            4,
            sp=4,
            tags=rot,
            layer=8,
            halo=0,
            t0=t0,
        ),
    ]


def _end_brand(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Brand card: light behind a centred wordmark, tagline, Subscribe."""
    sub, tag = _texts(item)
    ev = _glow(540, 760, 560, acc, 0.7)
    wm, size = _wordmark(item, 540, 800, 900, acc)
    ev += wm
    if tag:
        ev += _tx(540, 800 + size * 0.75, tag, 50, COND, "FFFFFF", sp=8, t0=300)
    ev += _subscribe(540, 1210, 640, 140)
    if sub:
        ev += _tx(540, 1350, sub, 50, COND, "E6E6E6", sp=1, t0=500)
    return ev, ["gblur=sigma=5", *_grade("tint", rgb, dark=0.25), *_fade(0, 1920, 0.2, 0.4),
                "vignette=angle=PI/3"]  # fmt: skip


def _end_banner(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Painted banner: the wordmark on a dark brush band, Subscribe as a slanted ribbon."""
    sub, tag = _texts(item)
    rot = _rot(540, 820, 4)
    ev = [_shape(_brush(-30, 640, 1110, 990, 31, 0.07, 0.1), "000000", 0.78,
                 rf"\blur6{rot}" + _wipe(-80, 1200, 0, 380), 2)]  # fmt: skip
    wm, _ = _wordmark(item, 540, 810, 920, acc, deg=4, underline=False)
    ev += wm
    if tag:
        ev += _kicker(540, 580, tag, acc, 5)
    ry = 1150
    ev.append(_shape(_ribbon(540, ry, 720, 132, 0.32), RED, 1,
                     r"\fad(200,0)\fscx80\t(300,520,\fscx100)", 6))  # fmt: skip
    ev += _tx(540, ry + 2, "SUBSCRIBE", 74, COND, "FFFFFF", sp=6, layer=8, halo=0, t0=300)
    for k, x in enumerate((540 - 330, 540 + 330)):
        ev += _tx(x, ry + 2, "»" if k else "«", 90, COND, "FFFFFF", layer=8, halo=0, t0=450)
    if sub:
        ev += _tx(540, ry + 125, sub.upper(), 48, COND, "FFFFFF", sp=3, t0=500)
    return ev, [*_grade("tint", rgb, dark=0.1), *_fade(0, 1920, 0.15, 0.35), "vignette=angle=PI/4"]


def _end_thanks(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Sign-off: sharp black-and-white footage, everything set low and left."""
    sub, tag = _texts(item)
    ev = _tx(80, 830, tag or "THANKS FOR WATCHING!", 58, COND, acc, 4, sp=5, rise=30)
    wm, _ = _wordmark(item, 70, 960, 900, acc, deg=3, an=4)
    ev += wm
    ev += _subscribe(80 + 310, 1210, 620, 136)
    row = "LIKE   ·   SHARE   ·   TURN ON THE BELL"
    ev += _tx(80, 1340, row, 44, COND, "DDDDDD", 4, sp=3, t0=500)
    if sub:
        ev += _tx(80, 1420, sub, 46, COND, "BBBBBB", 4, t0=600)
    return ev, [*_grade("noir", rgb), *_fade(500, 1920, 0.0, 0.92), *_fade(0, 300, 0.4, 0.0)]


def _end_spotlight(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """Stacked wordmark: the two halves of the name huge, one above the other, under a light."""
    sub, tag = _texts(item)
    a, b = (p.upper() for p in _wordmark_parts(item))
    size = 330
    while size > 120 and max(_width(a, size, IMPACT, 6), _width(b, size, IMPACT, 6)) > 900:
        size -= 6
    size = _scaled(item, size, max(_width(a, size, IMPACT), _width(b, size, IMPACT)))
    ev = _glow(540, 560, 600, acc, 0.6)
    if tag:
        ev += _kicker(540, 430, tag, acc, 5)
    y0 = 520
    for k, w in enumerate((a, b)):
        y = y0 + (k + 0.5) * size * LEAD[IMPACT]
        ev += _tx(540, y, w, size, IMPACT, acc if k else "FFFFFF", sp=6, rise=50, t0=k * 120)
    by = y0 + 2 * size * LEAD[IMPACT] + 150
    ev += _subscribe(540, by, 640, 140)
    if sub:
        ev += _tx(540, by + 135, sub, 48, COND, "E6E6E6", t0=500)
    return ev, ["gblur=sigma=3", *_grade("film", rgb, dark=0.2), *_fade(0, 1920, 0.35, 0.55),
                "vignette=angle=PI/3"]  # fmt: skip


def _thumb(cx: float, cy: float, s: float) -> str:
    """A thumbs-up, `s` = height in pixels."""
    k = s / 56

    def p(x: float, y: float) -> str:
        return f"{cx + x * k:.0f} {cy + y * k:.0f}"

    return (
        f"m {p(-24, 0)} l {p(-12, 0)} l {p(-12, 24)} l {p(-24, 24)} l {p(-24, 0)} "
        f"m {p(-7, 24)} l {p(-7, -1)} l {p(3, -21)} b {p(9, -28)} {p(19, -19)} {p(15, -7)} "
        f"l {p(25, -7)} b {p(32, -7)} {p(32, 2)} {p(29, 7)} l {p(27, 18)} "
        f"b {p(26, 24)} {p(21, 24)} {p(15, 24)} l {p(-7, 24)}"
    )


def _like(cx: float, cy: float, w: float, h: float, t0: int = 150) -> list[str]:
    """The Like pill: cream, like the NODZ half of the wordmark, with a thumbs-up."""
    path = _rrect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, h / 2)
    pop = rf"\fad({t0 // 2},0)\fscx85\fscy85\t({t0},{t0 + 260},\fscx100\fscy100)"
    size = round(h * 0.48)
    lw = _width("LIKE", size, COND, 4)
    iw = h * 0.42
    gx = cx - (iw + h * 0.2 + lw) / 2
    return [
        _shape(_rrect(cx - w / 2 + 6, cy - h / 2 + 14, cx + w / 2 + 6, cy + h / 2 + 14, h / 2),
               "000000", 0.55, rf"\blur14\fad({t0},0)", 5),
        _shape(path, "E9EFF4", 1, pop, 6),  # &HBBGGRR: cream F4EFE9
        _shape(_thumb(gx + iw / 2, cy - 2, iw), "1A0E0E", 1, pop, 7),
        *_tx(gx + iw + h * 0.2, cy + 2, "LIKE", size, COND, "1A0E0E", 4, sp=4, layer=8,
             halo=0, t0=t0),
    ]


def _end_channel(item: dict[str, Any], acc: str, rgb: str) -> tuple[list[str], list[str]]:
    """The channel card: the NodzZone animation as drawn, with Like and Subscribe under it."""
    sub, _ = _texts(item)
    gh = round(W * 320 / 800)  # the picture is 800 x 320, shown full width
    cy = CHANNEL_Y + gh + 190
    ev = _like(60 + 190, cy, 380, 134)
    ev += _subscribe(60 + 380 + 40 + 280, cy, 560, 134)
    if sub:
        ev += _tx(540, cy + 130, sub.upper(), 44, COND, "D9D2CC", sp=5, t0=500)
    return ev, []


STYLE_FN = {
    "start": {
        "impact": _start_impact,
        "question": _start_question,
        "cinematic": _start_cinematic,
        "poster": _start_poster,
        "versus": _start_versus,
    },
    "end": {
        "channel": _end_channel,
        "brand": _end_brand,
        "banner": _end_banner,
        "thanks": _end_thanks,
        "spotlight": _end_spotlight,
    },
}


def _build(item: dict[str, Any], two: bool) -> tuple[str, list[str], str]:
    """(ASS script, grading filters, style used). Versus needs two stills, else it falls back."""
    style = style_of(item)
    if style == "versus" and not two:
        style = "poster"
    acc, _ = colours(item)
    ev, vf = STYLE_FN["end" if item.get("kind") == "end" else "start"][style](item, _bgr(acc), acc)
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 2",
        "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Shape,{BODY_FONT},20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        f"Style: Text,{TITLE_FONT},100,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]  # fmt: skip
    return "\n".join([*head, *ev, ""]), vf, style


def screen_ass(item: dict[str, Any]) -> str:
    return _build(item, True)[0]


# --- render ---------------------------------------------------------------------------


def _still(i: int, w: int, h: int, n: int, label: str) -> str:
    """Input i as a w x h picture with a slow push-in over n frames."""
    bw, bh = w * 3 // 2, h * 3 // 2
    return (
        f"[{i}:v]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
        f"zoompan=z='1+0.07*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n}:s={w}x{h}:fps={FPS}[{label}]"
    )


def render_screen(
    tc: FFmpegToolchain,
    item: dict[str, Any],
    folder: Path,
    bgs: list[Path],
    out_mp4: Path,
    out_jpg: Path,
) -> None:
    """The screen as an MP4 (with a silent audio track, so it joins any Short) and a still."""
    if not tc.has_filter("ass"):
        raise ToolchainError("this FFmpeg build has no libass: screens need it")
    d = max(1.0, float(item.get("duration_s") or 2.5))
    n = round(d * FPS)
    _, tint = colours(item)
    script, grade, style = _build(item, len(bgs) >= 2)
    ass = f"{out_mp4.stem}.ass"
    (folder / ass).write_text(script, encoding="utf-8")
    fonts = folder / "fonts"
    fonts.mkdir(exist_ok=True)
    for f in FONTS.glob("*.ttf"):
        if not (fonts / f.name).is_file():
            (fonts / f.name).write_bytes(f.read_bytes())
    use = [] if style == "channel" else bgs[: 2 if style == "versus" else 1]
    g = ",".join(grade)
    if style == "channel":
        inputs = ["-f", "lavfi", "-i", f"color=c=0x{CHANNEL_BG}:s={W}x{H}:r={FPS}:d={d:.3f}",
                  "-stream_loop", "-1", "-i", str(CHANNEL_GIF)]
        nv = 2
        gh = round(W * 320 / 800) // 2 * 2
        base = (f"[1:v]fps={FPS},scale={W}:{gh},format=yuva420p,"
                f"geq=lum='p(X,Y)':cb='p(X,Y)':cr='p(X,Y)':a='255*min(1,min(Y,{gh}-Y)/50)'[gf];"
                f"[0:v]format=yuv420p[bg];[bg][gf]overlay=0:{CHANNEL_Y}:shortest=1:format=auto,"
                "format=yuv420p")  # fmt: skip
    elif not use:
        inputs = ["-f", "lavfi", "-i", f"color=c=0x{tint}:s={W}x{H}:r={FPS}:d={d:.3f}"]
        base, nv = f"[0:v]format=yuv420p,{g}", 1
    else:
        inputs = [x for p in use for x in ("-i", p.name)]
        nv = len(use)
        if style == "versus":
            base = f"{_still(0, W, H // 2, n, 'ta')};{_still(1, W, H // 2, n, 'tb')};[ta][tb]vstack,format=yuv420p,{g}"
        else:
            base = f"{_still(0, W, H, n, 'za')};[za]format=yuv420p,{g}"
    fade = (
        f",fade=t=in:d=0.2,fade=t=out:st={d - 0.3:.3f}:d=0.3"
        if item.get("kind") == "end"
        else ",fade=t=in:d=0.1"
    )
    vf = f"{base},noise=alls=5:allf=t,ass={ass}:fontsdir=fonts{fade}[v]"
    tmp = out_mp4.with_suffix(".part.mp4")
    cmd = [
        tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin", *inputs,
        "-f", "lavfi", "-t", f"{d:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
        "-filter_complex", vf, "-map", "[v]", "-map", f"{nv}:a",
        "-t", f"{d:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4", tmp.name,
    ]  # fmt: skip
    _run(cmd, folder)
    tmp.replace(out_mp4)
    mid = min(d - 0.05, max(0.9, d * 0.6))
    _run([tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin", "-ss", f"{mid:.2f}", "-i",
          out_mp4.name, "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", out_jpg.name], folder)  # fmt: skip


def _run(cmd: list[str], cwd: Path) -> None:
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120, stdin=subprocess.DEVNULL, check=False,
                           **POPEN_FLAGS)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ToolchainError(f"could not make the screen: {e}") from e
    if p.returncode != 0:
        raise ToolchainError("could not make the screen: " + p.stderr.strip()[-300:])
