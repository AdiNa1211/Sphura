"""Playbooks: Short ideas that keep working on gaming channels, found in a video's moments.
Each one is a rule over what the judge and the signals already know, plus a title style.
They produce ordinary plans (one continuous beat), so cutting, effects and the Shorts tab
treat them like any other plan."""

from __future__ import annotations

import math
import re
from collections import Counter
from difflib import SequenceMatcher

import numpy as np

from sphura.domain.models import HighlightCandidate, HighlightCategory, TimeRange
from sphura.domain.transcript import Transcript
from sphura.pipeline.events import Death, Kill, Parry
from sphura.pipeline.planner import Plan, _combat_beat, _dialogue_beat, _overlap
from sphura.pipeline.timeline import SignalTimeline

REACT_BEFORE_S, REACT_AFTER_S = 14.0, 5.0
REACT_MIN_S, REACT_MAX_S = 8.0, 30.0
PARRY_GAP_S, PARRY_BEFORE_S, PARRY_AFTER_S, PARRY_MAX_S = 8.0, 3.0, 2.5, 30.0
COMEBACK_DEATHS = (2, 3)  # fewest and most deaths shown
COMEBACK_BEFORE_S, COMEBACK_AFTER_S = 4.5, 1.5  # each death: the blow, then the fall
COMEBACK_LOOKBACK_S = 1200.0  # deaths this far before the kill can belong to the same boss
KILL_BEFORE_S, KILL_AFTER_S = 13.0, 7.0  # the finale, then the boss's fall and the victory beat
# Many bosses die in a cutscene after the bar empties: the last blows and the bar hitting zero,
# into the cutscene's first beat, then straight to the moment the boss is killed in it
FINALE_BLOW_S, FINALE_CUT_IN_S = 11.0, 3.5
CUTSCENE_KILL_S = (3.0, 90.0)  # where after the empty bar a judged defeat can sit
CUTSCENE_BEFORE_S, CUTSCENE_AFTER_S = 2.5, 9.5
_DEFEAT = re.compile(
    r"defeat|\bkill|\bdies\b|\bdied\b|\bdeath\b|\bfalls?\b|slain|finish|"
    r"destroy|vanquish|collaps|final blow|behead|executes?",
    re.IGNORECASE,
)
DEATH_BEFORE_S, DEATH_AFTER_S = 35.0, 6.0  # the lead-in from the boss's entrance, the fall
BOSS_LOOKBACK_S = 120.0  # a boss seen this long before a death is the one that killed you
COMBO_S, COMBO_AFTER_S, COMBO_MIN_RATE = 30.0, 3.0, 0.5  # window, past the payoff, hits per s
FULLFIGHT_PAD_S, FULLFIGHT_MIN_S, FULLFIGHT_MAX_S = (5.0, 3.0), 60.0, 2400.0
VERSUS_BEFORE_S, VERSUS_AFTER_S = 4.0, 3.0  # each parry: the warning, the clash
_REACTION = ("z_hf", "z_loud_rel", "z_speech", "laugh_text", "exclaim")

# How the most-viewed Shorts of each idea word their title; passed to the copywriter.
TITLE_STYLE = {
    "reaction": "A streamer's own reaction: short, shouted, first person or 'BRO ...?!'. "
    "Quote what just happened, not the game.",
    "crowd": "One fighter against many: name the setup ('1v1 turns into a crowd'), no numbers "
    "unless the frames show them.",
    "comeback": "A boss that beat the player a few times, then falls. The deaths are real so the "
    "title may say the player kept dying; tease the win without giving it away.",
    "parry": "A chain of parries in one fight. Do not count them in the title: the count is only "
    "an estimate. Name the boss if known; sell the flow, e.g. 'Clean Parries'.",
    "kill": "The last seconds of a boss fight and the kill. Name the boss. Do not claim no "
    "damage was taken: that is not known. Tease the finish, e.g. 'The Last 15 Seconds'.",
    "combo": "Half a minute of non-stop fighting that builds to the finish. Promise the flow "
    "('30 seconds, no breaks'); do not count hits or claim no damage.",
    "fullfight": "The whole boss fight in one video. Name the boss; plain and searchable, e.g. "
    "'<Boss> - Full Boss Fight'.",
    "versus": "The same skill in two games, shown side by side: a parry from each. Name both "
    "games; frame it as a comparison, not a ranking of the games.",
    "death": "The boss and the first loss. Name the boss; the player really does die at the end "
    "(a death screen follows), so the title may say so. Tease it, e.g. 'The Gold-Masked One'.",
    "lines": "A character's funniest line: say who it is and quote or tease the line "
    "without spoiling the punchline.",
}


