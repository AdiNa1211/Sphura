"""Mode-aware ranking with diversity, plus what one run actually cuts.

`rank()` orders every stored moment and labels its tier: a pure function of the stored
candidates, so switching modes re-ranks instantly without new AI calls. It never drops a
moment - the highlight list, the story links and existing clips all read it.

`shortlist()` (Phase 2) then decides what one run cuts from that list: one moment per
story/boss arc, at most two per category and per format, and nothing below the quality
floor, so `top` is a maximum instead of a target.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache

from sphura.config import selection_v2
from sphura.domain.models import (
    AIJudgement,
    EditingMode,
    HighlightCandidate,
    HighlightCategory,
    HighlightTier,
)
from sphura.pipeline.candidates import FINALE
from sphura.pipeline.games import GAME_BIAS
from sphura.pipeline.judge import CAST
from sphura.pipeline.preferences import TasteModel

_C = HighlightCategory
MODE_BONUS: dict[EditingMode, dict[HighlightCategory, float]] = {
    EditingMode.AUTO: {},
    EditingMode.HIGHLIGHT: {_C.ACTION: 0.12, _C.CLUTCH: 0.15},
    EditingMode.FUNNY: {_C.FUNNY: 0.2, _C.UNEXPECTED: 0.1},
    EditingMode.CINEMATIC: {_C.CINEMATIC: 0.2},
    EditingMode.VIRAL: {_C.UNEXPECTED: 0.15, _C.FUNNY: 0.12, _C.CLUTCH: 0.12},
    EditingMode.MINIMAL: {},
}

# Selection rules: how one run decides which moments become Shorts (plan 5.5 / 5.6).
FLOOR = 0.55  # short_score below this is not worth posting
TOP_SCORE = 0.70  # short_score a TOP moment has to clear
_ARC_GAP_S = 600.0  # moments this close together can be the same boss/story arc
_ARC_TEXT_SIM = 0.72  # near-identical copy inside that gap is one moment
_HARD_SIM = 0.80  # similarity above this is a duplicate wherever it comes from
_ARC_OVERLAP = 0.20  # windows overlapping this much are the same footage
MAX_PER_CATEGORY = 2  # one run never posts three moments of the same kind
MAX_PER_FORMAT = 2  # matches the planner's own per-run cap
COMMON_SHARE = 0.4  # a name in this share of moments is the protagonist, not an arc
_DIVERSITY = 0.45  # how hard a moment looks like one already picked
_TOP_SHARE = 0.15  # fewer, better: only the clear standouts are recommended
_STRONG_SHARE = 0.25
_STORY_BONUS = 0.05  # the first quiet beat is not crowded out by combat clips
_FINALE_BONUS = 0.05  # a fight's finish is worth a little more, never a free pass

# Plan 5.8: per-game defaults - small shifts that never block a good moment
_GAME_BIAS_SCALE = 0.05  # GAME_BIAS's 0.6 top entry becomes +0.03 on the 0..1 score
_GAME_EMOTION_SCALE = 0.003  # GoW: a quiet reveal earns its emotion (max +0.03)
_GAME_GENERIC_EXTRA = -0.03  # ...and a generic "armored giant" title loses more
_PBZ_FINISH_NO_PAYOFF = -0.08  # PBZ: a finisher needs payoff + reaction to rank highly

# Known cast/boss names, as they appear inside a title: letters only, so "Lei Dang"
# matches the CAST entry "leidang".
_CAST_KEYS = {re.sub(r"[^a-z0-9]", "", w) for w in CAST}
_GENERIC_TITLE = re.compile(
    r"\b(?:taking down|finisher|brutal|heavy strike|massive|epic)\b", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class RankedHighlight:
    rank: int
    candidate: HighlightCandidate
    score: float  # internal ordering value; not shown to users as a precision number
    tier: HighlightTier | None  # None = not AI-reviewed; never invented from signals alone


def _norm(text: str) -> str:
    """Lowercased words with punctuation folded away, for comparing names and copy."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _hud_keys(j: AIJudgement) -> set[str]:
    """Boss bars and HUD readouts the judge captured verbatim. Known cast members are
    left out: "Freya was there" says which scene this is, not which arc it belongs to."""
    keys = {re.sub(r"[^a-z0-9]", "", _norm(n)) for n in j.names}
    return {k for k in keys if k and k not in _CAST_KEYS}


