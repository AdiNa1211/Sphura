"""On-screen text as an ASS subtitle file, rendered by libass (proper fonts on every OS,
outlines and pop-in animation without font-file paths in the filter graph)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from sphura.domain.models import TextOverlay
from sphura.infrastructure.media.ffmpeg.fontmetrics import metrics
from sphura.pipeline.captions import CAPTION_PRESETS, caption_preset, even_words, word_chunks

# Dialogue lines flash a warm gold as they appear and settle to white, a quick shimmer
SHIMMER = r"{\1c&H8CE6FF&\t(0,450,\1c&HFFFFFF&)}"
FONT = "Arial Black"  # ships with Windows and macOS; libass falls back elsewhere
BAR_FONT = "Arial"
SUB_BAND = (0.645, 0.86)  # where a 16:9 game's subtitles land in a full-height 9:16 crop
GOLD = "&H00D7FF&"  # the stressed word of a hook, the spoken word of a creator caption
HOOK_LINES = 2  # a hook is read in one glance: shrink a long one to two lines
HOOK_MIN_SCALE = 0.7
_FONT_FILE = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "ariblk.ttf"


def text_width(text: str, size: float) -> float:
    """Pixel width of `text` in Arial Black at libass size `size`; an estimate when the
    font file can't be read."""
    m = metrics(str(_FONT_FILE))
    return m.width(text, size) if m else len(text) * size * 0.56


def _lines_needed(words: list[str], size: float, room: float) -> int:
    lines, used = 1, 0.0
    space = text_width(" ", size)
    for w in words:
        ww = text_width(w, size)
        if used and used + space + ww > room:
            lines, used = lines + 1, ww
        else:
            used += (space if used else 0) + ww
    return lines


