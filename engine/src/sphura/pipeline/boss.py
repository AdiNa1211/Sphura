"""Boss-fight montages: bosses only, built from boss-bar windows and real combat events.

The normal reel picks the loudest moments from any footage. A boss montage has a
stricter job: find the boss fights (the gold/white boss bar and its disappearance), keep
entrances, parry chains, judged boss exchanges and finishers, and leave regular enemies,
cutscenes, failures and duplicate footage out. The result is a small pool of synthetic
moments that the existing reel review screen can preview, trim, reorder and render.
"""

from __future__ import annotations

import random
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from sphura.pipeline.reel import (
    MIN_CLIP_S,
    Moment,
    Pick,
    clip_cap,
    moment_from,
    select,
    trim,
)

BOSS_TAGS = ("boss/giant", "boss", "giant")
SKILL_WORDS = (
    "parry",
    "deflect",
    "counter",
    "dodge",
    "evade",
    "block",
    "perfect",
    "combo",
    "reversal",
    "finisher",
    "clutch",
)
FAIL_TAGS = ("player dies", "menu/loading", "cutscene/story")
NON_COMBAT_TITLES = (
    "words after",
    "discuss",
    "conversation",
    "speech",
    "talking about",
    "unlocking",
)
ROUTINE_TITLES = (
    "armored enemy",
    "armored enemies",
    "armored scout",
    "regular enemies",
    "soldiers",
    "grunts",
    "minions",
)
MIN_REAL_FIGHT_S = 20.0  # a boss bar shorter than this on a long stream is a misread
MAX_MIDDLE = 3  # exchanges kept per fight; the review screen can add more by hand


@dataclass(slots=True)
class _Fight:
    key: str
    asset_id: str
    start_s: float
    end_s: float
    boss: str


def plan_boss_moments(
    project_id: str,
    sources: dict[str, dict[str, Any]],
    kills: dict[str, list[Any]],
    parries: dict[str, list[Any]],
    ranked: list[Any],
    seed: int = 0,
) -> list[Moment]:
    """Boss-only moments for a project, strongest first. `sources` maps asset id to
    source_id/source_name/duration_s; `kills` and `parries` are EventService results."""
    fights = _fights(sources, kills, ranked)
    moments: list[Moment] = []
    for fight in fights:
        moments += _fight_moments(project_id, fight, sources[fight.asset_id], ranked, parries)
    short_bars = bool(fights) and all(f.end_s - f.start_s < MIN_REAL_FIGHT_S for f in fights)
    if not moments or short_bars:  # no readable boss bar: trust the judge's boss/giant verdicts
        judged = _fallback_moments(project_id, sources, ranked, parries)
        if judged and (not moments or len(judged) >= 3):
            moments = judged
    return _dedupe(moments, seed)


