"""Compare v2 (plan 5.8/5.9 alignment): the ranking prompt now rewards a visible
payoff and reaction and counts story beats, matching judge v7's view of a moment.
The version keys the cache, so v1 comparisons are never reused under a new prompt."""

from __future__ import annotations

from sphura.pipeline.compare import COMPARE_VERSION, SYSTEM
from sphura.pipeline.manifest import stage_key


def test_the_prompt_ranks_payoffs_reactions_and_story_beats() -> None:
    assert COMPARE_VERSION == 2  # the prompt changed: bump the cache key with it
    assert "payoff" in SYSTEM and "reaction" in SYSTEM
    assert "Story beats" in SYSTEM


def test_the_version_keys_the_cache_so_v1_results_are_not_reused() -> None:
    spans = [(0.0, 10.0)]
    old = stage_key("compare", 1, "test/local", "fingerprint", spans)
    new = stage_key("compare", COMPARE_VERSION, "test/local", "fingerprint", spans)
    assert old != new
