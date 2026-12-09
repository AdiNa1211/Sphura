"""Phase 6a: turn a ranked highlight into an editable Clip (EDL) with dead time removed."""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from sphura.domain.models import (
    MIN_CLIP_S,
    AIJudgement,
    AspectRatio,
    Clip,
    TextOverlay,
    TimeRange,
)
from sphura.domain.transcript import Transcript
from sphura.pipeline.ranking import RankedHighlight
from sphura.pipeline.timeline import SignalTimeline

DEAD_MIN_S = 1.6  # quieter/stiller than this long inside a clip becomes a jump cut
EDGE_DEAD_MIN_S = 1.0  # dead lead-in/tail shorter than this is kept
KEEP_MARGIN_S = 0.3  # keep a little of each dead stretch so cuts don't feel abrupt
MIN_PIECE_S = 1.0  # don't leave slivers of footage between two cuts
HOOK_S = 3.0
PAYOFF_LEAD_S = 4.0  # quiet setup protected when no hook instant was judged
PAYOFF_TAIL_S = 2.0  # reaction beat after the outcome: never cut as dead air
SENTENCE_SNAP_S = 2.0  # a style-trimmed edge this close to a boundary moves to it


def protected_range(j: AIJudgement | None) -> TimeRange | None:
    """hook -> payoff + reaction: dead time may never be cut from inside this, or the
    landing of the moment (often quiet) disappears from the clip."""
    if j is None:
        return None
    end = j.payoff_s + PAYOFF_TAIL_S if (j.payoff_seen and j.payoff_s is not None) else None
    start = j.hook_s
    if start is None and end is not None and j.payoff_s is not None:
        start = j.payoff_s - PAYOFF_LEAD_S
    if end is None and j.hook_s is not None:
        end = j.hook_s + PAYOFF_TAIL_S
    if start is None or end is None or end <= start:
        return None
    return TimeRange(max(0.0, start), end)


def dead_air_ok(j: AIJudgement | None, style: str = "") -> bool:
    """Dead air is only trimmed from plain gameplay: story scenes, cutscenes, strong
    emotion, dialogue that matters and the cinematic style keep every quiet beat."""
    if style == "cinematic":
        return False
    if j is None:
        return True
    cinematic = j.category is not None and j.category.value == "cinematic"
    return not (cinematic or "cutscene" in j.tags or j.emotion >= 6 or j.dialogue_matters)


def cut_dead_time(
    span: TimeRange,
    tl: SignalTimeline | None,
    transcript: Transcript | None,
    j: AIJudgement | None,
    style: str = "",
) -> list[TimeRange]:
    """`remove_dead_time` where it is safe, always keeping hook to payoff + reaction."""
    if tl is None or not dead_air_ok(j, style):
        return [span]
    return remove_dead_time(span, tl, transcript, protected_range(j))


def build_clip(
    r: RankedHighlight, tl: SignalTimeline | None, transcript: Transcript | None
) -> Clip:
    c = r.candidate
    span = c.clip_range
    j = c.judgement
    segments = cut_dead_time(span, tl, transcript, j)
    title = (j.title if j and j.title else "") or f"Moment at {_hms(c.peak_s)}"
    overlays = []
    if j and j.hook:
        total = sum(s.duration_s for s in segments)
        overlays.append(TextOverlay(j.hook, 0.0, min(HOOK_S, total)))
    return Clip(
        project_id=c.project_id,
        asset_id=c.asset_id,
        title=title,
        segments=segments,
        aspect=AspectRatio.LANDSCAPE,  # 9:16 reframing arrives in Phase 7
        overlays=overlays,
        candidate_id=c.id,
        rank=r.rank,
    )