def choose_boss(moments: list[Moment], target_s: float, seed: int = 0) -> list[Pick]:
    """A paced montage of one boss fight: a short skill hook, then its entrance, exchanges and
    finisher, always ending on the best finisher that fits the target."""
    if not moments:
        return []
    groups: dict[str, list[Moment]] = {}
    for m in moments:
        key = next((t[7:] for t in m.tags if t.startswith("fight:")), "fight")
        groups.setdefault(key, []).append(m)
    # One boss per montage; Regenerate (a new seed) moves on to the next best fight
    best_first = sorted(groups.values(), key=lambda ms: -max(m.score for m in ms))
    moments = best_first[seed % len(best_first)]
    groups = {"fight": moments}
    if not any(_phase(m) == "entrance" for m in moments):
        # No readable bar structure: use the normal quality-first selector, which still
        # fills the target and ends on the strongest payoff (fallback moments are all
        # judged finishers or exchanges, not entrance/finisher pairs).
        return select(moments, target_s, seed=seed, jitter=4.0 if seed else 0.0)

    cap, rng = clip_cap(target_s), random.Random(seed)
    noise = {m.id: rng.uniform(-3.0, 3.0) for m in moments}

    def value(m: Moment) -> float:
        return m.score + noise[m.id]

    def essential(ms: list[Moment]) -> list[Moment]:
        return [m for m in ms if _phase(m) in ("entrance", "finisher")]

    def cost(ms: list[Moment]) -> float:
        spans = (_fit(m, cap, target_s) for m in ms)
        return sum(s[1] - s[0] for s in spans if s)

    ordered = sorted(groups.values(), key=lambda ms: min(m.start_s for m in ms))
    ranked_groups = sorted(ordered, key=lambda ms: -max(value(m) for m in ms))
    chosen: list[list[Moment]] = []
    used = 0.0
    for ms in ranked_groups:
        c = cost(essential(ms))
        if not chosen or used + c <= target_s * 0.8:
            chosen.append(ms)
            used += c
    chosen.sort(key=lambda ms: min(m.start_s for m in ms))

    picks: list[Pick] = []
    ids: set[str] = set()
    total = 0.0

    def add(m: Moment, max_len: float | None = None) -> bool:
        nonlocal total
        if m.id in ids:
            return False
        span = _fit(m, min(cap, max_len or cap), target_s - total)
        if span is None:
            return False
        a, b = span
        picks.append(Pick(m.id, a, b))
        ids.add(m.id)
        total += b - a
        return True

    middles = [m for ms in chosen for m in ms if _phase(m) == "mid"]
    # A cold open on the strongest exchange: a clean parry chain when one stands on its
    # own, otherwise the best finisher, which is then not repeated in its own fight.
    hook = max(middles, key=value, default=None)
    if hook is None or hook.score < 70:
        finishers = [m for ms in chosen for m in ms if _phase(m) == "finisher"]
        best_fin = max(finishers, key=value, default=None)
        if best_fin is not None and (hook is None or best_fin.score >= hook.score):
            hook = best_fin
    if hook is not None and target_s >= 30:
        add(hook, 5.5)

    for ms in chosen:  # setup and payoff first, so every fight can breathe
        for m in essential(ms):
            add(m)
    for m in sorted(middles, key=value, reverse=True):
        key = next((t[7:] for t in m.tags if t.startswith("fight:")), "")
        if sum(1 for p in picks if next(
            (t[7:] for t in _by(p.moment_id, moments).tags if t.startswith("fight:")), ""
        ) == key and _phase(_by(p.moment_id, moments)) == "mid") >= MAX_MIDDLE:
            continue
        add(m)
    if not picks:  # an extremely short target: keep the strongest single moment
        best = max(moments, key=value)
        a, b = trim(best, target_s)
        return [Pick(best.id, a, min(b, a + target_s))]

    sequence: list[Pick] = []
    if hook is not None and ids and picks[0].moment_id == hook.id:
        sequence.append(picks[0])
    for ms in chosen:
        entrance = next((m for m in ms if _phase(m) == "entrance"), None)
        finisher = next((m for m in ms if _phase(m) == "finisher"), None)
        hook_id = hook.id if hook else ""
        mids = sorted(
            (m for m in ms if _phase(m) == "mid" and m.id in ids and m.id != hook_id),
            key=lambda m: m.start_s,
        )
        for cand in [entrance, *mids, finisher]:
            p = next((x for x in picks if x.moment_id == (cand.id if cand else "")), None)
            if p is not None and p not in sequence:
                sequence.append(p)
    sequence += [p for p in picks if p not in sequence]  # safety: never lose a pick
    ending = [p for p in sequence if _phase(_by(p.moment_id, moments)) == "finisher"]
    if ending and sequence[-1] is not ending[-1]:
        last = ending[-1]
        sequence = [p for p in sequence if p is not last] + [last]
    return sequence


def _fights(
    sources: dict[str, dict[str, Any]], kills: dict[str, list[Any]], ranked: list[Any]
) -> list[_Fight]:
    out: list[_Fight] = []
    for asset_id, src in sources.items():
        dur = float(src.get("duration_s") or 0)
        for k in kills.get(asset_id, []):
            a = max(0.0, float(getattr(k, "start_s", 0.0) or 0.0))
            b = float(getattr(k, "end_s", a) or a)
            if dur:
                b = min(b, dur)
            if b - a < 2.5 or _cutscene_bar(ranked, asset_id, a, b):
                continue
            out.append(
                _Fight(
                    f"{asset_id}:{round(a)}",
                    asset_id,
                    a,
                    b,
                    _boss_name(ranked, asset_id, a, b),
                )
            )
    return out