def overlap(a: TimeRange, b: TimeRange) -> float:
    return _overlap(a, b)


def _funny(c: HighlightCandidate) -> bool:
    j = c.judgement
    return bool(j and ("funny" in j.tags or j.category == HighlightCategory.FUNNY))


def _usable(c: HighlightCandidate) -> bool:
    j = c.judgement
    return bool(j and j.is_highlight and "routine" not in j.tags)


def _energy(c: HighlightCandidate, tl: SignalTimeline | None) -> tuple[float, float]:
    """(how strongly the streamer reacts 0..1, the time of the strongest reaction)."""
    if tl is None:
        return 0.0, c.peak_s
    a, b = int(c.range.start_s / tl.hop_s), max(int(c.range.end_s / tl.hop_s), 1)
    best, at = 0.0, c.peak_s
    curves = [np.nan_to_num(tl.features[k][a:b]) for k in _REACTION if k in tl.features]
    curves = [x for x in curves if len(x)]
    if not curves:
        return 0.0, c.peak_s
    total = np.clip(np.sum(curves, axis=0), 0, None)
    i = int(np.argmax(total))
    best = float(min(total[i] / 8.0, 1.0))
    at = (a + i) * tl.hop_s
    return best, at


def _no_dupes(ps: list[Plan], limit: int) -> list[Plan]:
    out: list[Plan] = []
    for p in sorted(ps, key=lambda p: -p.score):
        if p.beat and any(q.beat and _overlap(p.beat, q.beat) > 0.3 for q in out):
            continue
        out.append(p)
    return out[:limit]


def reaction_plans(moments: list[HighlightCandidate], tl: SignalTimeline | None) -> list[Plan]:
    """The funniest or angriest moment of each stream: funny by the judge, loud and fast by
    the streamer. One per video, so every stream gets its Short."""
    best: dict[str, tuple[float, HighlightCandidate, float]] = {}
    for c in moments:
        j = c.judgement
        if not _usable(c) or j is None or not (_funny(c) or "rare" in j.tags):
            continue
        react, at = _energy(c, tl)
        score = j.quality + (2.5 if _funny(c) else 0.0) + 4.0 * react
        if c.asset_id not in best or score > best[c.asset_id][0]:
            best[c.asset_id] = (score, c, at)
    out: list[Plan] = []
    for score, c, at in best.values():
        j = c.judgement
        assert j is not None
        anchor = j.payoff_s if j.payoff_seen and j.payoff_s is not None else at
        start = max(c.range.start_s - 2.0, anchor - REACT_BEFORE_S, 0.0)
        end = max(anchor + REACT_AFTER_S, start + REACT_MIN_S)
        end = min(end, start + REACT_MAX_S)
        why = f"{j.what_happens} The streamer's own reaction, {end - start:.0f}s."
        out.append(Plan(c.id, "reaction", [c.id], j.title, why, ["C", "B"], score,
                        list(j.names), TimeRange(start, end), "reaction"))  # fmt: skip
    return out


def crowd_plans(
    moments: list[HighlightCandidate], tl: SignalTimeline | None, game: str
) -> list[Plan]:
    """One fighter against many enemies, cut to the densest stretch of hits."""
    out: list[Plan] = []
    for c in moments:
        j = c.judgement
        if not _usable(c) or j is None or "many enemies" not in j.tags:
            continue
        beat = _combat_beat(c, tl, game)
        if beat is None:
            continue
        score = j.quality + 0.3 * j.intensity + (1.0 if j.payoff_seen else 0.0)
        why = f"{j.what_happens} Against several enemies at once, {beat.duration_s:.0f}s."
        out.append(Plan(c.id, "crowd", [c.id], j.title, why, ["B", "C"], score,
                        list(j.names), beat, "crowd"))  # fmt: skip
    return out


