"""Phase 2: ranking, dedupe and no padding.

One run should cut unique moments - one per story/boss arc, at most two per category
and per format - and stop at the quality floor instead of padding its way to `top`.
`rank()` still lists every moment (the Review Queue and existing clips read that list);
`shortlist()` is what decides which of them a run actually cuts.
"""

from __future__ import annotations

import pytest

from sphura.domain.models import (
    AIJudgement,
    EditingMode,
    HighlightCandidate,
    HighlightCategory,
    HighlightTier,
    TimeRange,
)
from sphura.pipeline.candidates import FINALE
from sphura.pipeline.ranking import (
    FLOOR,
    MAX_PER_CATEGORY,
    MAX_PER_FORMAT,
    RankedHighlight,
    assign_tiers,
    common_keys,
    is_duplicate,
    rank,
    score_components,
    short_score,
    shortlist,
    shortlist_explained,
)

PROVIDER = "test/local"


def judgement(**over: object) -> AIJudgement:
    base: dict[str, object] = {
        "provider": PROVIDER,
        "is_highlight": True,
        "category": HighlightCategory.ACTION,
        "quality": 8,
        "standalone": True,
        "what_happens": "the boss falls after a long fight",
        "reason": "the outcome is on screen",
        "title": "The Hateful Falls",
        "hook": "the wind-up",
        "confidence": 0.9,
        "payoff_seen": True,
        "payoff_s": 120.0,
    }
    base.update(over)
    return AIJudgement(**base)  # type: ignore[arg-type]


def moment(
    peak: float,
    verdict: AIJudgement | None = None,
    *,
    title: str = "The Hateful Falls",
    category: HighlightCategory | None = HighlightCategory.ACTION,
    formats: tuple[str, ...] = (),
    names: tuple[str, ...] = (),
    tags: tuple[str, ...] = (),
    quality: int = 8,
    payoff: bool = True,
    drivers: tuple[str, ...] = (),
    span: tuple[float, float] | None = None,
    what: str | None = None,
    cid: str | None = None,
) -> HighlightCandidate:
    if verdict is None:
        verdict = judgement(
            title=title,
            category=category,
            formats=formats,
            names=names,
            tags=tags,
            quality=quality,
            payoff_seen=payoff,
            what_happens=what if what is not None else f"{title} plays out",
        )
    lo, hi = span or (peak - 30.0, peak + 30.0)
    return HighlightCandidate(
        project_id="p",
        asset_id="a",
        range=TimeRange(lo, hi),
        peak_s=peak,
        signal_score=0.99,
        peak_score=1.0,
        drivers=drivers,
        judgement=verdict,
        id=cid or f"c{peak:g}",
    )


def listed(
    c: HighlightCandidate,
    score: float,
    tier: HighlightTier | None = HighlightTier.STRONG,
    n: int = 1,
) -> RankedHighlight:
    return RankedHighlight(rank=n, candidate=c, score=score, tier=tier)


def ids(picked: list[RankedHighlight]) -> list[str]:
    return [r.candidate.id for r in picked]


# --- hard dedupe: one moment per arc -------------------------------------------


def test_a_boss_bar_within_the_arc_gap_is_one_short() -> None:
    bar = ("PENG MENG THE AXEMASTER",)
    a = moment(1088, title="The Axemaster Strikes", names=bar)
    b = moment(1268, title="Four Fierce Axes Fly", names=bar)
    common = common_keys([a, b])
    assert is_duplicate(a, b, common)
    assert ids(shortlist([listed(a, 0.8), listed(b, 0.7)], top=4)) == [a.id]


def test_the_same_boss_minutes_later_is_a_different_short() -> None:
    bar = ("PENG MENG THE AXEMASTER",)
    a = moment(1000, title="The Axemaster Strikes", names=bar)
    b = moment(1700, title="Four Fierce Axes Fly", names=bar)
    assert not is_duplicate(a, b, common_keys([a, b]))
    assert len(shortlist([listed(a, 0.8), listed(b, 0.7)], top=4)) == 2


