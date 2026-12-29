"""Which treatments the user keeps. Read from the clips themselves: a directed shot whose
effect the user deleted counts against that treatment, one they left counts for it.

Nothing is stored apart from the clips, so the result is reproducible and can't drift."""

from __future__ import annotations

from typing import Any

MIN_SAMPLES = 4
REMOVED_SHARE = 0.6  # this many deleted: they don't want it
FLOOR_PER_10S = 2


def _present(treatment: str, effects: list[dict[str, Any]]) -> bool:
    for e in effects:
        t, f = e.get("type"), float(e.get("factor", 1.0))
        if treatment == "punch" and t == "punch":
            return True
        if treatment == "push_in" and t == "push":
            return True
        if treatment == "flash" and t == "flash":
            return True
        if treatment == "freeze" and t == "speed" and e.get("freeze"):
            return True
        if treatment == "slowmo_ramp" and t == "speed" and f < 0.95 and not e.get("freeze"):
            return True
        if treatment == "fast_forward" and t == "speed" and f > 1.05:
            return True
    return False


def observe(direction: dict[str, Any], effects: list[dict[str, Any]]) -> dict[str, list[int]]:
    """treatment -> [kept, removed] for one directed clip."""
    out: dict[str, list[int]] = {}
    for d in direction.get("decisions") or []:
        mine = [e for e in effects if e.get("ref") == d["id"]]
        for t in d.get("applied") or []:
            if t == "none":
                continue
            out.setdefault(t, [0, 0])[0 if _present(t, mine) else 1] += 1
    return out


def merge(parts: list[dict[str, list[int]]]) -> dict[str, list[int]]:
    total: dict[str, list[int]] = {}
    for p in parts:
        for t, (k, r) in p.items():
            cell = total.setdefault(t, [0, 0])
            cell[0] += k
            cell[1] += r
    return total


def disliked(stats: dict[str, list[int]]) -> list[str]:
    return sorted(
        t for t, (k, r) in stats.items()
        if k + r >= MIN_SAMPLES and r / (k + r) >= REMOVED_SHARE
    )  # fmt: skip


def budget(stats: dict[str, list[int]], base: int) -> int:
    """Hits per 10 s: one fewer for each hit treatment the user keeps deleting."""
    cut = sum(1 for t in disliked(stats) if t in ("punch", "flash"))
    return max(FLOOR_PER_10S, base - cut)