def lines_plans(moments: list[HighlightCandidate], transcript: Transcript | None) -> list[Plan]:
    """A character's funny exchange: the lines that open it to the punchline."""
    lines = [s for s in (transcript.segments if transcript else []) if s.text.strip()]
    if not lines:
        return []
    out: list[Plan] = []
    for c in moments:
        j = c.judgement
        if not _usable(c) or j is None or not (_funny(c) or "unexpected" in j.formats):
            continue
        if not (j.dialogue or j.dialogue_matters):
            continue
        beat = _dialogue_beat(c, lines)
        if beat is None:
            continue
        who = next(iter(j.characters), "")
        score = j.quality + 0.4 * j.emotion + (2.0 if _funny(c) else 0.0)
        why = f"{j.what_happens} A spoken exchange, {beat.duration_s:.0f}s."
        out.append(Plan(c.id, "lines", [c.id], j.title, why, ["C", "A"], score,
                        ([who] if who else []) + list(j.names), beat, "dialogue"))  # fmt: skip
    return out


def _same(a: str, b: str) -> bool:
    return bool(a and b) and SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.72


def death_plans(moments: list[HighlightCandidate], deaths: dict[str, list[Death]]) -> list[Plan]:
    """The boss's entrance and the player's first death against it: from where the boss is
    first seen (at most 35 s before) to the death effect. Only the first death per boss."""
    out: list[Plan] = []
    seen: set[tuple[str, str]] = set()
    for asset_id, ds in deaths.items():
        ms = [c for c in moments if c.asset_id == asset_id and c.judgement]
        for d in sorted(ds, key=lambda x: x.start_s):
            near = [
                c for c in ms
                if c.range.end_s >= d.start_s - BOSS_LOOKBACK_S
                and c.range.start_s <= d.start_s + 10
                and c.judgement and ("boss/giant" in c.judgement.tags or c.judgement.names)
            ]  # fmt: skip
            if not near:
                continue
            names = Counter(n for c in near if c.judgement for n in c.judgement.names)
            boss = names.most_common(1)[0][0] if names else ""
            # The judge misspells names ("Saaski Ganrin"): near-equal spellings are one boss
            known = next((k for a, k in seen if a == asset_id and _same(k, boss)), None)
            key = (asset_id, known or boss or f"block{int(d.start_s // 900)}")
            if key in seen:
                continue
            seen.add(key)
            seen_at = [
                c.range.start_s
                for c in near
                if not boss or (c.judgement and any(_same(boss, n) for n in c.judgement.names))
            ]
            start = max(min(seen_at), d.start_s - DEATH_BEFORE_S, 0.0)
            end = d.start_s + DEATH_AFTER_S
            anchor = min(near, key=lambda c: abs((c.range.start_s + c.range.end_s) / 2 - d.start_s))
            j = anchor.judgement
            assert j is not None
            who = boss or "the boss"
            why = f"{who}: the entrance, then the player's first death. {end - start:.0f}s."
            out.append(Plan(f"death:{asset_id[:8]}:{int(d.start_s)}", "death", [anchor.id], j.title,
                            why, ["C", "B"], 8.0 + 0.3 * j.intensity + (1.0 if boss else 0.0),
                            [boss] if boss else [], TimeRange(start, end), "death"))  # fmt: skip
    return out


def fullfight_title(boss: str) -> str:
    return f"{boss} - Full Boss Fight"


def _cutscene_kill(k: Kill, ms: list[HighlightCandidate]) -> float | None:
    """Source time a judged moment shows the boss defeated, in the cutscene that follows the
    empty bar; None when no judged moment there says so."""
    best: float | None = None
    for c in ms:
        j = c.judgement
        if j is None or not j.payoff_seen or j.payoff_s is None:
            continue
        if not k.end_s + CUTSCENE_KILL_S[0] <= j.payoff_s <= k.end_s + CUTSCENE_KILL_S[1]:
            continue
        if _DEFEAT.search(" ".join([j.what_happens or "", *j.tags])) and (
            best is None or j.payoff_s < best
        ):
            best = j.payoff_s
    return best