def test_a_named_antagonist_in_both_titles_links_them() -> None:
    thor = [moment(3537, title="Taking Down THOR", cid="thor1")]
    thor += [moment(3680, title="Facing the Power of THOR", cid="thor2")]
    others = [
        moment(100, title="A Dramatic Cinematic Shift", cid="o1"),
        moment(900, title="Snowy Forest Skirmish", cid="o2"),
        moment(1600, title="The Blood Debt is Paid", cid="o3"),
        moment(2400, title="Surviving a Bear Attack in the Snow", cid="o4"),
    ]
    common = common_keys(thor + others)
    assert "thor" not in common  # 2 of 6 titles: an arc, not the video's subject
    assert is_duplicate(thor[0], thor[1], common)


def test_a_name_the_video_keeps_mentioning_is_not_an_arc() -> None:
    moments = [
        moment(1000, title="Kratos and the Ghostly Sword", cid="k1"),
        moment(1400, title="Kratos Fighting a Massive Raider", cid="k2"),
        moment(2200, title="The Crest of Fjoturlund", cid="k3"),
        moment(3000, title="Finding the Split Key", cid="k4"),
        moment(3800, title="A Sudden Magical Strike", cid="k5"),
    ]
    common = common_keys(moments)
    assert "kratos" in common  # named in 2 of 5 titles: who the video is about
    assert is_duplicate(moments[0], moments[1], set())  # without the guard it would merge
    assert not is_duplicate(moments[0], moments[1], common)


def test_character_names_in_the_hud_do_not_link_different_scenes() -> None:
    # Both moments show Freya and Mimir; they are still two different story beats.
    a = moment(3793, title="The Crest of Fjoturlund", names=("Freya", "Mimir"))
    b = moment(4168, title="Finding the Split Key", names=("Freya", "Mimir"))
    assert not is_duplicate(a, b, common_keys([a, b]))


def test_near_identical_generic_titles_are_one_short() -> None:
    a = moment(3588, title="Taking Down the Armored Giant", cid="g1")
    b = moment(3640, title="Taking Down the Armored Giant", cid="g2")
    assert is_duplicate(a, b, common_keys([a, b]))


def test_two_named_bosses_with_the_same_generic_title_are_two_shorts() -> None:
    a = moment(3222, title="Taking Down the Armored Giant", names=("HYPERION_MEMORY",))
    b = moment(3553, title="Taking Down the Armored Giant", names=("HORDEBREAKER",))
    assert not is_duplicate(a, b, common_keys([a, b]))


def test_identical_titles_minutes_apart_stay_separate() -> None:
    a = moment(1000, title="Taking Down the Armored Giant", cid="far1")
    b = moment(1700, title="Taking Down the Armored Giant", cid="far2")
    assert not is_duplicate(a, b, common_keys([a, b]))  # the arc gap is a real boundary


def test_overlapping_windows_are_the_same_moment() -> None:
    a = moment(100, span=(100.0, 160.0), title="Snowy Combat", cid="w1")
    b = moment(130, span=(120.0, 180.0), title="A Tense Confrontation", cid="w2")
    assert is_duplicate(a, b, common_keys([a, b]))


def test_windows_that_only_touch_are_two_moments() -> None:
    a = moment(100, span=(70.0, 130.0), title="Snowy Combat", cid="t1")
    b = moment(160, span=(130.0, 190.0), title="A Tense Confrontation", cid="t2")
    assert not is_duplicate(a, b, common_keys([a, b]))


# --- caps, floor and `top` as a maximum ----------------------------------------


def test_category_cap_allows_at_most_two_of_a_kind() -> None:
    fights = [
        moment(p, title=f"Fight {i}", cid=f"f{i}") for i, p in enumerate((100, 2000, 4000, 6000), 1)
    ]
    quiet = moment(8000, title="A Quiet Revelation", category=HighlightCategory.CINEMATIC)
    picked = shortlist([listed(c, 0.8) for c in [*fights, quiet]], top=10)
    cats = [r.candidate.judgement.category for r in picked if r.candidate.judgement]
    assert cats.count(HighlightCategory.ACTION) == MAX_PER_CATEGORY
    assert cats.count(HighlightCategory.CINEMATIC) == 1
    assert len(picked) == 3


