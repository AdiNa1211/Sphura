"""Match the moments of an old analysis to those of a fresh one.

A re-analysis gives every moment a new id. Clips and queue items follow their moment only
when the match is unique; anything doubtful stays as it is rather than being guessed.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Literal

STRONG_IOU = 0.5

Verdict = Literal["mapped", "ambiguous", "gone"]


@dataclass(frozen=True, slots=True)
class Span:
    id: str
    start_s: float
    end_s: float
    peak_s: float


@dataclass(frozen=True, slots=True)
class Match:
    verdict: Verdict
    new_id: str | None = None


def _iou(a: Span, b: Span) -> float:
    inter = min(a.end_s, b.end_s) - max(a.start_s, b.start_s)
    if inter <= 0:
        return 0.0
    union = (a.end_s - a.start_s) + (b.end_s - b.start_s) - inter
    return inter / union if union > 0 else 0.0


def match_spans(old: list[Span], new: list[Span]) -> dict[str, Match]:
    """Per old moment: `mapped` to exactly one new moment (same overlap, peak inside, and
    nobody else claims it), `ambiguous` (some overlap but no unique match), or `gone`
    (no overlap at all)."""
    strong = {o.id: [n for n in new if _iou(o, n) >= STRONG_IOU] for o in old}
    claims = Counter(n.id for found in strong.values() for n in found)
    out: dict[str, Match] = {}
    for o in old:
        found = strong[o.id]
        if (
            len(found) == 1
            and claims[found[0].id] == 1
            and found[0].start_s <= o.peak_s <= found[0].end_s
        ):
            out[o.id] = Match("mapped", found[0].id)
        elif found or any(_iou(o, n) > 0 for n in new):
            out[o.id] = Match("ambiguous")
        else:
            out[o.id] = Match("gone")
    return out
