"""Phase 1: boundary correctness. A clip must always contain its judged payoff (and
the reaction beat after it), never start mid-sentence, and never lose the moment to
dead-time removal or a style window centred on a signal key."""

from __future__ import annotations

import json

import numpy as np

from sphura.domain.models import (
    AIJudgement,
    HighlightCandidate,
    HighlightCategory,
    HighlightTier,
    TimeRange,
    bound_refined,
)
from sphura.domain.transcript import Transcript, TranscriptSegment
from sphura.pipeline.candidates import CandidateWindow
from sphura.pipeline.clips import build_clip, remove_dead_time, snap_to_sentences
from sphura.pipeline.judge import parse_judgement
from sphura.pipeline.ranking import RankedHighlight
from sphura.pipeline.styles import CUT_VERSION, ensure_span, trim_for_style
from sphura.pipeline.timeline import SignalTimeline

PROVIDER = "test/local"


def judgement(**over: object) -> AIJudgement:
    base: dict[str, object] = {
        "provider": PROVIDER,
        "is_highlight": True,
        "category": HighlightCategory.ACTION,
        "quality": 7,
        "standalone": True,
        "what_happens": "Kratos lands the finishing blow",
        "reason": "the outcome is visible",
        "title": "Kratos vs the Wolf",
        "hook": "the final strike",
        "confidence": 0.8,
    }
    base.update(over)
    return AIJudgement(**base)  # type: ignore[arg-type]


def candidate(j: AIJudgement | None, lo: float = 100.0, hi: float = 160.0) -> HighlightCandidate:
    return HighlightCandidate(
        project_id="p",
        asset_id="a",
        range=TimeRange(lo, hi),
        peak_s=(lo + hi) / 2,
        signal_score=0.99,
        peak_score=1.0,
        judgement=j,
    )


def window(
    lo: float = 100.0, hi: float = 170.0, transcript: list[TranscriptSegment] | None = None
) -> CandidateWindow:
    return CandidateWindow(
        start_s=lo,
        end_s=hi,
        peak_s=(lo + hi) / 2,
        peak_score=1.0,
        signal_score=0.9,
        drivers=(),
        transcript=transcript or [],
    )


def model_text(**over: object) -> str:
    base: dict[str, object] = {
        "is_highlight": True,
        "category": "action",
        "quality": 7,
        "confidence": 0.9,
        "start_offset_s": 5.0,
        "end_offset_s": 65.0,
    }
    base.update(over)
    return json.dumps(base)


def timeline(dead: tuple[float, float] = (10.0, 30.0), duration: float = 40.0) -> SignalTimeline:
    hop = 0.5
    still = np.zeros(int(duration / hop), dtype=np.float32)
    still[int(dead[0] / hop) : int(dead[1] / hop)] = 1.0
    return SignalTimeline(hop, duration, {"still": still})


def transcript_of(*segments: TranscriptSegment, duration: float = 40.0) -> Transcript:
    return Transcript("en", 1.0, "test", 0, duration, list(segments))


# --- stored judgements: clip_range repairs what the model got wrong ---------------


def test_clip_range_widens_a_refined_range_that_hides_the_payoff() -> None:
    j = judgement(refined=TimeRange(100, 118), payoff_seen=True, payoff_s=130.0)
    r = candidate(j).clip_range
    assert r.start_s <= 130.0 <= r.end_s
    assert r.end_s >= 132.0  # the reaction beat is in there too
    assert r.start_s >= 100.0 and r.end_s <= 160.0  # never past the candidate window


def test_clip_range_widens_when_the_model_started_after_the_payoff() -> None:
    j = judgement(refined=TimeRange(128, 150), payoff_seen=True, payoff_s=120.0)
    r = candidate(j).clip_range
    assert r.start_s <= 120.0
    assert r.start_s >= 100.0  # setup stops at the window, not before it


def test_clip_range_keeps_the_hook_in_frame() -> None:
    j = judgement(refined=TimeRange(110, 150), hook_s=105.0)
    assert candidate(j).clip_range.start_s <= 105.0


def test_clip_range_enforces_the_minimum_length() -> None:
    j = judgement(refined=TimeRange(120, 126))  # 6 s: too short to stand alone
    r = candidate(j).clip_range
    assert r.duration_s >= 15.0
    assert 100.0 <= r.start_s < r.end_s <= 160.0