def _title_keys(j: AIJudgement) -> set[str]:
    """Known cast/boss names the title is *about*. `what_happens` is not searched: it
    names whoever happens to be on screen, which would link unrelated moments."""
    words = _norm(j.title).split()
    found: set[str] = set()
    for size in (3, 2, 1):
        for i in range(len(words) - size + 1):
            key = "".join(words[i : i + size])
            if key in _CAST_KEYS:
                found.add(key)
    return found


def common_keys(candidates: list[HighlightCandidate]) -> set[str]:
    """Names showing up in this share of the video's titles identify who the video is
    about (the protagonist keeps getting named), not which arc a moment belongs to.
    Boss bars are exempt: a boss that shows up in most of a short fight *is* the arc."""
    judged = [c for c in candidates if c.judgement]
    if not judged:
        return set()
    counts: Counter[str] = Counter()
    for c in judged:
        if c.judgement is not None:
            counts.update(_title_keys(c.judgement))
    bar = len(judged) * COMMON_SHARE
    return {k for k, n in counts.items() if n >= bar}


def arc_keys(c: HighlightCandidate, common: set[str] | frozenset[str] = frozenset()) -> set[str]:
    """What identifies which boss/story arc a moment belongs to: the HUD readouts the
    judge captured verbatim, plus the cast/boss names the title is about."""
    j = c.judgement
    if j is None:
        return set()
    return _hud_keys(j) | (_title_keys(j) - set(common))


@lru_cache(maxsize=200_000)
def _text_ratio(x: str, y: str) -> float:
    # Pair ratios repeat on every highlights request; the memo keeps that endpoint fast.
    return SequenceMatcher(None, x, y).ratio()


def _copy_similarity(a: HighlightCandidate, b: HighlightCandidate) -> float:
    ja, jb = a.judgement, b.judgement
    if ja is None or jb is None:
        return 0.0
    return max(
        _text_ratio(ja.title.lower(), jb.title.lower()),
        _text_ratio(ja.what_happens.lower(), jb.what_happens.lower()),
    )


def similarity(
    a: HighlightCandidate, b: HighlightCandidate, common: set[str] | frozenset[str] = frozenset()
) -> float:
    """0..1 how far two moments are the same thing: arc names, then copy, then how close
    in time they are (within the arc gap, so a high score always means "nearby too")."""
    if a.judgement is None or b.judgement is None:
        return 0.0
    na, nb = arc_keys(a, common), arc_keys(b, common)
    names = len(na & nb) / max(1, min(len(na), len(nb))) if na and nb else 0.0
    near = max(0.0, 1.0 - abs(a.peak_s - b.peak_s) / _ARC_GAP_S)
    return min(1.0, 0.45 * names + 0.35 * _copy_similarity(a, b) + 0.20 * near)


def _overlap_share(a: HighlightCandidate, b: HighlightCandidate) -> float:
    """Share of the shorter window the two moments share on the timeline."""
    shorter = min(a.range.duration_s, b.range.duration_s)
    if shorter <= 0:
        return 0.0
    shared = min(a.range.end_s, b.range.end_s) - max(a.range.start_s, b.range.start_s)
    return max(0.0, shared) / shorter


def is_duplicate(
    a: HighlightCandidate, b: HighlightCandidate, common: set[str] | frozenset[str] = frozenset()
) -> bool:
    """Two moments are one Short when their arc, their copy or their footage agree while
    close enough in time to be the same event. Anything less is a soft penalty only:
    two different armored giants are legitimately two different moments."""
    ka, kb = arc_keys(a, common), arc_keys(b, common)
    apart = bool(ka and kb and not (ka & kb))  # named and different: never one moment
    if not apart and abs(a.peak_s - b.peak_s) < _ARC_GAP_S:
        if ka & kb:
            return True
        if _copy_similarity(a, b) >= _ARC_TEXT_SIM:
            return True
    if similarity(a, b, common) > _HARD_SIM:
        return True
    return _overlap_share(a, b) > _ARC_OVERLAP


def _field(j: AIJudgement, name: str, default: float) -> float:
    """Judge v7 fields read straight off the judgement; stored judgements from before v7
    (and the defaults in `judgement_from_dict`) fall back to the plan's values."""
    value = getattr(j, name, None)
    return default if value is None else float(value)