def test_format_cap_allows_at_most_two_of_a_kind() -> None:
    clashes = [
        moment(p, title=f"Clash {i}", category=None, formats=("combat",), cid=f"k{i}")
        for i, p in enumerate((100, 2000, 4000), 1)
    ]
    lore = moment(
        6000, title="The Truth Comes Out", category=None, formats=("story", "lore"), cid="lore"
    )
    picked = shortlist([listed(c, 0.8) for c in [*clashes, lore]], top=10)
    combat = sum(
        1
        for r in picked
        if r.candidate.judgement and "combat" in r.candidate.judgement.formats
    )
    assert combat == MAX_PER_FORMAT
    assert len(picked) == 3  # the lore beat is not combat: it still makes the run


def test_selection_stops_at_the_floor_instead_of_padding() -> None:
    scores = [0.80, 0.70, 0.60, 0.50, 0.90]
    moments = [
        moment(p, title=f"Scene {i}", category=None, cid=f"s{i}")
        for i, p in enumerate((100, 2000, 4000, 6000, 8000))
    ]
    picked = shortlist([listed(c, s) for c, s in zip(moments, scores, strict=True)], top=4)
    assert [r.score for r in picked] == [0.80, 0.70, 0.60]  # stops: 0.90 is never reached
    assert len(picked) < 4  # fewer than `top`, not padded up to it


def test_top_is_a_maximum_not_a_target() -> None:
    moments = [
        moment(p, title=f"Scene {i}", category=None, cid=f"m{i}")
        for i, p in enumerate((100, 2000, 4000, 6000, 8000))
    ]
    assert len(shortlist([listed(c, 0.9) for c in moments], top=2)) == 2


def test_a_pool_below_the_floor_yields_nothing() -> None:
    weak = [
        moment(p, title="Snowy Forest Combat Encounter", quality=3, payoff=False, cid=f"w{p}")
        for p in (100, 2000, 4000)
    ]
    scores = [short_score(c, EditingMode.AUTO) for c in weak]
    assert all(s < FLOOR for s in scores)
    picked = shortlist([listed(c, s) for c, s in zip(weak, scores, strict=True)], top=4)
    assert picked == []


def test_unjudged_moments_are_not_stopped_by_a_floor_they_cannot_meet() -> None:
    # Nothing judged at all: the signal alone still has to be able to make a list.
    raw = [
        HighlightCandidate(
            project_id="p",
            asset_id="a",
            range=TimeRange(p - 30, p + 30),
            peak_s=p,
            signal_score=0.99,
            peak_score=1.0,
            id=f"raw{p}",
        )
        for p in (100, 2000, 4000)
    ]
    scores = [short_score(c, EditingMode.AUTO) for c in raw]
    assert all(s < FLOOR for s in scores)
    assert len(shortlist([listed(c, s) for c, s in zip(raw, scores, strict=True)], top=2)) == 2


def test_shortlist_takes_nothing_when_asked_for_zero() -> None:
    assert shortlist([listed(moment(1000), 0.9)], top=0) == []


def test_shortlist_never_edits_the_list_it_was_given() -> None:
    a = moment(1000, title="Taking Down the Armored Giant", cid="a")
    b = moment(1200, title="Taking Down the Armored Giant", cid="b")
    ranked = [listed(a, 0.9), listed(b, 0.8)]
    before = list(ranked)
    picked = shortlist(ranked, top=4)
    assert ids(picked) == ["a"]  # the twin is filtered out...
    assert ranked == before  # ...without touching the caller's list


# --- the ranking itself ---------------------------------------------------------


def test_rank_keeps_every_moment_in_the_list() -> None:
    twin_a = moment(3588, title="Taking Down the Armored Giant", cid="a")
    twin_b = moment(3640, title="Taking Down the Armored Giant", cid="b")
    other = moment(900, title="A Quiet Revelation", category=HighlightCategory.CINEMATIC, cid="c")
    listed_all = rank([twin_a, twin_b, other], EditingMode.AUTO)
    assert {r.candidate.id for r in listed_all} == {"a", "b", "c"}  # the list is never cut...
    assert len(shortlist(listed_all, top=4)) == 2  # ...one run is


def test_a_twin_is_pushed_below_a_distinct_moment() -> None:
    twin_a = moment(3588, title="Taking Down the Armored Giant", cid="a")
    twin_b = moment(3640, title="Taking Down the Armored Giant", cid="b")
    distinct = moment(
        900, title="A Quiet Revelation", category=HighlightCategory.CINEMATIC, quality=7, cid="c"
    )
    order = ids(rank([twin_a, twin_b, distinct], EditingMode.AUTO))
    assert order.index("c") < order.index("b")


