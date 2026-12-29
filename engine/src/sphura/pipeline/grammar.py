"""The editing grammar: how many accents a cut can carry, and which ones to refuse.

It runs on a screenplay (recording time) before it is compiled. Deterministic: the same
screenplay always gives the same result. Doing nothing is a real choice: a hit that would
crowd the cut is removed and the reason is kept, so the Direction can say why."""

from __future__ import annotations

from dataclasses import dataclass

from sphura.pipeline.screenplay import Screenplay, Shot

BUDGET_PER_10S = 5  # most hits (punch, flash) a stretch of 10 s of finished video may carry
MIN_GAP_S = 0.4  # least time between two hits
SFX_PAIR_S = 0.15  # a hit sound this close to a removed hit goes with it
RIDE_S = 0.2  # a flash this close to a punch rides with it
MIN_SHOTS = 2
MIN_LENGTH_S = 6.0
MAX_SAME_RUN = 2  # the same strongest treatment on this many shots in a row, no more


@dataclass(slots=True)
class Hit:
    shot: int
    kind: str  # punch | flash
    index: int  # position in the shot's list
    t: float  # recording time
    out_s: float  # time in the finished video, from the shots' speeds
    rank: float  # higher is kept first


def refuse(sp: Screenplay) -> str:
    """Why this is not worth making; empty when it is."""
    if len(sp.shots) < MIN_SHOTS:
        return "not enough good footage: fewer than two usable shots"
    if sp.duration_s() < MIN_LENGTH_S:
        return f"not enough good footage: only {sp.duration_s():.1f} s of it"
    return ""


def _hits(sp: Screenplay) -> list[Hit]:
    out: list[Hit] = []
    start = 0.0
    last = len(sp.shots) - 1
    for i, s in enumerate(sp.shots):
        sp_ = s.speed or 1.0
        bonus = 3.0 if i == last else 0.0  # the payoff keeps its hits
        for k, (t, z, shake) in enumerate(s.punches):
            rank = 2.0 + (1.0 if shake else 0.0) + min(z - 1.0, 0.5) + bonus
            out.append(Hit(i, "punch", k, t, start + (t - s.a) / sp_, rank))
        for k, t in enumerate(s.flashes):
            if any(abs(t - p[0]) < RIDE_S for p in s.punches):
                continue  # a flash on a punch is one accent, not two
            out.append(Hit(i, "flash", k, t, start + (t - s.a) / sp_, 1.0 + bonus))
        start += (s.b - s.a) / sp_
    return out


def treat(sp: Screenplay, per_10s: int = BUDGET_PER_10S) -> dict[int, list[tuple[str, str]]]:
    """Apply the budget and the gap rule in place. Returns, per shot, what was refused."""
    hits = _hits(sp)
    kept: list[Hit] = []
    refused: dict[int, list[tuple[str, str]]] = {}
    drop: dict[tuple[int, str], set[int]] = {}
    for h in sorted(hits, key=lambda x: (-x.rank, x.out_s)):
        near = [k for k in kept if abs(k.out_s - h.out_s) < 5.0]
        reason = ""
        if len(near) >= per_10s:
            reason = f"over budget: {per_10s} hits per 10 s"
        elif any(abs(k.out_s - h.out_s) < MIN_GAP_S for k in kept):
            reason = f"too close to another hit (< {MIN_GAP_S} s)"
        if reason:
            drop.setdefault((h.shot, h.kind), set()).add(h.index)
            refused.setdefault(h.shot, []).append((h.kind, reason))
        else:
            kept.append(h)
    for (si, kind), idx in drop.items():
        s = sp.shots[si]
        gone = [s.punches[k][0] if kind == "punch" else s.flashes[k] for k in idx]
        if kind == "punch":
            s.punches = [p for k, p in enumerate(s.punches) if k not in idx]
            s.flashes = [f for f in s.flashes if not any(abs(f - t) < RIDE_S for t in gone)]
        else:
            s.flashes = [f for k, f in enumerate(s.flashes) if k not in idx]
        left = [p[0] for p in s.punches] + list(s.flashes)
        s.sfx = [
            x for x in s.sfx
            if not (
                x[1] == "hit"
                and any(abs(x[0] - t) < SFX_PAIR_S for t in gone)
                and not any(abs(x[0] - t) < SFX_PAIR_S for t in left)
            )
        ]  # fmt: skip
    _vary(sp, refused)
    return refused


def _strongest(s: Shot) -> str:
    if s.freezes:
        return "freeze"
    if s.ramps:
        return "slowmo_ramp"
    if s.punches:
        return "punch"
    if s.pushes:
        return "push_in"
    return "none"


def _vary(sp: Screenplay, refused: dict[int, list[tuple[str, str]]]) -> None:
    """The same strongest treatment on a third shot in a row loses its shake."""
    run = 0
    prev = ""
    for i, s in enumerate(sp.shots):
        t = _strongest(s)
        run = run + 1 if t == prev and t != "none" else 1
        prev = t
        if run > MAX_SAME_RUN and t == "punch" and i != len(sp.shots) - 1:
            s.punches = [(a, z, False) for a, z, _ in s.punches]
            refused.setdefault(i, []).append(("shake", "same treatment three shots running"))
