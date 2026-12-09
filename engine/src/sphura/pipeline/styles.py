"""Short-form styles, modelled on what performs for this kind of footage:

- hype: punchy creator edit (cold open, zooms, shake, speed ramps, SFX), 9:16
- meme: one moment, ~10 s, a white caption bar with a reaction line on top, game audio only,
  3:4 (the format of the most-viewed Phantom Blade Zero Short at the time of writing)
- cinematic: ~20 s, square, desaturated high-contrast grade, pixel-glitch transitions and
  accents on the music's beat, a short all-caps line at the start
"""

from __future__ import annotations

from dataclasses import dataclass

from sphura.domain.models import AspectRatio, Clip, TimeRange

STYLES = ("hype", "meme", "cinematic")
MEME_BAR_H = 300


@dataclass(frozen=True, slots=True)
class Geometry:
    out_w: int
    out_h: int
    video_h: int  # height of the footage area (below any caption bar)
    bar_h: int = 0

    @property
    def video_aspect(self) -> float:
        return self.out_w / self.video_h


def style_aspect(style: str, requested: AspectRatio) -> AspectRatio:
    return AspectRatio.PORTRAIT if style == "meme" else requested  # meme has its own layout


def geometry(clip: Clip, frame_w: int, frame_h: int) -> Geometry:
    if clip.style == "meme":
        return Geometry(1080, 1440, 1440 - MEME_BAR_H, MEME_BAR_H)
    size = {
        AspectRatio.VERTICAL: (1080, 1920),
        AspectRatio.SQUARE: (1080, 1080),
        AspectRatio.PORTRAIT: (1080, 1440),
    }.get(clip.aspect, (frame_w, frame_h))
    if clip.publish.get("caption_bar"):  # meme-style white caption bar on top
        bar = round(size[1] * 0.18) // 2 * 2
        return Geometry(size[0], size[1], size[1] - bar, bar)
    return Geometry(size[0], size[1], size[1])


# (seconds before the payoff, seconds after it): meme lands the payoff late, like a punchline;
# cinematic builds for longer and lets it breathe
_WINDOW = {"meme": (14.0, 6.0), "cinematic": (11.0, 8.0)}  # meme: setup, then payoff


def window_after(style: str) -> float:
    """Seconds a style keeps after its key moment."""
    return _WINDOW.get(style, (0.0, 0.0))[1]


CUT_VERSION = 5  # bump when cut rules change, so older cuts are re-made (v5: tight lead/tail)

# Hype edits: the most setup a Short keeps before its key hit, and the reaction beat kept
# after the judged payoff. Past these the viewer is watching a stream, not an edit.
HYPE_LEAD_MAX_S = 9.0
PAYOFF_REACTION_S = {"hype": 2.2, "meme": 3.0}
SPEECH_RUNOVER_S = 3.0  # an end may move this far to let a spoken line finish

# Seconds a style adds on top of the source footage (teaser, slow-mo, freeze-frame)
_EXTRA_S = {"hype": 2.0, "cinematic": 1.0, "meme": 0.6}
_SHARE_BEFORE = {"hype": 0.65, "meme": 0.7, "cinematic": 0.58}


def fit_length(
    segments: list[TimeRange], key: float, style: str, length_s: float, source_s: float
) -> list[TimeRange]:
    """length_s is a limit: a moment that already fits keeps its own length; a longer one
    is cut to fit, around the key moment like the style's own window."""
    if not segments:
        return segments
    target = max(3.0, length_s - _EXTRA_S.get(style, 1.0))
    share = _SHARE_BEFORE.get(style, 0.65)
    if sum(s.duration_s for s in segments) <= target:
        return segments
    lo, hi = segments[0].start_s, segments[-1].end_s
    a = min(max(key - target * share, lo), max(lo, hi - target))
    out, left = [], target
    for seg in segments:  # walk the parts from a, keeping jump cuts, until target is used
        s0 = max(seg.start_s, a)
        if s0 >= seg.end_s or left <= 0:
            continue
        e0 = min(seg.end_s, s0 + left)
        if e0 - s0 >= 0.5:
            out.append(TimeRange(s0, e0))
            left -= e0 - s0
    return out or segments