def test_the_first_story_beat_gets_the_freshness_bonus() -> None:
    fight = moment(
        3000,
        title="Snowy Combat Showdown",
        category=HighlightCategory.ACTION,
        formats=("combat",),
        cid="fight",
    )
    story = moment(
        1000,
        title="The Crest of Fjoturlund",
        category=HighlightCategory.CINEMATIC,
        formats=("story", "lore"),
        cid="story",
    )
    order = ids(rank([fight, story], EditingMode.AUTO))  # the fight leads the pool...
    assert order[0] == "story"  # ...the quiet beat still leads the run


# --- tiers: absolute first, relative second ------------------------------------


def test_no_forced_top_when_nothing_clears_the_bar() -> None:
    weak = [
        moment(p, title="Snowy Forest Combat Encounter", quality=5, payoff=False, cid=f"q{p}")
        for p in (100, 2000, 4000, 6000, 8000)
    ]
    assert set(assign_tiers(weak).values()) == {HighlightTier.MAYBE}


def test_top_needs_a_payoff_or_a_real_emotion() -> None:
    c = moment(1000, quality=8, payoff=False, cid="silent")
    assert assign_tiers([c])[c.id] is HighlightTier.STRONG  # good, just not elite


def test_a_small_pool_still_yields_two_posts() -> None:
    a = moment(1000, quality=7, payoff=False, cid="a")
    b = moment(3000, quality=7, payoff=False, cid="b")
    assert set(assign_tiers([a, b]).values()) == {HighlightTier.STRONG}
    assert len(shortlist(rank([a, b], EditingMode.AUTO), top=4)) == 2


def test_only_a_share_of_a_big_pool_can_be_elite() -> None:
    many = [
        moment(1000 + i * 800, title=f"Boss Fall {i}", quality=8, payoff=True, cid=f"b{i}")
        for i in range(20)
    ]
    tiers = list(assign_tiers(many).values())
    assert tiers.count(HighlightTier.TOP) == 3  # 15% of 20
    assert tiers.count(HighlightTier.STRONG) == 5  # 25% of 20
    assert tiers.count(HighlightTier.MAYBE) == 12


def test_a_moment_the_judge_called_routine_is_never_recommended() -> None:
    c = moment(1000, tags=("routine",), cid="grind")
    assert assign_tiers([c])[c.id] is HighlightTier.MAYBE


# --- plan 5.6 amendment: the story/funny/rare STRONG exception --------------------
# Judge v7's fact-based rubric scores quiet story beats 5; without the exception every
# story moment would sit in MAYBE and no run would cut one. Ranking-time only.


def test_a_story_beat_clears_strong_below_the_quality_bar() -> None:
    c = moment(
        1000,
        judgement(quality=5, entertainment=8, formats=("story",)),
        cid="story5",
    )
    assert assign_tiers([c])[c.id] is HighlightTier.STRONG


def test_the_story_exception_still_needs_real_entertainment() -> None:
    c = moment(
        1000,
        judgement(quality=5, entertainment=6, formats=("story",)),
        cid="flat-story",
    )
    assert assign_tiers([c])[c.id] is HighlightTier.MAYBE


def test_an_ordinary_fight_at_quality_five_stays_maybe() -> None:
    c = moment(
        1000,
        judgement(quality=5, entertainment=8, formats=("combat",)),
        cid="fight5",
    )
    assert assign_tiers([c])[c.id] is HighlightTier.MAYBE


def test_a_funny_tag_can_carry_a_low_quality_moment() -> None:
    c = moment(
        1000,
        judgement(quality=5, entertainment=7, tags=("funny",)),
        cid="funny5",
    )
    assert assign_tiers([c])[c.id] is HighlightTier.STRONG


# --- the score itself -----------------------------------------------------------


def test_short_score_penalises_a_generic_title() -> None:
    generic = moment(1000, title="Taking Down the Armored Giant", cid="gen")
    specific = moment(3000, title="The Hateful Falls", cid="spec")
    assert short_score(generic, EditingMode.AUTO) == pytest.approx(
        short_score(specific, EditingMode.AUTO) - 0.06
    )


