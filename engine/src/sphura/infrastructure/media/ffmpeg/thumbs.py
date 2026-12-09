# ruff: noqa: E501  (ASS header lines)
"""Publish thumbnails: the sharpest, best-lit moments of the finished video, lifted a little,
plus a title version set in the same type as the start screens. FFmpeg and numpy only."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from sphura.infrastructure.media.ffmpeg.gray import GrayFrameSampler
from sphura.infrastructure.media.ffmpeg.screens import (
    BODY_FONT,
    FONTS,
    PITCH,
    TITLE_FONT,
    _bgr,
    _block,
    _clean,
    _fade,
    _rect,
    _run,
    _shape,
    _text,
    wrap,
)
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain

GRID = 18  # candidate moments looked at
EDGE = (0.10, 0.88)  # skip the opening and the end, where start and end screens sit
GAP = 0.12  # picks are at least this share of the video apart
GRADE = "eq=contrast=1.09:saturation=1.28:gamma=0.96,unsharp=5:5:0.7:5:5:0.0,vignette=PI/7"


def _score(g: np.ndarray, portrait: bool) -> float:
    """Sharp, well exposed and contrasty. Captions and HUD rows at the edges are left out."""
    h = g.shape[0]
    a = g[int(h * 0.12) : int(h * 0.62)] if portrait else g[int(h * 0.1) : int(h * 0.75)]
    f = a.astype(np.float32)
    if f.size < 16:
        return 0.0
    sharp = float(np.abs(np.diff(f, axis=1)).mean() + np.abs(np.diff(f, axis=0)).mean())
    exposure = max(0.0, 1.0 - abs(float(f.mean()) - 105.0) / 105.0)
    contrast = min(float(f.std()) / 60.0, 1.0)
    return sharp * (0.35 + 0.65 * exposure) * (0.55 + 0.45 * contrast)


class ThumbMaker:
    def __init__(self, tc: FFmpegToolchain) -> None:
        self._tc = tc
        self._gray = GrayFrameSampler(tc)

    def pick(self, uri: str, dur: float, portrait: bool, n: int = 3,
             skip: tuple[float, float] = (0.0, 0.0)) -> list[float]:  # fmt: skip
        """The n best, well separated moments (seconds), best first. `skip` is the start and end
        screen length: they are not part of the Short, so no cover is taken from them."""
        span = max(dur - skip[0] - skip[1], 1.0)
        lo = skip[0] + min(max(span * EDGE[0], 3.0), span * 0.3)  # past the hook text
        hi = skip[0] + span * EDGE[1]
        times = [lo + (hi - lo) * i / (GRID - 1) for i in range(GRID)]
        w, h = (144, 256) if portrait else (256, 144)
        frames = self._gray.frames(uri, times, w, h)
        scored = sorted(
            ((_score(frames[i], portrait), t) for i, t in enumerate(times)), reverse=True
        )
        out: list[float] = []
        for _, t in scored:
            if all(abs(t - o) >= span * GAP for o in out):
                out.append(t)
            if len(out) == n:
                break
        for _, t in scored:  # a very short video: fill up with whatever is left
            if len(out) == n:
                break
            if t not in out:
                out.append(t)
        return out

    def render(
        self, uri: str, t: float, out: Path, work: Path, portrait: bool,
        title: str = "", accent: str = "F26B21",
    ) -> None:  # fmt: skip
        """One JPEG. With a title, the lower part is darkened and the title set big on it."""
        w, h = (1080, 1920) if portrait else (1280, 720)
        work.mkdir(parents=True, exist_ok=True)
        raw = work / f"{out.stem}.raw.jpg"
        ff = [self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin"]
        _run(
            [*ff, "-ss", f"{max(t, 0):.3f}", "-i", uri, "-frames:v", "1", "-q:v", "2", str(raw)],
            work,
        )
        fit = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
        text = _clean(title).upper()
        if not text or not self._tc.has_filter("ass"):
            vf = f"{fit},{GRADE}"
            _run([*ff, "-i", str(raw), "-vf", vf, "-frames:v", "1", "-q:v", "2", str(out)], work)
        else:
            ass = work / f"{out.stem}.ass"
            ass.write_text(_title_ass(text, w, h, portrait, _bgr(accent)), encoding="utf-8")
            fonts = work / "fonts"
            fonts.mkdir(exist_ok=True)
            for f in FONTS.glob("*.ttf"):
                if not (fonts / f.name).is_file():
                    (fonts / f.name).write_bytes(f.read_bytes())
            y0 = round(h * (0.42 if portrait else 0.35))
            vf = ",".join([fit, GRADE, *_fade_to(w, h, y0), f"ass={ass.name}:fontsdir=fonts"])
            _run([
                *ff, "-loop", "1", "-framerate", "30", "-i", str(raw), "-vf", vf,
                "-ss", "1", "-frames:v", "1", "-q:v", "2", str(out),
            ], work)  # fmt: skip
        raw.unlink(missing_ok=True)


def _fade_to(w: int, h: int, y0: int) -> list[str]:
    """Darkening from y0 down, as drawbox strips (the screens' gradient, sized to w x h)."""
    return [s.replace("w=iw", f"w={w}") for s in _fade(y0, h, 0.0, 0.9)]


def _title_ass(text: str, w: int, h: int, portrait: bool, acc: str) -> str:
    sizes = (330, 290, 255, 225, 195, 170, 150) if portrait else (200, 175, 155, 135, 115, 100)
    lines, size = wrap(text, int(w * (0.86 if portrait else 0.8)), sizes, 3 if portrait else 2)
    x = w * 0.075
    bottom = h * (0.93 if portrait else 0.9)
    top = bottom - len(lines) * size * PITCH
    ev = _block(x, top, lines, size, left=True)
    ev = [e.replace(r"\fad(170,0)", "") for e in ev]  # a still: no fade-in
    ev.append(
        _shape(_rect(x, top - size * 0.3, x + w * 0.16, top - size * 0.3 + max(8, h // 130)), acc)
    )
    tag = _text(x, top - size * 0.55, "NODZZONE", max(34, size // 6), acc, 1, BODY_FONT, r"\fsp6")
    ev.append(tag)
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "WrapStyle: 2",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Shape,{BODY_FONT},20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        f"Style: Text,{TITLE_FONT},100,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]  # fmt: skip
    return "\n".join([*head, *ev, ""])