def hook_size(text: str, size: int, width: int) -> int:
    """The hook's font size: as large as the style allows while it fits on HOOK_LINES
    lines (never below HOOK_MIN_SCALE of the style's size). The editor (edStyleBox)
    shrinks the same way."""
    words = text.upper().split()
    room = width - 2 * (width // 12)
    fs = float(size)
    while fs > size * HOOK_MIN_SCALE and _lines_needed(words, fs, room) > HOOK_LINES:
        fs -= size * 0.04
    return round(max(fs, size * HOOK_MIN_SCALE))


def _cap_style(name: str, preset: str, size: int, base: float, width: int, margin_v: int) -> str:
    _l, font, k, color, outline, box, _who, _band = CAPTION_PRESETS[preset]
    narr = name == "narr"  # narration keeps the older subtitle look's thinner outline
    if narr and preset == "creator":  # whole narration lines: the heavy font, not the size
        k = 0.85
    fs, out = round(size * base * k), round(max(3, size // (14 if narr else 12)) * outline)
    back = "&H50000000" if box else "&H64000000" if narr else "&H96000000"
    side = width // (14 if narr else 10)
    return (f"Style: {name},{font},{fs},&H00{color},&H00FFFFFF,&H00000000,{back},-1,0,0,0,"
            f"100,100,0,0,{3 if box else 1},{max(out, 6) if box else out},{0 if box else 1},2,"
            f"{side},{side},{margin_v},1")  # fmt: skip


def overlays_ass(overlays: list[TextOverlay], width: int, height: int, bar_h: int = 0,
                 captions: str = "classic") -> str:  # fmt: skip
    """Styles: hook (pop-in, key word in yellow), caps (plain all-caps opener),
    bar (black reaction line centred in the white caption bar); sub and narr are the
    dialogue and narration captions in the chosen caption look."""
    preset = caption_preset(captions)
    show_who = CAPTION_PRESETS[preset][6]
    size = round(min(width, height) * 0.085)
    margin_v = round(height * (0.2 if height > width * 1.5 else 0.1))  # clear of platform UI
    bar_size = round(width * 0.064)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: hook,{FONT},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,"
        f"-1,0,0,0,100,100,0,0,1,{max(4, size // 10)},3,8,{width // 12},{width // 12},"
        f"{margin_v},1",
        f"Style: caps,{FONT},{round(size * 0.9)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,"
        f"-1,0,0,0,100,100,1,0,1,{max(3, size // 12)},0,8,{width // 14},{width // 14},"
        f"{margin_v},1",
        f"Style: bar,{BAR_FONT},{bar_size},&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,"
        f"-1,0,0,0,100,100,0,0,1,0,0,5,{width // 16},{width // 16},0,1",
        _cap_style("sub", preset, size, 0.64, width, margin_v),
        _cap_style("narr", preset, size, 0.7, width, margin_v),
        f"Style: plain,{BAR_FONT},{round(size * 0.7)},&H00FFFFFF,&H00FFFFFF,&H00000000,"
        f"&H64000000,-1,0,0,0,100,100,0,0,1,{max(3, size // 14)},1,2,{width // 14},"
        f"{width // 14},{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for o in overlays:
        if o.style == "bar":
            body = rf"{{\pos({width // 2},{bar_h // 2})}}" + _esc(o.text)
        elif o.style == "caps":
            body = r"{\fad(120,250)}" + _esc(o.text).upper()
        elif o.style in ("plain", "narr"):
            body = r"{\fad(80,120)}" + _esc(o.text)
        elif o.style == "sub" and preset == "creator":
            lines += _creator_lines(o, _place(o, width, height, size, bar_size))
            continue
        elif o.style == "sub":  # "Speaker|line": the name in gold above the words
            who, _, said = o.text.rpartition("|")
            if not show_who:
                who = ""
            name = (r"{\c&H37AFD4&\fs" + str(round(size * 0.45)) + "}" + _esc(who).upper()
                    + r"{\r}\N") if who else ""  # fmt: skip
            body = r"{\fad(60,100)}" + name + SHIMMER + (_sung(o) if o.words else _esc(said))
        else:
            # Pop in: start small, overshoot, settle; fade out at the end. Readable from the
            # first frame: the scale-up is quick and the text is never more than two lines.
            fit = ""
            if o.style == "hook" and abs(o.size - 1.0) <= 0.01:
                fs = hook_size(o.text, size, width)
                fit = rf"\fs{fs}" if fs != size else ""
            anim = (
                r"{\fad(40,200)\blur0.6" + fit + r"\fscx72\fscy72"
                r"\t(0,110,\fscx106\fscy106)\t(110,200,\fscx100\fscy100)}"
            )
            # A chosen colour applies to the whole line instead of the yellow key word
            body = anim + (_esc(o.text).upper() if o.color else _styled(o.text))
        lines.append(f"Dialogue: 1,{_ts(o.start_s)},{_ts(o.end_s)},{o.style},,0,0,0,,"
                     f"{_place(o, width, height, size, bar_size)}{body}")  # fmt: skip
    return "\n".join(lines) + "\n"


STOP = {"the", "a", "an", "and", "or", "to", "of", "in", "on", "at", "for", "with", "is",
        "was", "he", "she", "it", "this", "that", "his", "her", "you", "your", "i", "my",
        "be", "did", "do", "not", "just", "how", "what", "who", "all", "out", "up"}  # fmt: skip


def _styled(text: str) -> str:
    """Uppercase, with the words the AI stressed (written in caps) or else the longest
    meaningful word in yellow, the way short-form creators emphasise a hook."""
    words = _esc(text).split()
    caps = {i for i, w in enumerate(words) if len(w) > 1 and w.isupper()}
    if not caps:
        content = [(len(w.strip(".,!?")), i) for i, w in enumerate(words)
                   if w.lower().strip(".,!?") not in STOP]  # fmt: skip
        caps = {max(content)[1]} if content else set()
    return " ".join(
        (r"{\c&H00D7FF&}" + w.upper() + r"{\c&HFFFFFF&}") if i in caps else w.upper()
        for i, w in enumerate(words)
    )


def base_size(style: str, width: int, height: int) -> float:
    """Font size a style uses before the overlay's own multiplier (also used by the editor)."""
    size = min(width, height) * 0.085
    return {"caps": size * 0.9, "plain": size * 0.7, "sub": size * 0.64, "narr": size * 0.7,
            "bar": width * 0.064}.get(style, size)  # fmt: skip


def _place(o: TextOverlay, width: int, height: int, size: int, bar_size: int) -> str:
    """Overrides for text moved, resized or recoloured in the timeline editor."""
    tags = ""
    if o.y is not None and o.style != "bar":  # the meme bar keeps its place
        tags += rf"\an5\pos({width // 2},{round(min(max(o.y, 0.02), 0.98) * height)})"
    if abs(o.size - 1.0) > 0.01:
        tags += rf"\fs{round(base_size(o.style, width, height) * o.size)}"
    if o.color and re.fullmatch(r"#[0-9a-fA-F]{6}", o.color):
        r, g, b = o.color[1:3], o.color[3:5], o.color[5:7]
        tags += rf"\1c&H{b}{g}{r}&"
    return "{" + tags + "}" if tags else ""


def _creator_lines(o: TextOverlay, place: str) -> list[str]:
    """A dialogue line as a run of short word groups, each on screen from its first word
    until the next group starts (or shortly after its last word), the word being spoken
    in gold. Groups pop in slightly so the eye follows the cut from one to the next."""
    said = o.text.rpartition("|")[2].strip()
    words = [(str(w), float(a), float(b)) for w, a, b in o.words]
    if not words or " ".join(w for w, _, _ in words) != said:
        words = even_words(said, o.start_s, o.end_s)  # edited text: time shared by length
    chunks = word_chunks(words)
    out = []
    for i, ch in enumerate(chunks):
        a = max(o.start_s, ch[0][1])
        limit = chunks[i + 1][0][1] if i + 1 < len(chunks) else o.end_s
        b = min(limit, max(ch[-1][2] + 0.5, a + 0.35))
        if b - a < 0.05:
            continue
        body = r"{\fscx94\fscy94\t(0,70,\fscx100\fscy100)\blur0.5}"
        for k, (w, wa, wb) in enumerate(ch):
            t0, t1 = max(0, round((wa - a) * 1000)), max(0, round((wb - a) * 1000))
            lit = (rf"{{\1c&HFFFFFF&\t({t0},{t0 + 1},\1c{GOLD})\t({t1},{t1 + 1},\1c&HFFFFFF&)}}"
                   if len(ch) > 1 else "")  # fmt: skip
            body += ("" if k == 0 else " ") + lit + _esc(w).upper()
        out.append(f"Dialogue: 1,{_ts(a)},{_ts(b)},sub,,0,0,0,,{place}{body}")
    return out


def _sung(o: TextOverlay) -> str:
    """Karaoke timing: each word switches from dim to the caption colour as it is spoken."""
    out, t = [r"{\2c&HB4B4B4&}"], o.start_s
    for word, a, b in o.words:
        a, b = max(a, t), max(b, a, t)
        if a > t:  # a pause before the word
            out.append(rf"{{\k{round((a - t) * 100)}}}")
        out.append(rf"{{\kf{max(1, round((b - a) * 100))}}}{_esc(word)} ")
        t = b
    return "".join(out).rstrip()


def cover_ass(width: int, height: int, top: float, name: str, tag: str, live: bool) -> str:
    """Branding on the banner over the face camera: a small logo on the left, a LIVE badge and
    a tagline on the right, all on the banner's middle line. The editor preview draws the same
    layout (editor.js edCoverHtml), so keep the proportions in step."""
    w, y = width, round(height * top)
    cy = y + (height - y) / 2

    def k(f: float) -> int:
        return round(w * f)

    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: cover,{BAR_FONT},{k(0.03)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]  # fmt: skip

    def put(text: str, layer: int = 1) -> None:
        lines.append(f"Dialogue: {layer},0:00:00.00,9:59:59.00,cover,,0,0,0,,{text}")

    def shape(path: str, colour: str, alpha: str = "00") -> str:
        return rf"{{\an7\pos(0,0)\bord0\shad0\p1\1c{colour}\1a&H{alpha}&}}{path}{{\p0}}"

    x = k(0.06)
    if name:
        mh, bw, sk, gap = k(0.05), k(0.011), k(0.012), k(0.009)
        t0, t1 = round(cy - mh / 2), round(cy + mh / 2)
        for i, col in enumerate(("&HFF8A3A&", "&HF755A8&")):
            x0 = x + i * (bw + gap)
            put(shape(f"m {x0 + sk} {t0} l {x0 + sk + bw} {t0} {x0 + bw} {t1} {x0} {t1}", col))
        tx = x + sk + 2 * bw + gap + k(0.018)
        put(
            rf"{{\an4\pos({tx},{round(cy)})\fs{k(0.034)}\fsp{k(0.003)}\bord0\shad0\b1}}"
            + _esc(name.upper())
        )
    right, ty = w - k(0.06), 0.0
    rows = [("live", 0.0)] * live + [("tag", 0.0)] * bool(tag)
    if not rows:
        return "\n".join(lines) + "\n"
    pitch = k(0.034)
    ty = cy - pitch * (len(rows) - 1) / 2
    fs_t, sp_t, fs_l, sp_l = k(0.022), k(0.0035), k(0.024), k(0.004)
    est_t = len(tag) * (0.62 * fs_t + sp_t) if tag else 0
    est_l = k(0.03) + 4 * (0.66 * fs_l + sp_l) if live else 0
    lx = round(right - max(est_t, est_l))
    for kind, _ in rows:
        if kind == "live":
            r, dx = k(0.0075), lx + k(0.0075)
            kk = round(r * 0.5523)

            def circle(rad: int, kc: int, dx: int = dx, cy: float = ty) -> str:
                return (
                    f"m {dx - rad} {round(cy)} b {dx - rad} {round(cy) - kc} {dx - kc} "
                    f"{round(cy) - rad} {dx} {round(cy) - rad} {dx + kc} {round(cy) - rad} "
                    f"{dx + rad} {round(cy) - kc} {dx + rad} {round(cy)} {dx + rad} "
                    f"{round(cy) + kc} {dx + kc} {round(cy) + rad} {dx} {round(cy) + rad} "
                    f"{dx - kc} {round(cy) + rad} {dx - rad} {round(cy) + kc} {dx - rad} "
                    f"{round(cy)}"
                )

            put(shape(circle(r * 2, kk * 2), "&H4B4BFF&", "C8"), 0)
            put(shape(circle(r, kk), "&H4B4BFF&"))
            put(
                rf"{{\an4\pos({lx + k(0.03)},{round(ty)})\fs{fs_l}\fsp{sp_l}\bord0\shad0\b1"
                r"\alpha&H1A&}LIVE"
            )
        else:
            put(
                rf"{{\an4\pos({lx},{round(ty)})\fs{fs_t}\fsp{sp_t}\bord0\shad0\b1"
                rf"\1c&HE6CDB9&\alpha&H40&}}{_esc(tag.upper())}"
            )
        ty += pitch
    return "\n".join(lines) + "\n"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", r"\N")


def _ts(t: float) -> str:
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"