def test_a_title_that_names_the_fight_escapes_the_generic_penalty() -> None:
    named = moment(1000, title="Taking Down THOR", cid="named")
    plain = moment(3000, title="The Hateful Falls", cid="plain")
    assert short_score(named, EditingMode.AUTO) == pytest.approx(
        short_score(plain, EditingMode.AUTO)
    )


def test_a_payoff_is_worth_more_than_a_louder_one_without() -> None:
    with_payoff = moment(1000, payoff=True, cid="pay")
    without = moment(3000, payoff=False, cid="nopay")
    assert short_score(with_payoff, EditingMode.AUTO) == pytest.approx(
        short_score(without, EditingMode.AUTO) + 0.06 * 2 / 3
    )


def test_a_moment_the_judge_rejected_is_never_a_default_pick() -> None:
    rejected = moment(1000, verdict=judgement(is_highlight=False), cid="rej")
    accepted = moment(3000, cid="acc")
    assert short_score(rejected, EditingMode.AUTO) == pytest.approx(
        0.5 * short_score(accepted, EditingMode.AUTO)
    )


def test_mode_bonus_still_applies() -> None:
    c = moment(1000, category=HighlightCategory.FUNNY, cid="funny")
    assert short_score(c, EditingMode.FUNNY) == pytest.approx(
        short_score(c, EditingMode.AUTO) + 0.2
    )


def test_signal_only_moments_sit_below_the_floor() -> None:
    raw = HighlightCandidate(
        project_id="p",
        asset_id="a",
        range=TimeRange(70, 130),
        peak_s=100,
        signal_score=0.99,
        peak_score=1.0,
        id="raw",
    )
    assert short_score(raw, EditingMode.AUTO) < FLOOR


# --- finale: a bonus, never an override -----------------------------------------


def test_a_finale_is_only_a_bonus() -> None:
    plain = moment(1000, cid="plain")
    finale = moment(3000, drivers=(FINALE,), cid="finale")
    assert short_score(finale, EditingMode.AUTO) == pytest.approx(
        short_score(plain, EditingMode.AUTO) + 0.05
    )


def test_a_finale_does_not_override_a_duplicate() -> None:
    keeper = moment(1000, title="Taking Down THOR", quality=8, cid="keeper")
    twin = moment(1200, title="Taking Down THOR", quality=6, drivers=(FINALE,), cid="twin")
    picked = shortlist([listed(keeper, 0.9), listed(twin, 0.8)], top=4)
    assert ids(picked) == ["keeper"]


def test_a_finale_below_the_floor_is_not_posted() -> None:
    weak = moment(
        1000,
        title="Snowy Forest Combat Encounter",
        quality=3,
        payoff=False,
        drivers=(FINALE,),
        cid="weakfinale",
    )
    score = short_score(weak, EditingMode.AUTO)
    assert score < FLOOR
    assert shortlist([listed(weak, score)], top=4) == []


# --- plan 5.8: game profiles as small defaults -----------------------------------
# detect_game(project.name) reaches rank() as `game`; "" keeps neutral scores, and no
# shift is ever big enough to block a moment on its own.


def test_a_game_gives_its_own_formats_a_small_bonus() -> None:
    story = moment(1000, formats=("story",), cid="story")
    neutral = short_score(story, EditingMode.AUTO)
    assert short_score(story, EditingMode.AUTO, game="gow") == pytest.approx(neutral + 0.03)
    assert short_score(story, EditingMode.AUTO, game="pbz") == pytest.approx(neutral + 0.005)
    assert short_score(story, EditingMode.AUTO, game="sekiro") == neutral  # no profile


def test_gow_and_pbz_take_more_off_a_generic_armored_giant_title() -> None:
    generic = moment(1000, title="Taking Down the Armored Giant", cid="gen")
    neutral = short_score(generic, EditingMode.AUTO)
    assert short_score(generic, EditingMode.AUTO, game="gow") == pytest.approx(neutral - 0.03)
    assert short_score(generic, EditingMode.AUTO, game="pbz") == pytest.approx(neutral - 0.03)
    named = moment(3000, title="Taking Down THOR", cid="named")
    assert short_score(named, EditingMode.AUTO, game="gow") == pytest.approx(
        short_score(named, EditingMode.AUTO)
    )  # a specific title has nothing extra to lose