def _generic_title(j: AIJudgement) -> bool:
    """ "Taking Down the Armored Giant" could be any fight in this video: only a title
    naming something specific (a HUD read or a known character) escapes the penalty."""
    if not _GENERIC_TITLE.search(j.title):
        return False
    return not (_hud_keys(j) or _title_keys(j))


def _story_signal(j: AIJudgement | None) -> bool:
    """The moment is carried by story/lore lines, or the judge read the dialogue as the
    point: the plan's cinematic style rule (5.7) and its STRONG exception (5.6) both
    start from this."""
    if j is None:
        return False
    return bool({"story", "lore"} & set(j.formats)) or j.dialogue_matters


def _game_adjust(c: HighlightCandidate, j: AIJudgement, game: str) -> float:
    """Plan 5.8: small per-game defaults. The shared GAME_BIAS table favours the
    formats each game is about; GoW gives a little more to emotion and takes more off
    generic "armored giant" titles; Phantom Blade only lets a finisher rank highly
    with a visible payoff and a reaction. Never a hard rule: the shifts are <= 0.08."""
    if not game:
        return 0.0
    bias = GAME_BIAS.get(game, {})
    add = _GAME_BIAS_SCALE * max((bias.get(f, 0.0) for f in j.formats), default=0.0)
    if _generic_title(j) and (game in ("gow", "pbz") or game.startswith("genre:")):
        add += _GAME_GENERIC_EXTRA
    if game == "gow":
        add += _GAME_EMOTION_SCALE * _field(j, "emotion", 0.0)
    finisher = FINALE in c.drivers or "finisher" in j.tags
    if game == "pbz" and finisher and not (j.payoff_seen and _field(j, "reaction_seen", 0.0)):
        add += _PBZ_FINISH_NO_PAYOFF
    return add


# Same weights the judge's rubric gives these tags (pipeline.judge.rubric_quality)
_TAG_WEIGHT = {
    "finisher": 1.0,
    "player dies": 1.0,
    "boss/giant": 1.0,
    "many enemies": 0.5,
    "cutscene": 1.0,
    "rare": 2.0,
    "funny": 2.0,
    "high spectacle": 1.0,
}


def tag_frequencies(candidates: list[HighlightCandidate]) -> dict[str, float]:
    judged = [c.judgement for c in candidates if c.judgement]
    if not judged:
        return {}
    return {t: sum(t in j.tags for j in judged) / len(judged) for t in _TAG_WEIGHT}


def adjusted_quality(c: HighlightCandidate, freq: dict[str, float]) -> float:
    """A tag most moments share (e.g. "boss/giant" on 90% of them) can't tell moments
    apart, so its bonus is discounted by how common it is in this video."""
    j = c.judgement
    if j is None:
        return 0.0
    return j.quality - sum(_TAG_WEIGHT[t] * freq.get(t, 0.0) for t in j.tags if t in _TAG_WEIGHT)


def score_components(
    c: HighlightCandidate,
    mode: EditingMode,
    freq: dict[str, float] | None = None,
    taste: TasteModel | None = None,
    game: str = "",
) -> dict[str, float]:
    """Every term of `short_score` as its own line (plan 5.9): a reviewer can add the
    values up and see exactly where a moment's number comes from. Keys are stable."""
    j = c.judgement
    sig = min(max((c.signal_score - 0.9) / 0.1, 0.0), 1.0)
    if j is None:
        return {"signal": 0.5 * sig}  # signals alone never clear the floor
    q = (adjusted_quality(c, freq) if freq else j.quality) / 10
    e = _field(j, "entertainment", j.quality) / 10
    cmp = c.compare_score if c.compare_score is not None else q
    parts: dict[str, float] = {
        "quality": 0.40 * q,
        "entertainment": 0.30 * e,
        "compare": 0.15 * cmp,
        "signal": 0.15 * sig,
        "payoff": 0.06 * (_field(j, "payoff_strength", 2.0 if j.payoff_seen else 0.0) / 3),
        "hook": 0.04 * (_field(j, "hook_strength", 1.0) / 3),
        "standalone": 0.04 * (1.0 if j.standalone else 0.0),
        "originality": 0.03 * (_field(j, "originality", 1.0) / 3),
        "context": -0.08 * (_field(j, "context_needed", 0.0) / 3),
        "routine": (
            -0.10 if "routine" in j.tags and not (taste and taste.direct.get(c.id)) else 0.0
        ),
        "visuals": -0.08 if j.visual in ("dark", "blurry") else 0.0,
        "generic title": -0.06 if _generic_title(j) else 0.0,
        "mode": MODE_BONUS[mode].get(j.category, 0.0) if j.category is not None else 0.0,
        "game": _game_adjust(c, j, game),
    }
    if not j.is_highlight:
        parts["judge rejected"] = -0.5 * sum(parts.values())  # the whole score halves
    if FINALE in c.drivers and (
        game != "pbz" or bool(j.payoff_seen and _field(j, "reaction_seen", 0.0))
    ):
        parts["fight finale"] = _FINALE_BONUS
    if taste is not None:
        parts["your ratings"] = taste.shift(c)  # learned from your own keep/reject votes
    return parts


