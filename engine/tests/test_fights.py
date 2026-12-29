"""Fights come from the fight HUD, so cutscenes, menus and fades cannot become highlights, and a
fight is selected whole: its start, its best exchange and its payoff."""

from __future__ import annotations

import random
from types import SimpleNamespace
from typing import Any

import numpy as np

from sphura.application.events import EventService
from sphura.pipeline import concepts, encounters, story
from sphura.pipeline.encounters import Fight
from sphura.pipeline.events import Death, Kill, Parry

H, W = 320, 180
HUD_ROWS, HUD_COLS = slice(150, 158), slice(40, 140)  # a boss bar low in the game picture


def frame(kind: str, k: int) -> np.ndarray[Any, Any]:
    """One synthetic 180x320 frame: combat has the HUD bar, the rest does not."""
    f = np.full((H, W, 3), 25, np.uint8)
    x = (k * 7) % 120  # something always moves, as in a cutscene
    f[60:100, x : x + 30] = 200
    if kind == "combat":
        f[HUD_ROWS, HUD_COLS] = 230
    if kind == "black":
        f[:] = 0
    return f


def edges_of(kinds: list[str]) -> np.ndarray[Any, Any]:
    return encounters.edge_maps(np.stack([frame(k, i) for i, k in enumerate(kinds)]), True)


def test_hud_is_learned_from_combat_and_ignores_cutscenes() -> None:
    mask = encounters.learn(edges_of(["combat"] * 20), edges_of(["cutscene"] * 20))
    assert mask is not None
    ev = edges_of(["cutscene"] * 40 + ["combat"] * 60 + ["black"] * 20 + ["cutscene"] * 20)
    fights = encounters.find(1000.0, encounters.presence(ev, mask), 1.0)
    assert len(fights) == 1
    assert abs(fights[0].start_s - (1000 + 40 / encounters.FPS)) < 1.0
    assert abs(fights[0].end_s - (1000 + 100 / encounters.FPS)) < 1.0


def test_menu_black_and_cutscene_never_make_a_fight() -> None:
    mask = encounters.learn(edges_of(["combat"] * 20), edges_of(["cutscene"] * 20))
    assert mask is not None
    quiet = edges_of(["cutscene"] * 80 + ["black"] * 40)
    assert encounters.find(0.0, encounters.presence(quiet, mask), 1.0) == []


def test_hud_blink_does_not_split_a_fight() -> None:
    mask = encounters.learn(edges_of(["combat"] * 20), None)
    assert mask is not None
    ev = edges_of(["combat"] * 40 + ["cutscene"] * 6 + ["combat"] * 40)
    assert len(encounters.find(0.0, encounters.presence(ev, mask), 1.0)) == 1


class Decoder:
    """Serves synthetic frames for a stream: combat from t=100 to t=140, a cutscene before."""

    def iter_proxy_frames(self, uri: str, a: float, dur: float, fps: float, w: int, h: int,
                          batch: int) -> Any:  # fmt: skip
        n = int(dur * fps)
        for lo in range(0, n, batch):
            ks = range(lo, min(n, lo + batch))
            kinds = ["combat" if 100 <= a + k / fps < 140 else "cutscene" for k in ks]
            rgb = np.stack([frame(kind, k) for kind, k in zip(kinds, ks, strict=True)])
            yield SimpleNamespace(rgb=rgb.tobytes())


def test_fight_scan_finds_the_fight_around_a_parry_chain() -> None:
    video = SimpleNamespace(width=1080, height=1920)
    asset = SimpleNamespace(
        source_uri="x", media_info=SimpleNamespace(duration_s=400.0, primary_video=video)
    )
    svc = EventService(SimpleNamespace(get=lambda _i: asset), None, Decoder(), None)  # type: ignore[arg-type]
    cine = SimpleNamespace(
        range=SimpleNamespace(start_s=10.0, end_s=60.0),
        judgement=SimpleNamespace(tags=("cutscene",), category=None),
    )
    fights = svc._fights_of("a", [110.0, 112.0, 114.0, 116.0, 120.0], [cine])  # type: ignore[arg-type]
    assert len(fights) == 1
    assert abs(fights[0].start_s - 100.0) < 1.0 and abs(fights[0].end_s - 140.0) < 1.0


