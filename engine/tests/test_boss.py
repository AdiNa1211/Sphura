"""Boss montages keep bosses only and build a paced entrance -> exchanges -> finisher cut."""

from __future__ import annotations

from itertools import pairwise

from sphura.domain.models import AIJudgement, HighlightCandidate, HighlightCategory, TimeRange
from sphura.pipeline.boss import _phase, choose_boss, plan_boss_moments
from sphura.pipeline.events import Kill, Parry
from sphura.pipeline.ranking import RankedHighlight

ASSET = "asset-1"
SOURCE = "src-1"


def judged(
    *,
    start: float,
    end: float,
    quality: int = 7,
    tags: tuple[str, ...] = ("boss/giant",),
    title: str = "Boss exchange",
    category: HighlightCategory = HighlightCategory.ACTION,
    names: tuple[str, ...] = (),
) -> RankedHighlight:
    j = AIJudgement(
        provider="test",
        is_highlight=True,
        category=category,
        quality=quality,
        standalone=True,
        what_happens="A clean exchange with the boss.",
        reason="Real combat skill.",
        title=title,
        hook="",
        confidence=0.8,
        tags=tags,
        names=names,
    )
    c = HighlightCandidate(
        project_id="proj",
        asset_id=ASSET,
        range=TimeRange(start, end),
        peak_s=(start + end) / 2,
        signal_score=0.8,
        peak_score=0.8,
        judgement=j,
        id=f"cand-{start}",
    )
    return RankedHighlight(rank=1, candidate=c, score=0.8, tier=None)


def sources(duration: float = 200.0) -> dict[str, dict[str, object]]:
    return {
        ASSET: {
            "source_id": SOURCE,
            "source_name": "Boss stream.mp4",
            "duration_s": duration,
        }
    }


def test_a_boss_bar_becomes_entrance_exchanges_and_finisher() -> None:
    kills = {ASSET: [Kill(60.0, 100.0)]}
    parries = {ASSET: [Parry(70.0 + i * 0.5) for i in range(8)]}
    ranked = [
        judged(
            start=70.0,
            end=82.0,
            quality=8,
            title="Perfect parry chain",
            names=("Daidara",),
        )
    ]

    moments = plan_boss_moments("proj", sources(), kills, parries, ranked)

    phases = {_phase(m) for m in moments}
    assert {"entrance", "mid", "finisher"} <= phases
    assert all("boss" in m.tags for m in moments)
    assert any("Daidara" in m.title for m in moments)
    # Setup and aftermath: the entrance starts before the bar and the finisher runs past it.
    entrance = next(m for m in moments if _phase(m) == "entrance")
    finisher = next(m for m in moments if _phase(m) == "finisher")
    assert entrance.start_s < 60.0
    assert finisher.end_s > 100.0


def test_cutscenes_regular_enemies_and_deaths_stay_out() -> None:
    ranked = [
        judged(start=10.0, end=20.0, quality=9, title="Regular duel", tags=("routine",)),
        judged(
            start=30.0,
            end=40.0,
            quality=9,
            title="A cutscene",
            tags=("cutscene/story",),
            category=HighlightCategory.CINEMATIC,
        ),
        judged(
            start=50.0,
            end=62.0,
            quality=8,
            title="Defeated by the boss",
            tags=("boss/giant", "player dies"),
        ),
        judged(start=80.0, end=95.0, quality=7, title="Armored giant", tags=("boss/giant",)),
        judged(
            start=100.0,
            end=110.0,
            quality=9,
            title="Freya's words after the fight",
            tags=("boss/giant", "finisher"),
        ),
        judged(
            start=120.0,
            end=130.0,
            quality=9,
            title="Heavy Strike on Armored Enemy",
            tags=("boss/giant", "finisher"),
            names=("E",),
        ),
    ]

    moments = plan_boss_moments("proj", sources(), {}, {}, ranked)

    assert moments
    assert all(m.start_s >= 80.0 and m.end_s <= 95.0 for m in moments)
    assert all("player dies" not in m.tags for m in moments)


def test_encounter_is_not_a_counter() -> None:
    ranked = [
        judged(
            start=10.0,
            end=20.0,
            quality=3,
            title="Heavy Strike on Armored Enemy",
            tags=("boss/giant", "routine"),
        ),
        judged(
            start=30.0,
            end=40.0,
            quality=3,
            title="Perfect dodge into a counter",
            tags=("boss/giant", "routine"),
        ),
    ]

    moments = plan_boss_moments("proj", sources(), {}, {}, ranked)

    assert [m.start_s for m in moments] == [30.0]


def test_choose_boss_opens_on_skill_and_ends_on_the_finisher() -> None:
    kills = {ASSET: [Kill(60.0, 100.0), Kill(140.0, 170.0)]}
    parries = {
        ASSET: [
            *[Parry(70.0 + i * 0.5) for i in range(6)],
            *[Parry(150.0 + i * 0.5) for i in range(6)],
        ]
    }
    moments = plan_boss_moments("proj", sources(), kills, parries, [])
    by_id = {m.id: m for m in moments}

    picks = choose_boss(moments, 60.0)
    chosen = [by_id[p.moment_id] for p in picks]

    assert chosen
    assert sum(p.end_s - p.start_s for p in picks) <= 61.0
    # A parry chain is the hook; the last fight's finisher is the payoff.
    assert _phase(chosen[0]) == "mid"
    assert _phase(chosen[-1]) == "finisher"
    # Both fights contribute their setup and their payoff.
    for fight in {next(t for t in m.tags if t.startswith("fight:")) for m in moments}:
        in_fight = [m for m in chosen if fight in m.tags]
        assert any(_phase(m) == "entrance" for m in in_fight)
        assert any(_phase(m) == "finisher" for m in in_fight)


def test_overlapping_moments_are_not_repeated() -> None:
    kills = {ASSET: [Kill(60.0, 100.0)]}
    ranked = [
        judged(start=60.0, end=78.0, quality=9, title="The duel"),
        judged(start=62.0, end=80.0, quality=9, title="The same duel again"),
    ]

    moments = plan_boss_moments("proj", sources(), kills, {}, ranked)

    spans = sorted((m.start_s, m.end_s) for m in moments)
    for (a1, b1), (a2, b2) in pairwise(spans):
        assert not (min(b1, b2) - max(a1, a2) > 0.45 * min(b1 - a1, b2 - a2))
