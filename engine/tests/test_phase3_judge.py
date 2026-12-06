"""Phase 3: judge prompt v7 - the retention layer.

Same model, same frames, better questions: entertainment, hook, context, payoff
strength and originality. Old stored verdicts must load with the plan's compat
defaults (no migration, no rejudge), new verdicts must round-trip, and the keep
gate must stop the "loud finisher = highlight" reflex while letting a quiet story
scene through on emotion.
"""

from __future__ import annotations

import json

from sphura.domain.models import AIJudgement, HighlightCandidate, HighlightCategory, TimeRange
from sphura.pipeline.candidates import CandidateWindow
from sphura.pipeline.judge import (
    PROMPT_VERSION,
    SCHEMA,
    SYSTEM,
    judgement_from_dict,
    judgement_to_dict,
    parse_judgement,
    rubric_quality,
)
from sphura.pipeline.stories import unfinished_fights

PROVIDER = "test/local"

V7_FIELDS = (
    "entertainment",
    "hook_strength",
    "context_needed",
    "payoff_strength",
    "reaction_seen",
    "originality",
)


def window(lo: float = 100.0, hi: float = 170.0) -> CandidateWindow:
    return CandidateWindow(
        start_s=lo,
        end_s=hi,
        peak_s=(lo + hi) / 2,
        peak_score=1.0,
        signal_score=0.9,
        drivers=(),
        transcript=[],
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


def stored(**over: object) -> dict[str, object]:
    """A judgement dict as it sits in the database before v7 (no retention keys)."""
    base: dict[str, object] = {
        "provider": PROVIDER,
        "is_highlight": True,
        "category": "action",
        "quality": 7,
        "standalone": True,
        "what_happens": "the boss falls",
        "reason": "the outcome is visible",
        "title": "The Hateful Falls",
        "hook": "the final strike",
        "confidence": 0.9,
        "payoff_seen": True,
        "payoff_s": 130.0,
        "emotion": 3,
        "intensity": 7,
        "tags": ["finisher"],
    }
    base.update(over)
    return base


# --- old JSON loads with the plan's compat defaults (plan 10) -------------------


def test_old_json_loads_without_the_new_fields() -> None:
    j = judgement_from_dict(stored())
    assert j.entertainment == 7  # entertainment = quality
    assert j.hook_strength == 1
    assert j.context_needed == 0
    assert j.payoff_strength == 2  # payoff_seen
    assert j.reaction_seen is False
    assert j.originality == 1


def test_old_json_without_a_payoff_defaults_payoff_strength_to_zero() -> None:
    j = judgement_from_dict(stored(payoff_seen=False, payoff_s=None))
    assert j.payoff_strength == 0


def test_old_json_keeps_every_existing_field() -> None:
    j = judgement_from_dict(stored())
    assert j.quality == 7 and j.title == "The Hateful Falls"
    assert j.payoff_seen is True and j.payoff_s == 130.0
    assert j.tags == ("finisher",)


# --- new JSON round-trips -------------------------------------------------------


def test_v7_json_round_trips() -> None:
    reply = model_text(
        category="cinematic",
        entertainment=8,
        hook_strength=2,
        context_needed=1,
        payoff_strength=3,
        reaction_seen=True,
        originality=2,
        payoff_seen=True,
        payoff_what="the prophecy is revealed",
        payoff_offset_s=40.0,
        emotion=8,
        dialogue_matters=True,
    )
    j = parse_judgement(reply, window(), PROVIDER)
    back = judgement_from_dict(judgement_to_dict(j))
    for field in V7_FIELDS:
        assert getattr(back, field) == getattr(j, field), field


def test_parse_reads_and_clamps_the_v7_answers() -> None:
    reply = model_text(
        entertainment=99,
        hook_strength=-1,
        context_needed=7,
        payoff_strength=2,
        reaction_seen=True,
        originality=2,
    )
    j = parse_judgement(reply, window(), PROVIDER)
    assert j.entertainment == 10
    assert j.hook_strength == 0
    assert j.context_needed == 3
    assert j.reaction_seen is True and j.originality == 2


def test_parse_falls_back_to_compat_defaults_when_the_model_skips_a_field() -> None:
    reply = model_text(payoff_seen=True, payoff_what="an enemy falls", payoff_offset_s=30.0)
    j = parse_judgement(reply, window(), PROVIDER)
    assert j.entertainment == j.quality  # the rubric's answer stands in
    assert j.hook_strength == 1 and j.context_needed == 0
    assert j.payoff_strength == 2 and j.originality == 1
    assert j.reaction_seen is False


# --- keep gate (plan 5.2) -------------------------------------------------------


def test_keep_gate_rejects_a_routine_finisher_with_no_payoff() -> None:
    reply = model_text(
        kill_or_finisher=True,
        boss_or_giant_enemy=True,
        routine_combat=True,
        outcome_clear=True,
        entertainment=4,
        payoff_seen=False,
    )
    j = parse_judgement(reply, window(), PROVIDER)
    assert j.is_highlight is False  # loud, but a cold viewer would scroll past


def test_keep_gate_accepts_a_strong_quiet_story_scene() -> None:
    reply = model_text(
        category="cinematic",
        cutscene_or_story=True,
        emotion=8,
        dialogue_matters=True,
        entertainment=5,
        payoff_seen=False,
    )
    j = parse_judgement(reply, window(), PROVIDER)
    assert j.is_highlight is True  # emotion 8 + dialogue carries it


def test_keep_gate_needs_a_payoff_or_a_real_reason_even_at_entertainment_six() -> None:
    bare = parse_judgement(model_text(entertainment=6), window(), PROVIDER)
    assert bare.is_highlight is False  # good, but nothing happens
    with_payoff = parse_judgement(
        model_text(
            entertainment=6,
            payoff_seen=True,
            payoff_what="the gate opens",
            payoff_offset_s=40.0,
        ),
        window(),
        PROVIDER,
    )
    assert with_payoff.is_highlight is True


def test_keep_gate_rejects_an_incomprehensible_moment() -> None:
    reply = model_text(
        entertainment=9,
        context_needed=3,
        payoff_seen=True,
        payoff_what="something falls",
        payoff_offset_s=30.0,
    )
    j = parse_judgement(reply, window(), PROVIDER)
    assert j.is_highlight is False  # a cold viewer cannot follow it


def test_keep_gate_still_rejects_non_highlights_and_low_confidence() -> None:
    assert parse_judgement(model_text(is_highlight=False), window(), PROVIDER).is_highlight is False
    low = parse_judgement(model_text(confidence=0.1), window(), PROVIDER)
    assert low.is_highlight is False


# --- rubric (plan 5.2 weights) --------------------------------------------------


def test_rubric_starts_at_four_and_never_leaves_the_scale() -> None:
    # start 4.0, but "outcome unclear" is -1.0: a bare answer is a weak moment
    assert rubric_quality({}) == 3.0
    assert rubric_quality({"menu_or_loading": "mostly"}) == 1.0
    assert rubric_quality({"outcome_clear": True}) == 4.5


def test_rubric_weights_match_the_plan() -> None:
    assert rubric_quality({"kill_or_finisher": True, "outcome_clear": True}) == 4.75 + 0.5
    assert rubric_quality({"routine_combat": True}) == 1.0  # 3.0 - 2.0, clamped
    assert rubric_quality({"rare_or_surprising": True, "outcome_clear": True}) == 5.5 + 0.5
    assert rubric_quality({"funny": True, "outcome_clear": True}) == 5.5 + 0.5
    assert rubric_quality({"visual": "dark", "outcome_clear": True}) == 4.0
    assert rubric_quality({"spectacle": "high", "outcome_clear": True}) == 5.5


def test_rubric_no_longer_inflates_a_routine_boss_finisher() -> None:
    finisher = {
        "kill_or_finisher": True,
        "boss_or_giant_enemy": True,
        "outcome_clear": True,
        "spectacle": "medium",
        "routine_combat": True,
    }
    assert rubric_quality(finisher) == 4.25  # the old rubric scored this 5.5


# --- prompt/schema snapshot -----------------------------------------------------


def test_prompt_version_is_seven() -> None:
    assert PROMPT_VERSION == 7


def test_schema_requires_the_six_retention_fields() -> None:
    for field in V7_FIELDS:
        assert field in SCHEMA["properties"], field
        assert field in SCHEMA["required"], field
    assert SCHEMA["properties"]["entertainment"]["maximum"] == 10
    assert SCHEMA["properties"]["hook_strength"]["maximum"] == 3
    assert SCHEMA["properties"]["originality"]["maximum"] == 3


def test_system_uses_the_retention_rubric() -> None:
    for phrase in (
        "programming a Shorts feed",
        "cold viewer who has never seen this game",
        "hook in the first 1.5 seconds",
        "entertainment 3-5 even when quality is 6-7",
        "quiet story scene can be entertainment 8+",
        "Use the full 1-10 range",
    ):
        assert phrase in SYSTEM, phrase


def test_system_teaches_each_new_field() -> None:
    for phrase in (
        "willingness to keep watching, not production value",
        "do not count the episode",
        "health bar is still up",
        "face/body/player reaction is visible",
        "40th identical armored-enemy finisher",
        'Never submit "Taking Down the Armored Giant"',
    ):
        assert phrase in SYSTEM, phrase


def test_system_keeps_the_grounding_rules() -> None:
    for phrase in (
        "Never invent",
        "on_screen_names",
        "machine-generated and may be mistranscribed",
        "be selective",
    ):
        assert phrase in SYSTEM, phrase


def test_judgement_carries_the_retention_view() -> None:
    j = AIJudgement(
        provider=PROVIDER,
        is_highlight=True,
        category=HighlightCategory.ACTION,
        quality=7,
        standalone=True,
        what_happens="x",
        reason="y",
        title="z",
        hook="h",
        confidence=0.9,
        entertainment=8,
        hook_strength=2,
        context_needed=0,
        payoff_strength=3,
        reaction_seen=True,
        originality=2,
    )
    assert (j.entertainment, j.hook_strength, j.context_needed) == (8, 2, 0)
    assert (j.payoff_strength, j.reaction_seen, j.originality) == (3, True, 2)


# --- the payoff invariant after post-processing ---------------------------------


def _boss_moment(lo: float, hi: float, *, payoff: bool) -> HighlightCandidate:
    j = AIJudgement(
        provider=PROVIDER,
        is_highlight=True,
        category=HighlightCategory.ACTION,
        quality=7,
        standalone=True,
        what_happens="the fight continues",
        reason="the bar is still up",
        title="Defeating the Axemaster",
        hook="the exchange",
        confidence=0.9,
        names=("PENG MENG THE AXEMASTER",),
        payoff_seen=payoff,
        payoff_s=hi - 5.0 if payoff else None,
        payoff_strength=2 if payoff else 0,
    )
    return HighlightCandidate(
        project_id="p",
        asset_id="a",
        range=TimeRange(lo, hi),
        peak_s=(lo + hi) / 2,
        signal_score=0.9,
        peak_score=1.0,
        judgement=j,
    )


def test_dropping_a_payoff_also_drops_its_strength() -> None:
    # The boss bar shows up again later: the first moment was not the fight's end.
    early, later = _boss_moment(100.0, 160.0, payoff=True), _boss_moment(500.0, 560.0, payoff=True)
    unfinished_fights([early, later])
    j = early.judgement
    assert j is not None
    assert j.payoff_seen is False and j.payoff_s is None
    assert j.payoff_strength == 0  # plan 10: 2 if payoff_seen else 0 - always consistent
    assert later.judgement is not None and later.judgement.payoff_seen is True
