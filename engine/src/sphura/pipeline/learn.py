"""What published Shorts say about the edits behind them (P8).

This is description with error bars, not proof. Twenty Shorts is the least that can say
anything, one channel is one audience, and a feature that goes with better numbers may
not be the cause. Every figure carries its sample size and a 95% interval, and a
comparison is only drawn when both groups have enough Shorts and the interval for the
difference excludes zero."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

MIN_SHORTS = 20  # per group; below this a comparison is not drawn
MIN_VIEWS = 100  # a Short with fewer views is too noisy to count
WATCH_DAYS = 28
BOOT = 2000
SEED = 7
NOTE = (
    "Description with intervals, not proof of a trend: one channel, small samples, and "
    "a feature that goes with better numbers may not be the cause. Not a view prediction."
)
FEATURES = ("style", "aspect", "teaser", "music", "hook_text", "captions", "length")


@dataclass(frozen=True, slots=True)
class Outcome:
    """One Short at its latest snapshot (features were frozen when it was first measured)."""

    id: str
    features: dict[str, str]
    views: int
    engaged_views: int | None
    avg_view_pct: float | None
    shares: int
    subs_gained: int


@dataclass(slots=True)
class Group:
    value: str
    n: int
    views: int
    avg_view_pct: tuple[float, float, float] | None = None  # mean, low, high
    engaged_rate: tuple[float, float, float] | None = None  # pooled over views, Wilson 95%
    shares_per_1k: float | None = None
    items: list[Outcome] = field(default_factory=list, repr=False)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float, float]:
    if n <= 0:
        return 0.0, 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0.0, centre - half), min(1.0, centre + half)


def boot_mean(x: list[float]) -> tuple[float, float, float]:
    a = np.asarray(x, float)
    rng = np.random.default_rng(SEED)
    means = rng.choice(a, (BOOT, len(a)), replace=True).mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(a.mean()), float(lo), float(hi)


def boot_diff(x: list[float], y: list[float]) -> tuple[float, float, float]:
    a, b = np.asarray(x, float), np.asarray(y, float)
    rng = np.random.default_rng(SEED)
    d = rng.choice(a, (BOOT, len(a))).mean(axis=1) - rng.choice(b, (BOOT, len(b))).mean(axis=1)
    lo, hi = np.percentile(d, [2.5, 97.5])
    return float(a.mean() - b.mean()), float(lo), float(hi)


def usable(items: list[Outcome]) -> list[Outcome]:
    return [o for o in items if o.views >= MIN_VIEWS]


def group_by(items: list[Outcome], feature: str) -> list[Group]:
    buckets: dict[str, list[Outcome]] = {}
    for o in items:
        buckets.setdefault(o.features.get(feature, "unknown"), []).append(o)
    out = []
    for value, rows in sorted(buckets.items()):
        pct = [o.avg_view_pct for o in rows if o.avg_view_pct is not None]
        eng = [o for o in rows if o.engaged_views is not None]
        views = sum(o.views for o in rows)
        g = Group(value, len(rows), views, items=rows)
        if len(pct) >= 2:
            g.avg_view_pct = boot_mean(pct)
        if eng:
            g.engaged_rate = wilson(
                sum(o.engaged_views or 0 for o in eng), sum(o.views for o in eng)
            )
        if views:
            g.shares_per_1k = round(1000 * sum(o.shares for o in rows) / views, 2)
        out.append(g)
    return out


def compare(groups: list[Group]) -> dict[str, Any]:
    """The two largest groups of a feature against each other, if the data allows it."""
    big = sorted(groups, key=lambda g: -g.n)[:2]
    if len(big) < 2 or min(g.n for g in big) < MIN_SHORTS:
        need = max(0, MIN_SHORTS - (min(g.n for g in big) if len(big) == 2 else 0))
        return {"verdict": "not enough Shorts", "needs_at_least": MIN_SHORTS, "short_by": need}
    a, b = big
    x = [o.avg_view_pct for o in a.items if o.avg_view_pct is not None]
    y = [o.avg_view_pct for o in b.items if o.avg_view_pct is not None]
    if min(len(x), len(y)) < MIN_SHORTS:
        return {"verdict": "not enough Shorts with a watch-percentage",
                "needs_at_least": MIN_SHORTS}  # fmt: skip
    diff, lo, hi = boot_diff(x, y)
    clear = lo > 0 or hi < 0
    return {
        "verdict": "interval excludes zero" if clear else "inconclusive",
        "a": a.value, "b": b.value, "avg_view_pct_diff": round(diff, 1),
        "ci95": [round(lo, 1), round(hi, 1)], "n": [len(x), len(y)],
    }  # fmt: skip


def report(outcomes: list[Outcome]) -> dict[str, Any]:
    keep = usable(outcomes)
    feats = {}
    for f in FEATURES:
        gs = group_by(keep, f)
        feats[f] = {
            "groups": [_view(g) for g in gs],
            "comparison": compare(gs),
        }
    return {
        "note": NOTE,
        "shorts_measured": len(outcomes),
        "shorts_counted": len(keep),
        "excluded_under_views": MIN_VIEWS,
        "excluded": len(outcomes) - len(keep),
        "minimum_shorts": MIN_SHORTS,
        "enough": len(keep) >= MIN_SHORTS,
        "features": feats,
    }


def _r(t: tuple[float, float, float] | None, nd: int = 3) -> list[float] | None:
    return None if t is None else [round(v, nd) for v in t]


def _view(g: Group) -> dict[str, Any]:
    return {
        "value": g.value, "n": g.n, "views": g.views,
        "avg_view_pct": _r(g.avg_view_pct, 1), "engaged_rate": _r(g.engaged_rate),
        "shares_per_1k_views": g.shares_per_1k,
    }  # fmt: skip