def _cutscene_bar(ranked: list[Any], asset_id: str, a: float, b: float) -> bool:
    """A gold "boss bar" over a cutscene or title card: the judge saw a cutscene there and
    no boss fight."""
    seen = [
        r.candidate.judgement
        for r in ranked
        if r.candidate.judgement is not None
        and r.candidate.asset_id == asset_id
        and _overlap(r.candidate.range.start_s, r.candidate.range.end_s, a, b)
    ]
    cine = any(
        (j.category is not None and j.category.value == "cinematic")
        or any(t.startswith("cutscene") for t in j.tags)
        for j in seen
    )
    return cine and not any(t in BOSS_TAGS for j in seen for t in j.tags)


def _boss_name(ranked: list[Any], asset_id: str, a: float, b: float) -> str:
    for r in ranked:
        c, j = r.candidate, r.candidate.judgement
        span = c.range
        if j is None or c.asset_id != asset_id or not _overlap(span.start_s, span.end_s, a, b):
            continue
        if not any(t in BOSS_TAGS for t in j.tags):
            continue
        for name in j.names:
            name = str(name).strip()
            if 2 <= len(name) <= 48:
                return name
    return "Boss"


def _fight_moments(
    project_id: str,
    fight: _Fight,
    src: dict[str, Any],
    ranked: list[Any],
    parries: dict[str, list[Any]],
) -> list[Moment]:
    dur = float(src.get("duration_s") or fight.end_s)
    a, b = fight.start_s, fight.end_s
    out: list[Moment] = []
    key = f"fight:{fight.key}"

    def add(m: Moment) -> None:
        if _overlaps(out, m):
            return
        m.tags.append(key)
        out.append(m)

    if b - a < 10.0:  # a short bar can still be one complete fight
        s, e = max(0.0, a - 1.5), min(dur, b + 2.5)
        if e - s >= 2.0:
            add(_moment(project_id, fight, src, s, e, b, 92, "finisher",
                        f"{fight.boss}: the whole fight",
                        "The boss bar fills the screen; the fight starts and ends here.",
                        "One clean boss exchange from entrance to defeat."))
        return out

    entrance = (max(0.0, a - 2.2), min(dur, a + 4.8))
    if entrance[1] - entrance[0] >= 2.5:
        add(_moment(project_id, fight, src, *entrance, a + 0.8, 58, "entrance",
                    f"{fight.boss}: entrance",
                    "The boss arrives and the health bar appears.",
                    "This is the setup the finisher pays off."))

    finisher = (max(a, b - 4.8), min(dur, b + 3.0))
    if finisher[1] - finisher[0] >= 2.5:
        add(_moment(project_id, fight, src, *finisher, b, 100, "finisher",
                    f"{fight.boss}: finisher",
                    "The final blow lands, and the aftermath settles the fight.",
                    "Every exchange above was building to this."))

    judged = _judged_boss_moments(project_id, fight, src, ranked, a, b)
    for m in judged:
        add(m)

    times = sorted(
        float(getattr(p, "t_s", 0.0))
        for p in parries.get(fight.asset_id, [])
        if a - 0.5 <= float(getattr(p, "t_s", 0.0)) <= b + 0.5
    )
    chains = _chains(times)
    chains.sort(key=lambda c: (-len(c), c[0]))
    used_at: list[float] = []
    for chain in chains[:MAX_MIDDLE]:
        peak = chain[-1]
        if any(abs(peak - x) < 7.0 for x in used_at):
            continue
        s, e = max(a, chain[0] - 1.2), min(dur, peak + 1.8)
        if e - s > 7.0:
            s = e - 7.0
        if e - s < 2.0 or _near(out, s, e):
            continue
        add(_moment(project_id, fight, src, s, e, peak, 64 + min(26, len(chain) * 5),
                    "parry", f"{fight.boss}: {len(chain)} parries",
                    f"{len(chain)} parries in quick succession, each one turning the attack back.",
                    "Reading the boss and answering every swing is the skill this montage is for."))
        used_at.append(peak)
    return out


def _judged_boss_moments(
    project_id: str,
    fight: _Fight,
    src: dict[str, Any],
    ranked: list[Any],
    a: float,
    b: float,
) -> list[Moment]:
    out: list[tuple[int, Moment]] = []
    for r in ranked:
        c, j = r.candidate, r.candidate.judgement
        if j is None or c.asset_id != fight.asset_id:
            continue
        if not _combat(j):
            continue
        span = c.clip_range
        if not _overlap(span.start_s, span.end_s, a, b):
            continue
        skill = _skill(j.title, j.what_happens, j.tags)
        if j.quality < 5 and not skill:
            continue
        m = moment_from(r, src["source_id"], src["source_name"])
        m.score = min(100, m.score + (8 if skill else 0))
        m.tags += ["boss", "phase:mid"]
        m.id = f"boss-{m.id}"
        out.append((j.quality + skill, m))
    out.sort(key=lambda x: -x[0])
    return [m for _, m in out[:2]]


