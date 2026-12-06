"""Phase 5: candidate/story window refinement (plan section "only if needed").

Story scenes keep their setup line across the 75 s split and short same-exchange runs;
fight finales start 28 s earlier; the calm after a fight becomes a window that
displaces the weakest peak window instead of growing the judge's bill; and a story or
lore moment cuts to one continuous beat (`moment_beat`) instead of pieces glued
together."""

from __future__ import annotations

import numpy as np
import pytest

from sphura.domain.models import AIJudgement, HighlightCandidate, HighlightCategory, TimeRange
from sphura.domain.transcript import Transcript, TranscriptSegment
from sphura.pipeline.candidates import (
    _FINALE_AFTER_S,
    _FINALE_BEFORE_S,
    FINALE,
    QUIET,
    CandidateWindow,
    _displace_peaks,
    _finales,
    _quiet_after_action,
    action_blocks,
)
from sphura.pipeline.planner import is_talky, moment_beat
from sphura.pipeline.story_windows import PAD_BEFORE_S, _scenes
from sphura.pipeline.timeline import SignalTimeline

PROVIDER = "test/local"
RICH = "The old father says the boy will die one day"  # 10 words


def _run(first: float, text: str, n: int) -> list[TranscriptSegment]:
    """n back-and-forth lines starting at `first`: 4 s apart, 3 s of speech each."""
    return [TranscriptSegment(first + 4 * k, first + 4 * k + 3, text) for k in range(n)]


# --- story windows: setup stays with its exchange (plan phase 5) ------------------


def test_the_scene_pad_gives_the_setup_line_four_seconds() -> None:
    assert PAD_BEFORE_S == 4.0  # was 1.5: the line before the scene is setup now


def test_a_scene_split_by_the_75s_cap_carries_the_line_it_split_on() -> None:
    head = _run(0.0, RICH, 19)  # 0..75 s: hits SCENE_MAX_S exactly
    tail = TranscriptSegment(76.0, 79.0, "yes he will die one day soon")  # 7 words

    scenes = _scenes([*head, tail])

    assert len(scenes) == 2
    assert scenes[1][0] is head[-1]  # the split-on line opens the new scene as setup
    assert scenes[1][-1] is tail


def test_a_short_run_in_the_same_exchange_is_setup_not_a_lost_scene() -> None:
    head = _run(0.0, RICH, 18)  # 0..71 s
    short = TranscriptSegment(72.0, 75.0, "Hm yes")  # 2 words, closes scene one
    setup = TranscriptSegment(76.0, 79.0, "The old father answers softly")  # 5 words
    mumble = TranscriptSegment(80.0, 83.0, "yes he will")  # 3 words: scene under 12
    rest = _run(90.0, RICH, 12)  # a fresh scene after a >4 s pause

    scenes = _scenes([*head, short, setup, mumble, *rest])

    assert len(scenes) == 2  # the sub-12-word run joined, it was not dropped
    assert setup in scenes[0] and mumble in scenes[0]
    assert scenes[0].count(short) == 1  # the split-on line is not read twice


def test_a_short_run_in_a_different_exchange_is_still_dropped() -> None:
    head = _run(0.0, RICH, 19)  # 0..75 s
    fragment = TranscriptSegment(80.0, 83.0, "just a few words here")  # >4 s after scene one
    rest = _run(90.0, RICH, 12)

    scenes = _scenes([*head, fragment, *rest])

    assert len(scenes) == 2
    assert all(fragment not in sc for sc in scenes)  # silence means a different exchange


# --- finales and the calm after action (plan phase 5) -----------------------------


def _fight_timeline(duration: float = 300.0, burst_end: float = 150.0) -> SignalTimeline:
    """A loud alternating burst (so the plateau sits above the 75th percentile) that
    action_blocks reads as one sustained fight, then calm."""
    hop = 0.5
    n = int(duration / hop)
    interest = np.zeros(n, dtype=np.float32)
    for i in range(int(burst_end / hop)):
        interest[i] = 1.0 if i % 2 == 0 else 0.9
    return SignalTimeline(hop, duration, {"interest": interest})


def test_the_finale_pre_roll_starts_28_seconds_before_the_finish() -> None:
    tl = _fight_timeline(duration=900.0)  # a 150 s fight in a 15 min video
    n = int(tl.duration_s / tl.hop_s)
    zeros = np.zeros(n, dtype=np.float32)

    blocks = action_blocks(tl.features["interest"], tl.hop_s)
    fins = _finales(tl, zeros, [], zeros)

    assert len(blocks) == 1
    assert len(fins) == 1
    _, b_s = blocks[0]
    assert fins[0].start_s == pytest.approx(b_s - _FINALE_BEFORE_S)
    assert fins[0].end_s == pytest.approx(min(tl.duration_s, b_s + _FINALE_AFTER_S))


def _calm_timeline(duration: float = 300.0) -> SignalTimeline:
    hop = 0.5
    n = int(duration / hop)
    interest = np.zeros(n, dtype=np.float32)
    interest[: int(60 / hop)] = 1.0  # the fight, already covered by `taken`
    return SignalTimeline(hop, duration, {"interest": interest})


def _zeros(tl: SignalTimeline) -> np.ndarray:
    return np.zeros(int(tl.duration_s / tl.hop_s), dtype=np.float32)