def trim_for_style(segments: list[TimeRange], key: float, style: str) -> list[TimeRange]:
    if style not in _WINDOW:
        return segments
    before, after = _WINDOW[style]
    a, b = key - before, key + after
    out = []
    for s in segments:  # clip each piece to the window; pieces that fall outside go
        lo, hi = max(s.start_s, a), min(s.end_s, b)
        if hi - lo >= 0.8:  # a fragment this short is a flicker, not a cut
            out.append(TimeRange(lo, hi))
    return out or segments


def _covers(segments: list[TimeRange], a: float, b: float) -> bool:
    """True when one segment holds [a, b] whole (segments are disjoint and ordered)."""
    return any(s.start_s <= a and b <= s.end_s for s in segments)


def ensure_span(
    segments: list[TimeRange],
    payoff_s: float | None,
    pad_before: float = 0.5,
    pad_after: float = 1.5,
    max_s: float | None = None,
) -> list[TimeRange]:
    """Guarantee [payoff - pad_before, payoff + pad_after] is inside the cut.

    Style windows centre on a signal key, which can be nowhere near the judged
    payoff, so this runs after trimming: the missing piece is widened back in, never
    trimmed away (setup shortens before the payoff does). `max_s` is the source
    duration, so the widening can't run past the end of the file."""
    if payoff_s is None or not segments:
        return segments
    a = max(0.0, payoff_s - pad_before)
    b = payoff_s + pad_after
    if max_s is not None:
        b = min(b, max_s)
    if b <= a or _covers(segments, a, b):
        return segments
    out = list(segments)
    idx = next((i for i, s in enumerate(out) if s.start_s <= payoff_s <= s.end_s), None)
    if idx is None:  # payoff in a gap or past the end: widen the piece that reaches it
        idx = next((i for i, s in enumerate(out) if s.end_s > payoff_s), len(out) - 1)
    s = out[idx]
    out[idx] = TimeRange(min(s.start_s, a), max(s.end_s, b))
    return out


def tighten(
    segments: list[TimeRange],
    style: str,
    key: float,
    hook_s: float | None,
    payoff_s: float | None,
    speech: list[tuple[float, float]] | None = None,
    min_s: float = 0.0,
) -> list[TimeRange]:
    """Open close to the action and end on the reaction, not on whatever followed it.

    Lead: a hype edit keeps at most HYPE_LEAD_MAX_S of setup before the key hit (or from
    the judged hook instant, when that is earlier). Tail: after the judged payoff only the
    reaction beat stays; a line still being spoken there is allowed to finish. Nothing is
    trimmed when the result would fall under `min_s`."""
    if not segments:
        return segments
    lo, hi = segments[0].start_s, segments[-1].end_s
    start, end = lo, hi
    if style == "hype":
        start = key - HYPE_LEAD_MAX_S
        if hook_s is not None and hook_s < key:
            start = min(start, hook_s - 0.6)
        start = max(lo, start)
    tail = PAYOFF_REACTION_S.get(style)
    if tail is not None and payoff_s is not None and lo < payoff_s < hi:
        end = payoff_s + tail
        for a, b in speech or []:  # don't cut a line off mid-word
            if a < end < b and b - end <= SPEECH_RUNOVER_S:
                end = b + 0.15
        end = min(hi, max(end, key + 0.8))
    if start <= lo + 1e-6 and end >= hi - 1e-6:
        return segments
    out = []
    for s in segments:
        a, b = max(s.start_s, start), min(s.end_s, end)
        if b - a >= 0.8:
            out.append(TimeRange(a, b))
    if not out or sum(s.duration_s for s in out) < min_s:
        return segments
    return out