# Case from a real Black Myth: Wukong stream: a long boss fight (2484-2536 s) ending on a
# defeat banner, a cutscene right after another fight, an intro cutscene with a gold "bar",
# a settings menu, a fade after the win and a walk to a bell that the judge liked.
FIGHTS = [Fight(2440.0, 2536.2), Fight(340.0, 373.5)]
BANNERS = [(2536.0, 2541.0)]
PARRIES = [Parry(t) for t in [2484, 2490, 2496, 2497, 2498, 2499, 2505, 2506, 2507, 2508, 2509,
                              2510, 2518, 2519, 2522, 2523, 2524, 2527]]  # fmt: skip


def moment(
    a: float, b: float, peak: float, q: int = 7, tags: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {"a": a, "b": b, "peak": peak, "category": "action", "tags": tags, "names": ["Boss"],
            "quality": q, "what": "combat"}  # fmt: skip


def build() -> story.Bible:
    live = np.ones(30000, bool)
    deaths = [Death(521.5, 528.1, 6.6, "reset"), Death(1717.4, 1726.2, 8.9, "reset"),
              Death(2550.9, 2556.0, 5.1, "reset")]  # fmt: skip
    kills = [Kill(587.2, 647.2), Kill(2440.0, 2536.2)]
    moments = [moment(368.5, 384.0, 377.5), moment(2617.5, 2639.0, 2626.5, 6),
               moment(1700.0, 1740.0, 1717.0, 7, ("player dies",)),
               moment(500.0, 540.0, 521.0, 7, ("player dies",)),
               moment(2540.0, 2560.0, 2550.0, 7, ("player dies",))]  # fmt: skip
    return story.build("a", 10000.0, True, "game", deaths, kills, PARRIES, moments, live=live,
                       fights=FIGHTS, banners=BANNERS)  # fmt: skip


def test_false_deaths_kills_and_moments_are_rejected() -> None:
    b = build()
    assert b.of("death") == []  # intro cutscene, settings menu, fade after a won fight
    assert [round(k.t_s) for k in b.of("kill")] == [2536]  # the gold bar in the cutscene is gone
    peaks = [x.t_s for x in b.of("moment", "boss")]
    assert 377.5 not in peaks  # the cutscene after a fight: the fight stands for it
    assert 2626.5 not in peaks  # walking to a bell: no fight, no parry, no death
    assert 1717.0 not in peaks


def test_fight_is_one_beat_that_pays_off_on_the_banner() -> None:
    b = build()
    guangzhi = next(x for x in b.of("fight") if x.a_s < 2500 < x.b_s)
    assert guangzhi.t_s == 2536.0
    assert guangzhi.a_s == 2440.0 and guangzhi.b_s > 2536.2
    assert guangzhi.note.endswith("won")
    assert b.of("parries") == []  # the 18 parries belong to the fight, not to a second beat


def test_whole_fight_starts_at_the_start_and_ends_on_the_victory() -> None:
    b = build()
    sp = concepts.fightstory(b, random.Random(0))
    assert sp is not None
    first, last = sp.shots[0], sp.shots[-1]
    assert first.a <= 2440.0 + 0.1 and first.a >= 2438.0
    assert last.a < 2536.0 < last.b  # the defeat is inside the last shot
    assert all(x.b <= y.a for x, y in zip(sp.shots, sp.shots[1:], strict=False))
    peak = sp.shots[1]
    assert sum(1 for p in PARRIES if peak.a <= p.t_s <= peak.b) >= 8  # the parry chain


def test_countdown_shot_for_a_fight_ends_just_after_the_payoff() -> None:
    x = story.Beat("fight", 2536.0, 2440.0, 2540.0, "Boss", 0.9, "18 parries, won")
    a, b = concepts._win(x, 3.5, 2.5)
    assert a < 2536.0 < b <= 2537.6


def test_without_fights_the_old_rules_still_apply() -> None:
    live = np.ones(30000, bool)
    deaths, kills = [Death(100.0, 105.0, 5.0, "screen")], [Kill(1.0, 50.0)]
    moments = [moment(300.0, 320.0, 310.0)]
    b = story.build("a", 10000.0, True, "game", deaths, kills, [], moments, live=live)
    assert len(b.of("death")) == 1 and len(b.of("kill")) == 1 and len(b.of("moment")) == 1


def test_fading_hud_keeps_the_fight_and_a_blip_after_the_collapse_does_not_extend_it() -> None:
    fps = encounters.FPS
    s = np.concatenate([np.full(int(30 * fps), 0.6), np.full(int(30 * fps), 0.2), np.zeros(40)])
    s[int(63 * fps)] = 0.5  # one stray frame after the HUD is gone
    (f,) = encounters.find(100.0, s, 0.6)
    assert 159.5 <= f.end_s <= 160.5