def test_the_calm_after_a_taken_window_becomes_a_window() -> None:
    tl = _calm_timeline()
    taken = [CandidateWindow(0.0, 60.0, 30.0, 1.0, 1.0, (FINALE,))]
    speech = [
        TranscriptSegment(62.0, 66.0, "He actually did it, he killed him"),
        TranscriptSegment(68.0, 72.0, "I cannot believe what I just saw"),
    ]

    found = _quiet_after_action(tl, _zeros(tl), speech, _zeros(tl), taken)

    assert len(found) == 1
    w = found[0]
    assert (w.start_s, w.end_s) == (60.0, 85.0)
    assert QUIET in w.drivers
    assert 0.96 <= w.signal_score <= 1.0  # the story-window band: judged, not pre-cut


def test_quiet_with_nobody_talking_is_just_dead_air() -> None:
    tl = _calm_timeline()
    taken = [CandidateWindow(0.0, 60.0, 30.0, 1.0, 1.0, (FINALE,))]

    assert _quiet_after_action(tl, _zeros(tl), [], _zeros(tl), taken) == []


def test_a_quiet_stretch_another_window_covers_is_not_taken_twice() -> None:
    tl = _calm_timeline()
    taken = [
        CandidateWindow(0.0, 60.0, 30.0, 1.0, 1.0, (FINALE,)),
        CandidateWindow(70.0, 130.0, 100.0, 1.0, 1.0, ()),  # covers 60..85 already
    ]
    speech = [
        TranscriptSegment(62.0, 66.0, "the reaction after the fight"),
        TranscriptSegment(132.0, 136.0, "and then the door opened again"),
    ]

    found = _quiet_after_action(tl, _zeros(tl), speech, _zeros(tl), taken)

    assert [w.start_s for w in found] == [130.0]  # only the stretch nothing covers


def test_quiet_windows_displace_the_weakest_peaks_and_never_grow_the_bill() -> None:
    def w(i: float, score: float, drivers: tuple[str, ...] = ()) -> CandidateWindow:
        return CandidateWindow(i, i + 20.0, i + 10.0, score, 0.9, drivers)

    peaks = [w(0, 0.9), w(30, 0.8), w(60, 0.7), w(90, 0.6)]
    finale = w(120, 0.95, (FINALE,))
    quiet = [w(200, 0.1, (QUIET,)), w(230, 0.1, (QUIET,)), w(260, 0.1, (QUIET,))]

    out = _displace_peaks([*peaks, finale], quiet, limit=8)  # 8 // 4 = 2 slots

    assert len(out) == 5  # exactly as many windows went to the judge as before
    assert peaks[0] in out and peaks[1] in out  # the strong peaks kept their slots
    assert peaks[2] not in out and peaks[3] not in out  # the weakest two gave them up
    assert finale in out  # a finale covers the payoff: never displaced
    assert [x for x in out if QUIET in x.drivers] == quiet[:2]


# --- one continuous beat for story/lore moments (plan phase 5) --------------------


def _moment(
    *,
    formats: tuple[str, ...] = (),
    intensity: int = 0,
    dialogue: bool = False,
    tags: tuple[str, ...] = (),
    drivers: tuple[str, ...] = (),
    payoff_s: float | None = 130.0,
    span: tuple[float, float] = (100.0, 160.0),
) -> HighlightCandidate:
    j = AIJudgement(
        provider=PROVIDER,
        is_highlight=True,
        category=HighlightCategory.CINEMATIC if "story" in formats else HighlightCategory.ACTION,
        quality=7,
        standalone=True,
        what_happens="the exchange plays out",
        reason="it holds a viewer",
        title="The Quiet Answer",
        hook="the line",
        confidence=0.9,
        formats=formats,
        intensity=intensity,
        tags=tags,
        dialogue_matters=dialogue,
        payoff_s=payoff_s,
    )
    return HighlightCandidate(
        project_id="p",
        asset_id="a",
        range=TimeRange(*span),
        peak_s=130.0,
        signal_score=0.99,
        peak_score=1.0,
        drivers=drivers,
        judgement=j,
        id="m1",
    )


def test_talky_means_the_judge_said_the_dialogue_is_the_point() -> None:
    assert is_talky(_moment(formats=("story",)))
    assert is_talky(_moment(dialogue=True))
    assert is_talky(_moment(drivers=("story scene",)))  # found from the dialogue itself
    assert not is_talky(_moment(formats=("combat",)))
    assert not is_talky(_moment(formats=("story",), intensity=7))  # chatter over a fight
    assert is_talky(_moment(formats=("story",), intensity=7, tags=("funny",)))


def test_moment_beat_returns_the_exchange_and_none_for_a_fight() -> None:
    lines = [
        TranscriptSegment(104.0, 110.0, "You knew this whole time and said nothing"),
        TranscriptSegment(112.0, 118.0, "I promised your mother I would tell you"),
        TranscriptSegment(126.0, 132.0, "Then you lied to me too"),
    ]
    talk = Transcript("en", 1.0, "test", 0, 300.0, lines)

    beat = moment_beat(_moment(formats=("story",)), talk)

    assert beat is not None
    assert beat.start_s == pytest.approx(103.2)  # opens on the line, 0.8 s early
    assert beat.end_s >= 132.0 + 2.0  # holds the reaction after the last line
    assert moment_beat(_moment(formats=("combat",)), talk) is None  # a fight is its own beat
    assert moment_beat(_moment(formats=("story",)), None) is None  # no transcript, no beat