def _fallback_moments(
    project_id: str,
    sources: dict[str, dict[str, Any]],
    ranked: list[Any],
    parries: dict[str, list[Any]],
) -> list[Moment]:
    """No boss bar read: keep judged boss/giant exchanges, never cutscenes or defeats."""
    out: list[Moment] = []
    seen = [r.candidate.judgement for r in ranked if r.candidate.judgement is not None]
    counts: dict[str, int] = {}
    for j in seen:
        for k in {_name_key(n) for n in j.names}:
            counts[k] = counts.get(k, 0) + 1
    common = {k for k, n in counts.items() if n > len(seen) / 2}  # the game's title, not a boss
    for r in ranked:
        c, j = r.candidate, r.candidate.judgement
        if j is None or c.asset_id not in sources:
            continue
        if not _combat(j):
            continue
        skill = _skill(j.title, j.what_happens, j.tags)
        boss = any(t in BOSS_TAGS for t in j.tags)
        if not boss or (j.quality < 5 and not skill):
            continue
        src = sources[c.asset_id]
        m = moment_from(r, src["source_id"], src["source_name"])
        # The judge's finisher verdict is the payoff; everything else is an exchange.
        phase = "finisher" if "finisher" in j.tags else "mid"
        m.finale = phase == "finisher"
        m.score = min(100, m.score + (6 if skill else 0))
        keys = [k for k in (_name_key(n) for n in j.names) if len(k) >= 4 and k not in common]
        # One group per named boss, so a montage is that boss's whole story
        who = keys[0] if keys else f"{c.asset_id}:{round(m.start_s)}"
        m.tags += ["boss", f"phase:{phase}", f"fight:fallback:{who}"]
        m.tags += [f"name:{k}" for k in keys]
        out.append(m)
        out += _parries_near(project_id, src, parries.get(c.asset_id, []), m)
    return out


def _parries_near(
    project_id: str, src: dict[str, Any], parries: list[Any], near: Moment
) -> list[Moment]:
    times = [
        float(getattr(p, "t_s", 0.0))
        for p in parries
        if near.start_s - 1.0 <= float(getattr(p, "t_s", 0.0)) <= near.end_s + 1.0
    ]
    out: list[Moment] = []
    for chain in _chains(times)[:1]:
        peak = chain[-1]
        s, e = max(0.0, chain[0] - 1.2), peak + 1.8
        out.append(Moment(
            id=f"boss-parry-{src['source_id']}-{round(peak, 1)}",
            source_id=src["source_id"],
            project_id=project_id,
            asset_id=near.asset_id,
            source_name=src["source_name"],
            start_s=round(s, 2),
            end_s=round(e, 2),
            peak_s=round(peak, 2),
            score=min(90, 60 + len(chain) * 5),
            confidence=0.7,
            title="Parry chain",
            what=f"{len(chain)} parries in quick succession.",
            why="Clean reads and counters.",
            hook="",
            category="action",
            tags=[
                "boss",
                "parry",
                "skill",
                "phase:mid",
                f"fight:fallback:{near.asset_id}:{round(near.start_s)}",
            ],
            tier="strong",
            finale=False,
        ))
    return out


def _moment(
    project_id: str,
    fight: _Fight,
    src: dict[str, Any],
    a: float,
    b: float,
    peak: float,
    score: int,
    phase: str,
    title: str,
    what: str,
    why: str,
) -> Moment:
    phase_tag = phase if phase in ("entrance", "finisher") else "mid"
    tags = ["boss", phase, "phase:" + phase_tag]
    if phase == "finisher":
        tags += ["aftermath"]
    elif phase == "parry":
        tags += ["skill"]
    return Moment(
        id=f"boss-{fight.asset_id}-{phase}-{round(a, 1)}",
        source_id=src["source_id"],
        project_id=project_id,
        asset_id=fight.asset_id,
        source_name=src["source_name"],
        start_s=round(a, 2),
        end_s=round(b, 2),
        peak_s=round(peak, 2),
        score=score,
        confidence=0.85,
        title=title,
        what=what,
        why=why,
        hook="",
        category="action" if phase != "entrance" else "cinematic",
        tags=tags,
        tier="top" if score >= 85 else "strong" if score >= 65 else "maybe",
        finale=phase == "finisher",
    )