def finale_parts(k: Kill, ds: list[Death], ms: list[HighlightCandidate]) -> list[TimeRange]:
    """The finish of a boss fight as the viewer needs it: the last blows and the bar hitting
    zero, then (when the boss dies in a cutscene) the moment it is killed there. One piece when
    the two are close; the plain finale when no cutscene kill was judged."""
    nxt = min((d.start_s for d in ds if d.start_s >= k.end_s), default=math.inf)
    p = _cutscene_kill(k, ms)
    if p is not None and p < nxt:
        blow = TimeRange(max(k.start_s, k.end_s - FINALE_BLOW_S), k.end_s + FINALE_CUT_IN_S)
        a, b = max(blow.end_s + 1.0, p - CUTSCENE_BEFORE_S), min(p + CUTSCENE_AFTER_S, nxt)
        if b - a >= 2.0:
            if a - blow.end_s < 3.0:
                return [TimeRange(blow.start_s, b)]
            return [blow, TimeRange(a, b)]
    return [_finale(k, ds)]


def _span(parts: list[TimeRange]) -> TimeRange:
    return TimeRange(parts[0].start_s, parts[-1].end_s)


def _finale(k: Kill, ds: list[Death]) -> TimeRange:
    """The last seconds before the boss bar goes and the boss's fall after it; never into the
    next death screen."""
    end = k.end_s + KILL_AFTER_S
    nxt = min((d.start_s for d in ds if d.start_s >= k.end_s), default=end)
    return TimeRange(max(k.start_s, k.end_s - KILL_BEFORE_S), max(min(end, nxt), k.end_s + 1.0))


def kill_plans(
    moments: list[HighlightCandidate],
    kills: dict[str, list[Kill]],
    deaths: dict[str, list[Death]] | None = None,
) -> list[Plan]:
    """The last seconds of each boss kill the boss bar showed (it drained, then went away
    with no death), through the boss's fall. Named from the nearest judged moment."""
    out: list[Plan] = []
    for asset_id, ks in kills.items():
        ms = [c for c in moments if c.asset_id == asset_id and c.judgement]
        for k in ks:
            near = [c for c in ms if c.range.start_s <= k.end_s and c.range.end_s >= k.start_s]
            if not near:
                continue
            anchor = max(near, key=lambda c: c.range.end_s)
            j = anchor.judgement
            assert j is not None
            names = Counter(n for c in near if c.judgement for n in c.judgement.names)
            boss = names.most_common(1)[0][0] if names else ""
            parts = finale_parts(k, (deaths or {}).get(asset_id, []), ms)
            fin = _span(parts)
            start, end = fin.start_s, fin.end_s
            why = (
                f"{boss or 'The boss'} falls: the last {end - start:.0f}s."
                if len(parts) == 1
                else f"{boss or 'The boss'} falls: the last blows, then the kill in the cutscene."
            )
            out.append(Plan(f"kill:{asset_id[:8]}:{int(k.end_s)}", "kill", [anchor.id], j.title,
                            why, ["A", "C"], 7.0 + 0.3 * j.intensity + (1.0 if boss else 0.0),
                            [boss] if boss else [], fin, "kill",
                            parts if len(parts) > 1 else [],
                            link=fullfight_title(boss) if boss else ""))  # fmt: skip
    return out