def short_score(
    c: HighlightCandidate,
    mode: EditingMode,
    freq: dict[str, float] | None = None,
    taste: TasteModel | None = None,
    game: str = "",
) -> float:
    """Additive score for "is this a good Short?", not "is this a real highlight?":
    quality stays factual, entertainment/context/payoff/hook/originality carry the
    retention view, and genericity, routine and bad visuals are taken back out.
    With `game`, plan 5.8's small per-game defaults apply (`_game_adjust`).
    An ordering value only - every term is a stored judgement field; see
    `score_components` for the breakdown."""
    return sum(score_components(c, mode, freq, taste, game).values())


def top_gate(j: AIJudgement, s: float) -> tuple[bool, str]:
    """Plan 5.6's TOP bar as (clears, why not): one rule, so the explanation can never
    drift from the behaviour (plan 5.9)."""
    entertainment = _field(j, "entertainment", j.quality)
    if j.quality < 7:
        return False, f"TOP needs quality 7+, this moment has {j.quality}"
    if entertainment < 7:
        return False, f"TOP needs entertainment 7+, this moment has {entertainment:g}"
    if not j.standalone:
        return False, "TOP needs a moment that stands alone"
    if not (j.payoff_seen or j.emotion >= 8):
        return False, "TOP needs a judged payoff or emotion 8+"
    if s < TOP_SCORE:
        return False, f"score {s:.2f} is below the TOP bar {TOP_SCORE:.2f}"
    return True, "clears every TOP gate"


def _clears_top(j: AIJudgement, s: float) -> bool:
    return top_gate(j, s)[0]


def _exceptional(j: AIJudgement) -> bool:
    """A story/funny/rare moment (plan 5.6): the exception the floor rule already
    allows, now also able to clear STRONG."""
    return bool(
        _story_signal(j)
        or ({"funny", "rare"} & set(j.tags))
        or j.category is HighlightCategory.FUNNY
    )


def strong_gate(j: AIJudgement, s: float) -> tuple[bool, str]:
    """Plan 5.6's STRONG bar (with the amended story/funny/rare exception) as
    (clears, why not) - see `top_gate`. With SPHURA_SELECTION_V2=0 the pre-plan
    hard quality bar applies instead (plan section 10)."""
    entertainment = _field(j, "entertainment", j.quality)
    if entertainment < 6:
        return False, f"entertainment {entertainment:g} is under 6"
    if s < FLOOR:
        return False, f"score {s:.2f} is below the floor {FLOOR:.2f}"
    if not selection_v2():
        if j.quality < 6:
            return False, f"quality {j.quality} is under 6 (selection v1: no exception)"
        return True, "quality 6+, entertainment 6+, over the floor (selection v1)"
    if not j.standalone:  # votes: 21% kept when false vs 76% when true
        return False, "STRONG needs a moment that stands alone"
    if j.quality >= 6:
        return True, "quality 6+, entertainment 6+, over the floor"
    if entertainment >= 7 and _exceptional(j):
        return True, "story/funny/rare exception at entertainment 7+"
    return False, (
        f"quality {j.quality} is under 6 with no story/funny/rare exception "
        f"(entertainment {entertainment:g})"
    )


def _clears_strong(j: AIJudgement, s: float) -> bool:
    return strong_gate(j, s)[0]


