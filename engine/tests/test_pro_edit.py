"""Creator-grade edit rules: tight openings and endings, word-group captions, hooks that fit
two lines, and accents sized to the hit."""

from __future__ import annotations

from sphura.domain.models import TextOverlay, TimeRange
from sphura.infrastructure.media.ffmpeg.ass import hook_size, overlays_ass
from sphura.pipeline.captions import caption_preset, even_words, word_chunks
from sphura.pipeline.effects import PUNCH_ZOOM, _accent_zoom
from sphura.pipeline.styles import HYPE_LEAD_MAX_S, tighten


def test_hype_lead_is_capped_before_the_key_hit() -> None:
    out = tighten([TimeRange(0, 60)], "hype", key=40.0, hook_s=None, payoff_s=None)
    assert out[0].start_s == 40.0 - HYPE_LEAD_MAX_S and out[-1].end_s == 60


def test_an_earlier_hook_instant_is_kept() -> None:
    out = tighten([TimeRange(0, 60)], "hype", key=40.0, hook_s=25.0, payoff_s=None)
    assert out[0].start_s == 24.4


def test_ending_stops_after_the_reaction_but_lets_a_line_finish() -> None:
    out = tighten([TimeRange(0, 60)], "hype", key=40.0, hook_s=None, payoff_s=42.0)
    assert abs(out[-1].end_s - 44.2) < 1e-6
    talk = tighten([TimeRange(0, 60)], "hype", 40.0, None, 42.0, speech=[(43.0, 45.5)])
    assert abs(talk[-1].end_s - 45.65) < 1e-6


def test_never_cuts_below_the_floor_or_the_key_hit() -> None:
    segs = [TimeRange(30, 45)]
    assert tighten(segs, "hype", 40.0, None, 41.0, min_s=14.0) == segs
    out = tighten([TimeRange(0, 60)], "hype", key=45.0, hook_s=None, payoff_s=40.0)
    assert out[-1].end_s >= 45.8


def test_cinematic_keeps_its_own_window() -> None:
    segs = [TimeRange(0, 60)]
    assert tighten(segs, "cinematic", 40.0, None, 42.0) == segs


def test_words_group_in_threes_and_break_on_punctuation_and_pauses() -> None:
    w = [("Father,", 0, 0.3), ("we", 0.35, 0.5), ("need", 0.5, 0.7), ("to", 0.7, 0.8),
         ("go", 0.8, 1.0), ("now", 2.0, 2.2)]  # fmt: skip
    assert [[x[0] for x in g] for g in word_chunks(w)] == [
        ["Father,"],
        ["we", "need", "to"],
        ["go"],
        ["now"],
    ]


def test_even_words_share_the_line_time() -> None:
    w = even_words("ab cd", 0.0, 2.0)
    assert w[0][1] == 0.0 and abs(w[-1][2] - 2.0) < 1e-9


def test_unchosen_caption_style_is_creator() -> None:
    assert caption_preset("bold_pop") == "creator"
    assert caption_preset("classic") == "classic"


def test_creator_captions_show_word_groups_with_the_spoken_word_lit() -> None:
    words = tuple((w, 1 + i * 0.4, 1.3 + i * 0.4) for i, w in enumerate(["we", "need", "to", "go"]))
    ass = overlays_ass([TextOverlay("Atreus|we need to go", 1, 3, "sub", words=words)],
                       1080, 1920, 0, "bold_pop")  # fmt: skip
    events = [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]
    assert len(events) == 2 and "ATREUS" not in ass
    assert "WE" in events[0] and "GO" in events[1] and r"\1c&H00D7FF&" in events[0]


def test_classic_captions_unchanged() -> None:
    ass = overlays_ass([TextOverlay("Atreus|we go", 1, 3, "sub")], 1080, 1920, 0, "classic")
    assert sum(ln.startswith("Dialogue:") for ln in ass.splitlines()) == 1 and "ATREUS" in ass


def test_long_hook_shrinks_to_fit_but_not_below_the_floor() -> None:
    assert hook_size("Short hook", 92, 1080) == 92
    long = hook_size("He brought chains to a sword fight and it actually worked", 92, 1080)
    assert round(92 * 0.7) <= long < 92


def test_accent_depth_follows_impact_strength() -> None:
    assert _accent_zoom(2.0) == 1.05
    assert _accent_zoom(10.0) == PUNCH_ZOOM


def test_boss_phase_across_scan_stretches_is_one_kill() -> None:
    from sphura.pipeline.events import Death, Kill, merge_kills

    # Onimusha Rasho-gan: phase 1's bar went at 11738, phase 2's came back 28 s later
    ks = [Kill(11680.5, 11738.0), Kill(11765.88, 11806.75)]
    assert merge_kills(ks, []) == [Kill(11680.5, 11806.75)]
    # A death in between: two separate attempts, two kills stay apart
    died = [Death(11745.0, 11752.0, 7.0)]
    assert len(merge_kills(ks, died)) == 2
    # Far apart: two different bosses
    assert len(merge_kills([Kill(0, 60), Kill(200, 260)], [])) == 2


def test_kill_lands_when_the_last_sliver_of_health_goes() -> None:
    import numpy as np

    from sphura.pipeline.events import FPS, detect_kills

    # 20 s full bar draining to a thin sliver (under the "showing" level), 6 s of sliver,
    # then empty: the kill is when the sliver goes, not when the bar first looks thin
    bar = np.concatenate([
        np.linspace(0.16, 0.03, int(20 * FPS)), np.full(int(6 * FPS), 0.012),
        np.zeros(int(10 * FPS)),
    ]).astype(np.float32)  # fmt: skip
    (k,) = detect_kills(0.0, bar, [])
    assert abs(k.end_s - 26.0) < 0.3


def test_cutscene_gold_off_the_bar_line_is_not_a_bar() -> None:
    import numpy as np

    from sphura.pipeline.events import FPS, detect_kills

    n_fight, n_cut = int(20 * FPS), int(10 * FPS)
    gap, tail = int(2 * FPS), int(10 * FPS)
    bar = np.concatenate(
        [np.linspace(0.16, 0.0, n_fight), np.zeros(gap), np.full(n_cut, 0.15), np.zeros(tail)]
    ).astype(np.float32)
    left = np.concatenate(
        [np.full(n_fight, 0.22), np.full(gap, -1.0), np.full(n_cut, 0.07), np.full(tail, -1.0)]
    ).astype(np.float32)
    (k,) = detect_kills(0.0, bar, [], left=left)
    assert k.end_s < 21.0  # the cutscene's gold isn't a second phase of the fight


def test_finale_jumps_to_the_judged_kill_in_the_cutscene() -> None:
    from types import SimpleNamespace

    from sphura.pipeline.events import Kill
    from sphura.pipeline.playbooks import finale_parts

    # Onimusha Rasho-gan: the bar empties at 11746, the boss dies in the cutscene at 11796.5
    c = SimpleNamespace(
        judgement=SimpleNamespace(
            payoff_seen=True,
            payoff_s=11796.5,
            tags=[],
            what_happens="A final clash, resulting in the enemy's defeat.",
        )
    )
    k = Kill(11680.5, 11746.1)
    parts = finale_parts(k, [], [c])  # type: ignore[list-item]
    assert len(parts) == 2
    assert parts[0].start_s < 11740 and parts[0].end_s > 11746.1 + 3  # last blows, bar to zero
    assert parts[1].start_s <= 11796.5 <= parts[1].end_s  # the kill in the cutscene
    assert finale_parts(k, [], [])[0].end_s == k.end_s + 7.0  # nothing judged: plain finale