def parry_plans(moments: list[HighlightCandidate], parries: dict[str, list[Parry]]) -> list[Plan]:
    """Parries that follow each other (each within 8 s of the last): one Short per chain, the
    longer the chain the higher it ranks. Named from the nearest judged moment."""
    out: list[Plan] = []
    for asset_id, ps in parries.items():
        ms = [c for c in moments if c.asset_id == asset_id and c.judgement]
        chains: list[list[Parry]] = []
        for p in sorted(ps, key=lambda x: x.t_s):
            if chains and p.t_s - chains[-1][-1].t_s <= PARRY_GAP_S:
                chains[-1].append(p)
            else:
                chains.append([p])
        for ch in (c for c in chains if len(c) >= 2 and ms):
            mid = (ch[0].t_s + ch[-1].t_s) / 2
            anchor = min(ms, key=lambda c: abs((c.range.start_s + c.range.end_s) / 2 - mid))
            j = anchor.judgement
            assert j is not None
            start = max(ch[0].t_s - PARRY_BEFORE_S, 0.0)
            end = min(ch[-1].t_s + PARRY_AFTER_S, start + PARRY_MAX_S)
            names = list(j.names)
            out.append(Plan(f"parry:{asset_id[:8]}:{int(ch[0].t_s)}", "parry", [anchor.id], j.title,
                            f"{len(ch)} parries in {ch[-1].t_s - ch[0].t_s:.0f}s.", ["A", "B"],
                            6.0 + 1.2 * min(len(ch), 6) + 0.2 * j.intensity, names,
                            TimeRange(start, end), "parry"))  # fmt: skip
    return out


def combo_plans(
    moments: list[HighlightCandidate],
    tl: SignalTimeline | None,
    deaths: dict[str, list[Death]],
) -> list[Plan]:
    """The 30 s of a judged moment with the most hits (loud audio onsets) and no death in it,
    ending just after its payoff."""
    if tl is None or "z_flux" not in tl.features:
        return []
    hop = tl.hop_s
    hits = np.nan_to_num(tl.features["z_flux"]) > 2.0
    still = tl.features.get("still")
    out: list[Plan] = []
    for c in moments:
        j = c.judgement
        if not _usable(c) or j is None:
            continue
        ds = deaths.get(c.asset_id, [])
        lo, hi = max(0.0, c.range.start_s - 10.0), min(tl.duration_s, c.range.end_s + 10.0)
        best, best_s = None, 0.0
        t = lo
        while t + COMBO_S <= hi:
            a, b = int(t / hop), int((t + COMBO_S) / hop)
            rate = float(hits[a:b].sum()) / COMBO_S
            dead = float(still[a:b].mean()) if still is not None else 0.0
            if (
                rate >= COMBO_MIN_RATE
                and dead < 0.3
                and not any(d.start_s < t + COMBO_S and d.end_s > t for d in ds)
            ):
                s = rate - 2.0 * dead
                if s > best_s:
                    best, best_s = t, s
            t += 1.0
        if best is None:
            continue
        pay = j.payoff_s if j.payoff_s is not None else c.peak_s
        start = best
        if best <= pay <= best + COMBO_S + COMBO_AFTER_S:
            # Slide toward the payoff, but never into a death screen.
            moved = min(max(pay + COMBO_AFTER_S - COMBO_S, lo), hi - COMBO_S)
            if not any(d.start_s < moved + COMBO_S and d.end_s > moved for d in ds):
                start = moved
        out.append(Plan(f"combo:{c.id}", "combo", [c.id], j.title,
                        f"{j.what_happens} 30 s of non-stop action, no death.", ["B", "A"],
                        5.5 + 2.0 * best_s + 0.2 * j.intensity, list(j.names),
                        TimeRange(start, start + COMBO_S), "combat"))  # fmt: skip
    return out