def test_gow_gives_a_little_back_for_emotion() -> None:
    flat = moment(1000, verdict=judgement(emotion=0), cid="flat")
    moved = moment(3000, verdict=judgement(emotion=10), cid="moved")
    assert short_score(moved, EditingMode.AUTO, game="gow") - short_score(
        flat, EditingMode.AUTO, game="gow"
    ) == pytest.approx(0.03)
    assert short_score(moved, EditingMode.AUTO) == pytest.approx(
        short_score(flat, EditingMode.AUTO)
    )  # neutral scoring ignores emotion


def test_pbz_finishers_need_a_payoff_and_a_reaction() -> None:
    seen = moment(1000, drivers=(FINALE,), verdict=judgement(reaction_seen=True), cid="seen")
    missed = moment(3000, drivers=(FINALE,), verdict=judgement(reaction_seen=False), cid="miss")
    assert short_score(seen, EditingMode.AUTO) == pytest.approx(
        short_score(missed, EditingMode.AUTO)
    )
    # Phantom Blade keeps the +0.05 bonus only with payoff + reaction, and takes 0.08 back
    assert short_score(seen, EditingMode.AUTO, game="pbz") - short_score(
        missed, EditingMode.AUTO, game="pbz"
    ) == pytest.approx(0.13)
    tagged = moment(
        5000,
        verdict=judgement(tags=("finisher",), reaction_seen=False),
        cid="tagged",
    )
    assert short_score(tagged, EditingMode.AUTO, game="pbz") == pytest.approx(
        short_score(tagged, EditingMode.AUTO) - 0.08
    )


def test_the_game_flows_through_rank() -> None:
    fight = moment(3000, quality=9, title="Final Blow to the Armored Giant", cid="fight")
    story = moment(1000, verdict=judgement(quality=8, emotion=10, formats=("story",)), cid="story")
    assert ids(rank([story, fight], EditingMode.AUTO)) == ["fight", "story"]  # quality wins
    assert ids(rank([story, fight], EditingMode.AUTO, game="gow")) == ["story", "fight"]


def test_the_game_scores_reach_the_tier_gates() -> None:
    # quality 6 / entertainment 6 / dark visuals: 0.533, just under the floor...
    c = moment(
        1000,
        verdict=judgement(quality=6, entertainment=6, visual="dark", formats=("story",)),
        cid="dim-story",
    )
    c.signal_score = 0.9  # no signal boost either
    assert assign_tiers([c])[c.id] is HighlightTier.MAYBE
    # ...and GoW's story bias carries it over the floor into STRONG
    assert assign_tiers([c], game="gow")[c.id] is HighlightTier.STRONG


# --- plan 5.9: every rule explains itself ----------------------------------------


def test_the_score_is_the_sum_of_its_stated_terms() -> None:
    rich = moment(
        1000,
        drivers=(FINALE,),
        verdict=judgement(
            title="Taking Down the Armored Giant",
            quality=8,
            payoff_seen=True,
            emotion=10,
            tags=("routine",),
            visual="dark",
            context_needed=3,
            formats=("story",),
        ),
        cid="rich",
    )
    parts = score_components(rich, EditingMode.AUTO, game="gow")
    assert sum(parts.values()) == pytest.approx(short_score(rich, EditingMode.AUTO, game="gow"))
    assert parts["routine"] == -0.10 and parts["generic title"] == -0.06
    assert parts["context"] < 0 and parts["visuals"] < 0 and parts["game"] > 0
    rejected = moment(3000, verdict=judgement(is_highlight=False), cid="no")
    no_parts = score_components(rejected, EditingMode.AUTO)
    assert no_parts["judge rejected"] < 0  # says the whole score halved, by how much
    assert sum(no_parts.values()) == pytest.approx(short_score(rejected, EditingMode.AUTO))


def test_a_duplicate_names_the_moment_it_echoes() -> None:
    first = listed(moment(1000, cid="a"), 0.7)
    twin = listed(moment(1030, title="Thor Falls Again", cid="b"), 0.6)
    picked, reasons = shortlist_explained([first, twin], top=4)
    assert ids(picked) == ["a"]
    assert reasons["b"] == "same arc as 'The Hateful Falls'"
    assert reasons["a"].startswith("STRONG 0.70")  # the chosen ones say tier and score