def tier_reason(j: AIJudgement | None, s: float, tier: HighlightTier | None) -> str:
    """Why a moment sits in its tier (plan 5.9): the gate's own words, or the relative
    rule when the gates were clear but the 15%/25% cap was already full."""
    if tier is None or j is None:
        return "no AI judgement yet"
    if tier is HighlightTier.TOP:
        return top_gate(j, s)[1]
    ok, why = strong_gate(j, s)
    if tier is HighlightTier.STRONG:
        return why
    if "routine" in j.tags:
        return "the judge called it routine: never recommended"
    if ok:
        return "gates clear, but the tier cap (15% TOP / 25% STRONG of the video) was full"
    return why


def assign_tiers(
    ordered: list[HighlightCandidate],
    taste: TasteModel | None = None,
    mode: EditingMode = EditingMode.AUTO,
    freq: dict[str, float] | None = None,
    game: str = "",
) -> dict[str, HighlightTier]:
    """Tiers are absolute first (a moment has to actually be good) and relative second
    (only a share of the video can be elite). Nothing is promoted to fill a quota: a run
    with no standout simply has no TOP, and AI judges - especially small local ones -
    rate most moments 8-9, so scores alone can't separate good from great."""
    eligible = [
        c
        for c in ordered
        if c.judgement and c.judgement.is_highlight and not (taste and taste.rejected(c))
    ]
    n = len(eligible)
    n_top = math.ceil(n * _TOP_SHARE)  # zero only when the pool itself is empty
    # Two moments can always be STRONG if they clear the bar: a tiny pool must not be
    # squeezed to one Short by a percentage meant to stop inflation on a real one.
    n_strong = max(math.ceil(n * _STRONG_SHARE), min(n, 2))
    tiers = {c.id: HighlightTier.MAYBE for c in ordered if c.judgement}
    tops = strongs = 0
    for c in eligible:
        j = c.judgement
        assert j is not None
        kept = bool(taste and taste.direct.get(c.id))
        if "routine" in j.tags and not kept:
            continue  # the AI itself called it ordinary: never recommended
        s = short_score(c, mode, freq, taste, game)
        if tops < n_top and _clears_top(j, s):
            tiers[c.id] = HighlightTier.TOP
            tops += 1
        elif strongs < n_strong and _clears_strong(j, s):
            tiers[c.id] = HighlightTier.STRONG
            strongs += 1
    return tiers


def rank(
    candidates: list[HighlightCandidate],
    mode: EditingMode,
    limit: int | None = None,
    taste: TasteModel | None = None,
    game: str = "",
) -> list[RankedHighlight]:
    """Order every moment: greedy pick with a penalty for looking like one already
    picked, so the top of the list isn't five slices of one fight. Nothing is dropped
    here - `shortlist()` decides what a run cuts. `game` (plan 5.8) shifts scores by
    small per-game defaults; "" keeps the neutral scores (and SPHURA_SELECTION_V2=0
    always scores neutrally, plan section 10)."""
    if not selection_v2():
        game = ""
    freq = tag_frequencies(candidates)
    common = common_keys(candidates)
    # Moments the AI rejected go after every moment it accepted, whatever their signals
    rejected = [
        c
        for c in candidates
        if (c.judgement and not c.judgement.is_highlight) or (taste and taste.rejected(c))
    ]
    rejected_ids = {c.id for c in rejected}
    pool = {
        c.id: (c, short_score(c, mode, freq, taste, game))
        for c in candidates
        if c.id not in rejected_ids
    }
    picked: list[tuple[HighlightCandidate, float]] = []
    # Closest already-picked moment per candidate, updated once per pick (not recomputed)
    near: dict[str, float] = dict.fromkeys(pool, 0.0)
    story_seen = False
    while pool:

        def adjusted(k: str, seen: bool = story_seen) -> float:
            c, s = pool[k]
            first_story = _story_signal(c.judgement) and not seen
            return s - _DIVERSITY * near[k] + (_STORY_BONUS if first_story else 0.0)

        best_id = max(pool, key=adjusted)
        chosen = pool.pop(best_id)
        picked.append(chosen)
        story_seen = story_seen or _story_signal(chosen[0].judgement)
        for k, (c, _) in pool.items():
            near[k] = max(near[k], similarity(c, chosen[0], common))
    picked += sorted(
        ((c, short_score(c, mode, freq, taste, game)) for c in rejected), key=lambda cs: -cs[1]
    )
    # Rank everything first so tiers reflect the whole video, then cut to the limit
    tiers = assign_tiers([c for c, _ in picked], taste, mode, freq, game)
    order = {HighlightTier.TOP: 0, HighlightTier.STRONG: 1, HighlightTier.MAYBE: 2}
    picked.sort(key=lambda cs: order.get(tiers[cs[0].id], 3) if cs[0].id in tiers else 3)
    ranked = [RankedHighlight(i + 1, c, s, tiers.get(c.id)) for i, (c, s) in enumerate(picked)]
    return ranked[:limit] if limit is not None else ranked