def fullfight_plans(moments: list[HighlightCandidate], kills: dict[str, list[Kill]]) -> list[Plan]:
    """Each boss fight the boss bar showed, from the bar's appearance to the kill, uncut. The
    kill Short names it in its description."""
    out: list[Plan] = []
    for asset_id, ks in kills.items():
        ms = [c for c in moments if c.asset_id == asset_id and c.judgement]
        for k in ks:
            start, end = max(k.start_s - FULLFIGHT_PAD_S[0], 0.0), k.end_s + FULLFIGHT_PAD_S[1]
            if (p := _cutscene_kill(k, ms)) is not None:  # the fight ends when the boss dies
                end = max(end, p + CUTSCENE_AFTER_S)
            near = [c for c in ms if c.range.start_s <= k.end_s and c.range.end_s >= k.start_s]
            if not near or not FULLFIGHT_MIN_S <= end - start <= FULLFIGHT_MAX_S:
                continue
            anchor = max(near, key=lambda c: c.range.end_s)
            j = anchor.judgement
            assert j is not None
            names = Counter(n for c in near if c.judgement for n in c.judgement.names)
            boss = names.most_common(1)[0][0] if names else ""
            title = fullfight_title(boss) if boss else j.title
            out.append(Plan(f"fullfight:{asset_id[:8]}:{int(k.end_s)}", "fullfight", [anchor.id],
                            title,
                            f"{boss or 'The boss'}: the whole fight, {(end - start) / 60:.0f} min.",
                            ["C"], 4.0, [boss] if boss else [],
                            TimeRange(start, end), "fullfight"))  # fmt: skip
    return out