def dead_mask(tl: SignalTimeline, transcript: Transcript | None) -> npt.NDArray[np.bool_]:
    f = tl.features
    n = tl.length
    still = f.get("still", np.zeros(n, np.float32)) > 0
    quiet_static = (np.nan_to_num(f.get("z_motion", np.zeros(n))) < -0.5) & (
        np.nan_to_num(f.get("z_loud_rel", np.zeros(n))) < 0.0
    )
    dead = still | quiet_static
    if transcript:
        for s in transcript.segments:  # never cut while someone is talking
            a, b = int(s.start_s / tl.hop_s), int(np.ceil(s.end_s / tl.hop_s))
            dead[max(0, a) : min(n, b)] = False
    return np.asarray(dead, dtype=bool)


def remove_dead_time(
    span: TimeRange, tl: SignalTimeline, transcript: Transcript | None,
    protect: TimeRange | None = None,
) -> list[TimeRange]:  # fmt: skip
    hop = tl.hop_s
    mask = dead_mask(tl, transcript)
    if protect is not None:  # a quiet reaction inside the payoff still belongs on screen
        pa = int(protect.start_s / hop)
        pb = min(tl.length, int(np.ceil(protect.end_s / hop)))
        mask[max(0, pa) : pb] = False
    a, b = int(span.start_s / hop), min(tl.length, int(np.ceil(span.end_s / hop)))
    runs = _runs(mask[a:b])

    start, end = span.start_s, span.end_s
    cuts: list[tuple[float, float]] = []
    for i0, i1 in runs:
        t0, t1 = span.start_s + i0 * hop, span.start_s + i1 * hop
        if i0 == 0 and t1 - t0 >= EDGE_DEAD_MIN_S:
            start = max(start, t1 - KEEP_MARGIN_S)
        elif i1 == b - a and t1 - t0 >= EDGE_DEAD_MIN_S:
            end = min(end, t0 + KEEP_MARGIN_S)
        elif t1 - t0 >= DEAD_MIN_S:
            cuts.append((t0 + KEEP_MARGIN_S, t1 - KEEP_MARGIN_S))

    pieces: list[TimeRange] = []
    cursor = start
    for c0, c1 in cuts:
        if c0 - cursor >= MIN_PIECE_S:
            pieces.append(TimeRange(cursor, c0))
        cursor = max(cursor, c1)
    if end - cursor >= MIN_PIECE_S:
        pieces.append(TimeRange(cursor, end))

    # Too much removed: a jumpy 9 s clip is worse than an honest 20 s one
    if not pieces or sum(p.duration_s for p in pieces) < MIN_CLIP_S:
        return [span]
    return pieces


def snap_to_sentences(
    segments: list[TimeRange],
    transcript: Transcript | None,
    tolerance_s: float = SENTENCE_SNAP_S,
    max_s: float | None = None,
) -> list[TimeRange]:
    """Style trimming re-introduces the mid-sentence edges candidate snapping removed:
    move each edge out to a sentence boundary when one is within `tolerance_s`.
    Edges only move outward, so a contained payoff stays contained. `max_s` keeps the
    end inside the source file."""
    if not segments or transcript is None or not transcript.segments:
        return segments
    out: list[TimeRange] = []
    for i, seg in enumerate(segments):
        a, b = seg.start_s, seg.end_s
        for s in transcript.segments:
            if s.start_s < a < s.end_s and a - s.start_s <= tolerance_s:
                a = s.start_s
            if s.start_s < b < s.end_s and s.end_s - b <= tolerance_s:
                b = s.end_s + 0.2
        if out:  # snapped pieces must never run into each other
            a = max(a, out[-1].end_s + 0.1)
        if i + 1 < len(segments):
            b = min(b, segments[i + 1].start_s - 0.1)
        if max_s is not None:
            b = min(b, max_s)
        if b - a >= 0.5:
            out.append(TimeRange(a, b))
    return out or segments


def _runs(mask: npt.NDArray[np.bool_]) -> list[tuple[int, int]]:
    """[start, end) index pairs of consecutive True values."""
    if mask.size == 0:
        return []
    padded = np.concatenate([[False], mask, [False]]).astype(np.int8)
    edges = np.flatnonzero(np.diff(padded))
    return [(int(edges[i]), int(edges[i + 1])) for i in range(0, len(edges), 2)]


def _hms(t: float) -> str:
    s = int(t)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