def below_floor(r: RankedHighlight) -> bool:
    """Not good enough to post: the run stops here instead of padding to `top`."""
    return r.score < FLOOR


def shortlist_explained(
    ranked: list[RankedHighlight], top: int
) -> tuple[list[RankedHighlight], dict[str, str]]:
    """`shortlist` plus why each moment was taken or left behind (plan 5.9): one line
    per input candidate - the tier and arc of the chosen ones, the rule that stopped
    the rest (floor, duplicate arc, per-category/format cap, run already full)."""
    reasons: dict[str, str] = {r.candidate.id: "" for r in ranked}
    stop = ""

    def title_of(c: HighlightCandidate) -> str:
        j = c.judgement
        return (j.title if j else "") or "?"

    if top <= 0:
        return [], {rid: "not asked for (top=0)" for rid in reasons}
    if not selection_v2():
        # Plan section 10: pre-plan behaviour - the pool in rank order, no arc dedupe,
        # no category/format caps, no floor stop.
        picked_ids = {r.candidate.id for r in ranked[:top]}
        for r in ranked:
            reasons[r.candidate.id] = (
                "selected (SPHURA_SELECTION_V2=0: rank order only)"
                if r.candidate.id in picked_ids
                else "beyond the run's top (SPHURA_SELECTION_V2=0)"
            )
        return list(ranked[:top]), reasons
    common = common_keys([r.candidate for r in ranked])
    chosen: list[RankedHighlight] = []
    kept: list[HighlightCandidate] = []
    cats: dict[str, int] = {}
    fmts: dict[str, int] = {}
    for r in ranked:
        c, j = r.candidate, r.candidate.judgement
        if j is not None and below_floor(r):
            stop = f"stopped at the quality floor ({r.score:.2f} < {FLOOR:.2f})"
            break  # the list is in selection order: nothing below the floor is posted
        if len(chosen) >= top:
            stop = f"the run already has its {top} moments"
            break
        dup = next((k for k in kept if is_duplicate(c, k, common)), None)
        if dup is not None:
            reasons[c.id] = f"same arc as '{title_of(dup)}'"
            continue  # one clip per story/boss arc
        cat = j.category.value if j is not None and j.category is not None else None
        formats = list(j.formats) if j is not None else []
        cat_full = bool(cat and cats.get(cat, 0) >= MAX_PER_CATEGORY)
        fmt_full = next((f for f in formats if fmts.get(f, 0) >= MAX_PER_FORMAT), None)
        if cat_full or fmt_full:
            what = f"two '{cat}' moments" if cat_full else f"two '{fmt_full}' moments"
            reasons[c.id] = f"run cap of 2: already has {what}"
            continue
        chosen.append(r)
        kept.append(c)
        if cat:
            cats[cat] = cats.get(cat, 0) + 1
        for f in formats:
            fmts[f] = fmts.get(f, 0) + 1
        arc = sorted(arc_keys(c, common))
        tier = r.tier.name if r.tier is not None else "listed"
        reasons[c.id] = f"{tier} {r.score:.2f}" + (f", arc '{arc[0]}'" if arc else "")
    if stop:
        for rid, why in reasons.items():
            if not why:
                reasons[rid] = stop
    return chosen, reasons


def shortlist(ranked: list[RankedHighlight], top: int) -> list[RankedHighlight]:
    """What one run actually cuts: unique arcs only, at most two moments per category
    and per format, stopping at the quality floor. `top` is a maximum, never a target -
    a weak pool yields fewer Shorts, not padded ones. The caller's own filters (tier,
    taste, `include_maybe`) run before this; an explicit request for a moment (`only=`)
    bypasses it entirely, which is how a displaced duplicate stays reachable.
    `shortlist_explained` returns the same list with a reason per candidate."""
    return shortlist_explained(ranked, top)[0]