def test_clip_range_caps_the_length_and_still_keeps_the_payoff() -> None:
    j = judgement(refined=TimeRange(100, 300), payoff_seen=True, payoff_s=110.0)
    r = candidate(j, lo=100.0, hi=400.0).clip_range
    assert r.duration_s <= 90.0
    assert r.start_s <= 110.0 <= r.end_s


def test_clip_range_falls_back_when_the_refined_range_misses_the_window() -> None:
    j = judgement(refined=TimeRange(500, 520))
    assert candidate(j).clip_range == TimeRange(100.0, 160.0)


def test_clip_range_uses_the_candidate_when_there_is_no_judgement() -> None:
    assert candidate(None).clip_range == TimeRange(100.0, 160.0)


def test_bound_refined_is_none_without_a_refinement() -> None:
    assert bound_refined(None, TimeRange(0, 60)) is None


# --- parse time: repair before anything can consume the range ---------------------


def test_parse_repairs_a_refined_range_that_excludes_the_payoff() -> None:
    # window 100..170; the model tightens to 100..140 but the payoff is at 155
    text = model_text(
        start_offset_s=0.0,
        end_offset_s=40.0,
        payoff_seen=True,
        payoff_what="the boss collapses",
        payoff_offset_s=55.0,
    )
    j = parse_judgement(text, window(), PROVIDER)
    assert j.refined is not None
    assert j.refined.start_s <= 155.0 <= j.refined.end_s
    assert j.refined.end_s >= 157.0  # payoff + reaction beat
    assert j.refined.start_s >= 100.0 and j.refined.end_s <= 170.0
    assert j.refined.duration_s >= 15.0


def test_parse_snaps_a_mid_sentence_edge_to_the_boundary() -> None:
    lines = [
        TranscriptSegment(100.0, 120.0, "we need to talk"),
        TranscriptSegment(120.0, 140.0, "there is no time"),
    ]
    text = model_text(start_offset_s=2.0, end_offset_s=37.0)
    j = parse_judgement(text, window(transcript=lines), PROVIDER)
    assert j.refined is not None
    assert j.refined.start_s == 100.0  # 102 s sits 2 s into the sentence
    assert j.refined.end_s == 140.2  # 137 s sits 3 s before its end


def test_parse_still_loads_json_from_before_payoff_fields() -> None:
    j = parse_judgement(model_text(), window(), PROVIDER)
    assert j.payoff_seen is False
    assert j.payoff_s is None and j.hook_s is None
    assert j.refined is not None  # 60 s of a 70 s window, unchanged by the repair


# --- dead time: the reaction is quiet, not dead ----------------------------------


def test_dead_time_removal_cuts_a_quiet_stretch_but_never_the_protected_payoff() -> None:
    tl = timeline()
    span = TimeRange(0, 40)
    without = remove_dead_time(span, tl, None)
    assert not any(s.start_s <= 20.0 <= s.end_s for s in without)  # payoff was cut
    protected = remove_dead_time(span, tl, None, TimeRange(18, 22))
    assert any(s.start_s <= 20.0 <= s.end_s for s in protected)


def test_build_clip_keeps_a_payoff_that_dead_time_would_cut() -> None:
    j = judgement(
        refined=TimeRange(0, 40), payoff_seen=True, payoff_s=20.0, hook_s=12.0
    )
    r = RankedHighlight(
        rank=1, candidate=candidate(j, lo=0.0, hi=40.0), score=0.9, tier=HighlightTier.TOP
    )
    clip = build_clip(r, timeline(), None)
    assert any(s.start_s <= 20.0 <= s.end_s for s in clip.segments)


def test_build_clip_without_a_timeline_keeps_the_whole_window() -> None:
    j = judgement(refined=TimeRange(0, 40), payoff_seen=True, payoff_s=20.0)
    r = RankedHighlight(
        rank=1, candidate=candidate(j, lo=0.0, hi=40.0), score=0.9, tier=HighlightTier.TOP
    )
    assert build_clip(r, None, None).segments == [TimeRange(0, 40)]


# --- style cutting: the payoff is the key, and the trim can never lose it ---------


def test_payoff_keyed_trim_contains_the_payoff_and_reaction() -> None:
    payoff = 40.0
    trimmed = trim_for_style([TimeRange(0, 60)], key=payoff, style="cinematic")
    assert trimmed[0].start_s <= payoff <= trimmed[0].end_s
    out = ensure_span(trimmed, payoff)
    assert out[0].start_s <= payoff - 0.5
    assert out[0].end_s >= payoff + 1.5