def versus_plans(
    moments: list[HighlightCandidate],
    parries: dict[str, list[Parry]],
    others: list[tuple[str, dict[str, list[Parry]]]],
) -> list[Plan]:
    """One clean parry from this video over one from another game's video (split screen).
    The parry is the middle one of the longest chain, the likeliest to be a real parry."""

    def pick(ps: list[Parry]) -> Parry | None:
        chains: list[list[Parry]] = []
        for p in sorted(ps, key=lambda x: x.t_s):
            if chains and p.t_s - chains[-1][-1].t_s <= PARRY_GAP_S:
                chains[-1].append(p)
            else:
                chains.append([p])
        best = max(chains, key=len, default=[])
        return best[len(best) // 2] if len(best) >= 2 else None

    mine = [(a, p) for a, ps in parries.items() if (p := pick(ps))]
    theirs = [(a, p, len(ps)) for _, d in others for a, ps in d.items() if (p := pick(ps))]
    if not mine or not theirs:
        return []
    out: list[Plan] = []
    for asset_id, p in mine:
        ms = [c for c in moments if c.asset_id == asset_id and c.judgement]
        if not ms:
            continue
        anchor = min(ms, key=lambda c: abs((c.range.start_s + c.range.end_s) / 2 - p.t_s))
        j = anchor.judgement
        assert j is not None
        other_asset, q, _ = max(theirs, key=lambda x: x[2])
        out.append(Plan(f"versus:{asset_id[:8]}:{other_asset[:8]}", "versus", [anchor.id], j.title,
                        "A clean parry here, one from another game under it.", ["C", "A"], 6.5,
                        list(j.names),
                        TimeRange(max(p.t_s - VERSUS_BEFORE_S, 0.0), p.t_s + VERSUS_AFTER_S),
                        "versus", split={"asset_id": other_asset,
                                         "start_s": max(q.t_s - VERSUS_BEFORE_S, 0.0),
                                         "end_s": q.t_s + VERSUS_AFTER_S}))  # fmt: skip
    return out


def judged_kills(
    moments: list[HighlightCandidate],
    deaths: dict[str, list[Death]],
    kills: dict[str, list[Kill]],
) -> dict[str, list[Kill]]:
    """Kills for a game with no boss bar to read (or one the scan couldn't): the judge saw a
    boss or giant fall with the outcome in the frame. Only where the player died at least
    COMEBACK_DEATHS[0] times just before, so this adds comebacks and nothing else."""
    out = {a: list(ks) for a, ks in kills.items()}
    for c in sorted(moments, key=lambda c: c.range.start_s):
        j = c.judgement
        if j is None or not j.payoff_seen or not {"finisher", "boss/giant"} <= set(j.tags):
            continue
        have = out.setdefault(c.asset_id, [])
        end = j.payoff_s if j.payoff_s is not None else c.range.end_s
        if any(k.start_s <= end <= k.end_s + 2.0 for k in have):
            continue
        first = max(c.range.start_s - COMEBACK_LOOKBACK_S, 0.0)
        before = [d for d in deaths.get(c.asset_id, []) if first <= d.start_s < c.range.start_s]
        if len(before) >= COMEBACK_DEATHS[0]:
            have.append(Kill(c.range.start_s, end))
    return {a: ks for a, ks in out.items() if ks}


def comeback_plans(
    moments: list[HighlightCandidate],
    deaths: dict[str, list[Death]],
    kills: dict[str, list[Kill]],
) -> list[Plan]:
    """The deaths against a boss, then its kill: up to the last 3 deaths since the previous
    kill (a few seconds each), then the kill's last 15 s. A boss with fewer than 2 deaths is
    left to the single-death and kill plans."""
    out: list[Plan] = []
    for asset_id, ks in kills.items():
        ds = sorted(deaths.get(asset_id, []), key=lambda d: d.start_s)
        ms = [c for c in moments if c.asset_id == asset_id and c.judgement]
        ordered = sorted(ks, key=lambda k: k.start_s)
        for n, k in enumerate(ordered):
            floor = max(ordered[n - 1].end_s if n else 0.0, k.start_s - COMEBACK_LOOKBACK_S)
            mine = [d for d in ds if floor <= d.start_s < k.start_s][-COMEBACK_DEATHS[1] :]
            if len(mine) < COMEBACK_DEATHS[0]:
                continue
            near = [c for c in ms if c.range.start_s <= k.end_s and c.range.end_s >= k.start_s]
            if not near:
                continue
            anchor = max(near, key=lambda c: c.range.end_s)
            j = anchor.judgement
            assert j is not None
            names = Counter(x for c in near if c.judgement for x in c.judgement.names)
            boss = names.most_common(1)[0][0] if names else ""
            parts = finale_parts(k, ds, ms)
            finale = _span(parts)
            won = _cutscene_kill(k, ms)  # the defeat itself, when it plays in a cutscene
            kill_s = won if won is not None and finale.start_s <= won <= finale.end_s else k.end_s
            segs = [
                TimeRange(max(d.start_s - COMEBACK_BEFORE_S, 0.0), d.start_s + COMEBACK_AFTER_S)
                for d in mine
            ] + parts
            out.append(Plan(f"comeback:{asset_id[:8]}:{int(k.end_s)}", "comeback", [anchor.id],
                            j.title, f"{boss or 'The boss'}: {len(mine)} deaths, then the kill.",
                            ["A", "C"], 9.0 + 0.8 * len(mine) + (1.0 if boss else 0.0),
                            [boss] if boss else [], finale, "comeback", segs,
                            events=[{"role": "death", "src_s": round(d.start_s, 2)} for d in mine]
                            + [{"role": "kill", "src_s": round(kill_s, 2)}]))  # fmt: skip
    return out


def playbook_plans(
    moments: list[HighlightCandidate],
    transcript: Transcript | None,
    tl: SignalTimeline | None,
    game: str,
    deaths: dict[str, list[Death]] | None = None,
    kills: dict[str, list[Kill]] | None = None,
    parries: dict[str, list[Parry]] | None = None,
    limit: int = 2,
    others: list[tuple[str, dict[str, list[Parry]]]] | None = None,
) -> list[Plan]:
    back = _no_dupes(
        comeback_plans(moments, deaths or {}, judged_kills(moments, deaths or {}, kills or {})),
        limit,
    )
    finales = [
        p
        for p in kill_plans(
            moments, kills or {}, deaths
        )  # the same finale is already in a comeback
        if not any(p.beat and q.beat and _overlap(p.beat, q.beat) > 0.3 for q in back)
    ]
    return [
        *_no_dupes(death_plans(moments, deaths or {}), limit),
        *back,
        *_no_dupes(finales, limit),
        *_no_dupes(parry_plans(moments, parries or {}), limit),
        *_no_dupes(combo_plans(moments, tl, deaths or {}), limit),
        *fullfight_plans(moments, kills or {}),
        *_no_dupes(versus_plans(moments, parries or {}, others or []), 1),
        *reaction_plans(moments, tl),
        *_no_dupes(crowd_plans(moments, tl, game), limit),
        *_no_dupes(lines_plans(moments, transcript), limit),
    ]
