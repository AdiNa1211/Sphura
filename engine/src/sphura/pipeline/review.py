"""Review a rendered draft against its direction, and revise the screenplay deterministically.

`findings` turns measures (see application/shortcheck) into findings tied to shots. `revise`
fixes what can be fixed by editing the screenplay: drop or trim a dead shot, thin a busy cut.
Shots the user has touched are never changed. Same inputs, same output."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any

from sphura.pipeline import grammar
from sphura.pipeline.screenplay import MIN_SHOT_S, Screenplay, Shot

BUSY_PER_10S = 5.0  # more hits than this per 10 s reads as noise
EDGE_S = 0.6  # a dead stretch this close to a shot's edge is trimmed, not the whole shot
MAX_REVISIONS = 2
LATE_ACCENT_S = 3.0
DEAD_AIR_WATCH = 0.2


@dataclass(slots=True)
class Finding:
    kind: str  # dead_picture | busy | late_accent | dead_air
    severity: str  # fix | watch
    detail: str
    shot: int | None = None
    t_s: float = 0.0  # in the finished video
    end_s: float = 0.0
    fixable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _shot_at(bounds: list[tuple[float, float]], a: float, b: float) -> int | None:
    best, who = 0.0, None
    for i, (x, y) in enumerate(bounds):
        o = min(b, y) - max(a, x)
        if o > best:
            best, who = o, i
    return who


def _density(sp: Screenplay) -> float:
    hits = sum(len(s.punches) + len(s.freezes) + len(s.flashes) for s in sp.shots)
    return hits / max(sp.duration_s(), 1.0) * 10


def findings(
    measures: dict[str, Any], bounds: list[tuple[float, float]], sp: Screenplay
) -> list[Finding]:
    out: list[Finding] = []
    for a, b, kind in measures.get("dead_spans") or []:
        out.append(Finding("dead_picture", "fix", f"{kind} picture {a:.1f}-{b:.1f} s",
                           _shot_at(bounds, a, b), a, b, True))  # fmt: skip
    d = _density(sp)
    if d > BUSY_PER_10S:
        out.append(Finding("busy", "watch", f"{d:.1f} hits per 10 s", fixable=True))
    fa = measures.get("first_accent_s")
    if fa is None or fa > LATE_ACCENT_S:
        out.append(Finding("late_accent", "watch", "nothing lands in the first 3 s"))
    if (measures.get("dead_air_share") or 0.0) > DEAD_AIR_WATCH:
        out.append(Finding("dead_air", "watch", "long silent and still stretches"))
    return out


def _prune(s: Shot) -> None:
    """Drop what the trim left outside the shot."""

    def inside(t: float) -> bool:
        return bool(s.a - 1e-6 <= t <= s.b + 1e-6)

    s.punches = [p for p in s.punches if inside(p[0])]
    s.flashes = [t for t in s.flashes if inside(t)]
    s.freezes = [t for t in s.freezes if inside(t)]
    s.sfx = [x for x in s.sfx if inside(x[0])]
    s.cards = [c for c in s.cards if inside(c.at)]
    s.ramps = [r for r in s.ramps if r[1] > s.a and r[0] < s.b]
    s.pushes = [p for p in s.pushes if p[1] > s.a and p[0] < s.b]
    s.fx = [e for e in s.fx if inside(e.get("t", e.get("t0", s.a)))]


def revise(
    sp: Screenplay,
    fs: list[Finding],
    bounds: list[tuple[float, float]],
    to_src: Callable[[int, float], float],
    locked: set[int],
) -> tuple[Screenplay, list[str], list[str]]:
    """Returns (screenplay, what was done, what was left alone and why). Works on a copy."""
    new = deepcopy(sp)
    done: list[str] = []
    left: list[str] = []
    drop: set[int] = set()
    for f in sorted((f for f in fs if f.kind == "dead_picture"), key=lambda x: -(x.shot or 0)):
        i = f.shot
        if i is None or i in drop:
            continue
        if i in locked:
            left.append(f"shot {i}: you edited it, so it was left as is ({f.detail})")
            continue
        x, y = bounds[i]
        o = min(f.end_s, y) - max(f.t_s, x)
        s = new.shots[i]
        if o >= 0.5 * (y - x):
            drop.add(i)
            done.append(f"shot {i}: dropped, it is mostly {f.detail}")
        elif f.t_s - x < EDGE_S:
            s.a = round(to_src(i, min(f.end_s, y)), 3)
            done.append(f"shot {i}: trimmed the start ({f.detail})")
        elif y - f.end_s < EDGE_S:
            s.b = round(to_src(i, max(f.t_s, x)), 3)
            done.append(f"shot {i}: trimmed the end ({f.detail})")
        else:
            left.append(f"shot {i}: dead stretch in the middle, left as is ({f.detail})")
        if s.b - s.a < MIN_SHOT_S:
            drop.add(i)
        _prune(s)
    new.shots = [s for i, s in enumerate(new.shots) if i not in drop]
    if any(f.kind == "busy" for f in fs):
        before = _density(new)
        grammar.treat(new, per_10s=2)
        done.append(f"thinned hits from {before:.1f} to {_density(new):.1f} per 10 s")
    return new, done, left