def _chains(times: list[float], gap_s: float = 2.0) -> list[list[float]]:
    out: list[list[float]] = []
    for t in sorted(times):
        if out and t - out[-1][-1] <= gap_s:
            out[-1].append(t)
        else:
            out.append([t])
    return out


def _skill(title: str, what: str, tags: tuple[str, ...]) -> int:
    text = f"{title} {what}".lower()
    # Prefix match on a word boundary: "counters" counts, "encounter" does not.
    hits = sum(1 for w in SKILL_WORDS if re.search(rf"\b{w}", text))
    return hits + sum(1 for t in ("finisher", "clutch") if t in tags)


def _combat(j: Any) -> bool:
    """A boss montage never takes a cutscene, a failure, a menu, pure dialogue or a
    regular-enemy skirmish (unless the judge read a real boss name from the HUD)."""
    if j.category is not None and j.category.value == "cinematic":
        return False
    title = str(getattr(j, "title", "")).lower()
    if any(w in title for w in NON_COMBAT_TITLES):
        return False
    names = [str(n).strip() for n in getattr(j, "names", ())]
    if any(w in title for w in ROUTINE_TITLES) and not any(len(n) >= 4 for n in names):
        return False
    return not any(t in j.tags for t in FAIL_TAGS)


def _phase(m: Moment) -> str:
    return next((t[6:] for t in m.tags if t.startswith("phase:")), "")


def _by(moment_id: str, moments: list[Moment]) -> Moment:
    return next(m for m in moments if m.id == moment_id)


def _overlap(a1: float, a2: float, b1: float, b2: float) -> bool:
    return min(a2, b2) - max(a1, b1) > 0.0


def _overlaps(moments: list[Moment], m: Moment) -> bool:
    return any(
        x.asset_id == m.asset_id
        and min(x.end_s, m.end_s) - max(x.start_s, m.start_s)
        > 0.45 * min(x.end_s - x.start_s, m.end_s - m.start_s)
        for x in moments
    )


def _near(moments: list[Moment], a: float, b: float) -> bool:
    return any(min(x.end_s, b) - max(x.start_s, a) > 0.8 for x in moments)


def _fit(m: Moment, cap: float, room: float) -> tuple[float, float] | None:
    """The moment trimmed to cap, then shortened around its payoff to fit the target."""
    if room < MIN_CLIP_S:
        return None
    a, b = trim(m, cap)
    if b - a > room:
        if m.finale:
            a = b - room
        else:
            a = max(m.start_s, min(m.peak_s - 0.6 * room, m.end_s - room))
            b = a + room
    if b - a < MIN_CLIP_S:
        return None
    return round(a, 2), round(b, 2)


def _dedupe(moments: list[Moment], seed: int) -> list[Moment]:
    rng = random.Random(seed)
    ordered = sorted(moments, key=lambda m: (-(m.score + rng.uniform(0, 1)), m.start_s))
    kept: list[Moment] = []
    for m in ordered:
        if not _overlaps(kept, m) and not _same_fight(kept, m):
            kept.append(m)
    return kept


def _same_fight(kept: list[Moment], m: Moment) -> bool:
    """The judge can split one boss into two similar windows: keep the better one."""
    if not any(t.startswith("fight:fallback:") for t in m.tags):
        return False
    names = {t[5:] for t in m.tags if t.startswith("name:")}
    title = re.sub(r"[^a-z0-9]+", " ", m.title.lower()).strip()
    for x in kept:
        if x.asset_id != m.asset_id or abs(x.start_s - m.start_s) >= 900.0:
            continue
        other = {t[5:] for t in x.tags if t.startswith("name:")}
        if any(_name_close(a, b) for a in names for b in other):
            return True
        title_x = re.sub(r"[^a-z0-9]+", " ", x.title.lower()).strip()
        if title and title != "boss" and title_x == title:
            return True
    return False


def _name_close(a: str, b: str) -> bool:
    """HUD names are OCR reads: BJÖRN, BJORN and BORN are one boss."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.82


def _name_key(name: str) -> str:
    """Boss names the judge read from the HUD: fold case, accents and punctuation."""
    text = unicodedata.normalize("NFKD", str(name))
    text = text.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