def test_trim_for_style_ignores_pieces_outside_the_window() -> None:
    segs = [TimeRange(0, 5), TimeRange(50, 60)]
    assert trim_for_style(segs, key=20.0, style="meme") == segs  # never raises


def test_trim_for_style_clips_a_piece_to_the_window() -> None:
    assert trim_for_style([TimeRange(0, 30)], key=20.0, style="meme") == [
        TimeRange(6.0, 26.0)
    ]


def test_ensure_span_extends_a_cut_that_ends_before_the_payoff() -> None:
    assert ensure_span([TimeRange(0, 10)], 20.0) == [TimeRange(0, 21.5)]


def test_ensure_span_extends_a_cut_that_starts_after_the_payoff() -> None:
    assert ensure_span([TimeRange(30, 45)], 20.0) == [TimeRange(19.5, 45)]


def test_ensure_span_bridges_a_gap_between_pieces() -> None:
    out = ensure_span([TimeRange(0, 18), TimeRange(24, 40)], 21.0)
    assert any(s.start_s <= 20.5 and s.end_s >= 22.5 for s in out)


def test_ensure_span_leaves_a_cut_that_already_contains_the_payoff_alone() -> None:
    segs = [TimeRange(0, 30)]
    assert ensure_span(segs, 20.0) == segs


def test_ensure_span_never_runs_past_the_source_file() -> None:
    out = ensure_span([TimeRange(0, 10)], 20.0, max_s=20.6)
    assert out[0].end_s <= 20.6
    assert out[0].start_s <= 20.0 <= out[0].end_s


def test_ensure_span_without_a_payoff_changes_nothing() -> None:
    segs = [TimeRange(0, 10)]
    assert ensure_span(segs, None) == segs


# --- sentence snapping after the style trim --------------------------------------


def test_sentence_snap_moves_a_mid_sentence_edge_outward() -> None:
    lines = [
        TranscriptSegment(10.0, 20.0, "one line"),
        TranscriptSegment(20.0, 30.0, "another line"),
    ]
    assert snap_to_sentences([TimeRange(12.0, 28.0)], transcript_of(*lines)) == [
        TimeRange(10.0, 30.2)
    ]


def test_sentence_snap_leaves_edges_that_are_far_from_a_boundary() -> None:
    t = transcript_of(TranscriptSegment(10.0, 20.0, "one line"))
    segs = [TimeRange(16.0, 17.5)]
    assert snap_to_sentences(segs, t) == segs


def test_sentence_snap_keeps_pieces_apart_and_never_moves_inward() -> None:
    t = transcript_of(
        TranscriptSegment(0.0, 10.0, "first"),
        TranscriptSegment(11.0, 30.0, "second"),
    )
    out = snap_to_sentences([TimeRange(2.0, 9.0), TimeRange(12.0, 25.0)], t)
    assert out[0].start_s <= 2.0 and out[0].end_s >= 9.0
    assert out[1].start_s <= 12.0 and out[1].end_s >= 25.0
    assert out[0].end_s < out[1].start_s  # jump cuts survive the snap


def test_sentence_snap_without_a_transcript_changes_nothing() -> None:
    segs = [TimeRange(1, 5)]
    assert snap_to_sentences(segs, None) == segs


def test_sentence_snap_keeps_the_end_inside_the_source_file() -> None:
    t = transcript_of(TranscriptSegment(10.0, 20.0, "one line"))
    out = snap_to_sentences([TimeRange(12.0, 19.0)], t, max_s=19.5)
    assert out[0].end_s <= 19.5


# --- the whole path, as ClipService.generate runs it -----------------------------


def test_style_cut_path_always_contains_the_payoff() -> None:
    payoff = 42.0
    base = [TimeRange(0, 60)]
    for style in ("meme", "cinematic", "hype"):
        trimmed = trim_for_style(base, key=payoff, style=style)
        out = ensure_span(trimmed, payoff)
        assert any(s.start_s <= payoff - 0.5 and payoff + 1.5 <= s.end_s for s in out), style


def test_cut_version_bumped_so_older_cuts_are_recut() -> None:
    assert CUT_VERSION == 5