def test_a_capped_moment_says_the_run_is_full_of_its_kind() -> None:
    three = [
        listed(
            moment(1000 + 1000 * n, title=title, cid=f"boss{n}"), 0.9 - 0.05 * n
        )
        for n, title in enumerate(("Norn's Prophecy", "Thor's Arrival", "Freya's Bargain"))
    ]
    picked, reasons = shortlist_explained(three, top=4)
    assert ids(picked) == ["boss0", "boss1"]
    assert reasons["boss2"] == "run cap of 2: already has two 'action' moments"


def test_the_floor_stops_the_run_and_says_so() -> None:
    strong = listed(moment(1000, cid="a"), 0.9)
    weak = listed(moment(1000.0 + 1000, title="Weak Fight", cid="b"), 0.4)  # below FLOOR
    after = listed(moment(3000, title="Later Fight", cid="c"), 0.8)
    picked, reasons = shortlist_explained([strong, weak, after], top=4)
    assert ids(picked) == ["a"]
    assert f"{FLOOR:.2f}" in reasons["c"] and "quality floor" in reasons["c"]  # never visited
    assert "quality floor" in reasons["b"]  # the one that stopped it, in its own words


def test_a_full_run_says_so_and_top_zero_says_so() -> None:
    rows = [
        listed(moment(1000 + 1000 * n, title=f"Fight {n}", cid=f"f{n}"), 0.9 - 0.05 * n)
        for n in range(3)
    ]
    picked, reasons = shortlist_explained(rows, top=2)
    assert ids(picked) == ["f0", "f1"]
    assert reasons["f2"] == "the run already has its 2 moments"
    picked0, reasons0 = shortlist_explained(rows, top=0)
    assert picked0 == [] and set(reasons0.values()) == {"not asked for (top=0)"}


# --- plan section 10: SPHURA_SELECTION_V2 switches the read-time rules off --------


def test_the_flag_defaults_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from sphura.config import selection_v2

    monkeypatch.delenv("SPHURA_SELECTION_V2", raising=False)
    monkeypatch.delenv("SPHURI_SELECTION_V2", raising=False)
    monkeypatch.delenv("CLIPFORGE_SELECTION_V2", raising=False)
    assert selection_v2() is True
    monkeypatch.setenv("SPHURA_SELECTION_V2", "0")
    assert selection_v2() is False
    monkeypatch.setenv("SPHURA_SELECTION_V2", "yes")
    assert selection_v2() is True


def test_the_flag_turns_off_the_story_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    story5 = moment(
        1000, verdict=judgement(quality=5, entertainment=7, formats=("story",)), cid="story5"
    )
    assert assign_tiers([story5])[story5.id] is HighlightTier.STRONG  # amended rule (5.6)
    monkeypatch.setenv("SPHURA_SELECTION_V2", "0")
    assert assign_tiers([story5])[story5.id] is HighlightTier.MAYBE  # pre-plan hard bar


def test_the_flag_turns_off_the_game_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    fight = moment(3000, quality=9, title="Final Blow to the Armored Giant", cid="fight")
    story = moment(1000, verdict=judgement(quality=8, emotion=10, formats=("story",)), cid="story")
    assert ids(rank([story, fight], EditingMode.AUTO, game="gow")) == ["story", "fight"]
    monkeypatch.setenv("SPHURA_SELECTION_V2", "0")
    assert ids(rank([story, fight], EditingMode.AUTO, game="gow")) == ["fight", "story"]


def test_the_flag_returns_the_old_rank_order_shortlist(monkeypatch: pytest.MonkeyPatch) -> None:
    strong = listed(moment(1000, cid="a"), 0.9)
    twin = listed(moment(1030, title="Thor Falls Again", cid="b"), 0.6)
    weak = listed(moment(3000, title="Weak Fight", cid="c"), 0.4)  # below the floor
    picked, _reasons = shortlist_explained([strong, twin, weak], top=4)
    assert ids(picked) == ["a"]  # v2: one arc, floor stops the run
    monkeypatch.setenv("SPHURA_SELECTION_V2", "0")
    picked1, reasons1 = shortlist_explained([strong, twin, weak], top=4)
    assert ids(picked1) == ["a", "b", "c"]  # v1: rank order, nothing dropped
    assert set(reasons1.values()) == {"selected (SPHURA_SELECTION_V2=0: rank order only)"}
