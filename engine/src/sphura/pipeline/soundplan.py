"""The sound plan of a screenplay: a breath of quiet before the big hit, and a low layer under it.

Works on the screenplay (recording time) and only uses what the renderer already does: `sfx`
effects, and `duck` effects that dip the game audio. Deterministic from the seed."""

from __future__ import annotations

import random

from sphura.pipeline.screenplay import Screenplay, Shot

BREATH_S = 0.4  # the game dips this long before the impact, then the hit lands on the quiet
BREATH_DB = 10.0
FREEZE_BREATH_DB = 8.0
LAYER_GAIN_DB = -14.0
GAIN_JITTER_DB = 1.5


def _impact(s: Shot) -> tuple[float, bool] | None:
    """The strongest hit of a shot: (recording time, is it a big one)."""
    if s.freezes:
        return s.freezes[0], True
    shaken = [p for p in s.punches if p[2]]
    if shaken:
        return shaken[-1][0], True
    if s.punches:
        return s.punches[-1][0], False
    return None


def _dip(s: Shot, t: float, db: float) -> None:
    a = max(s.a, t - BREATH_S)
    if t - a >= 0.15 and not any(e.get("type") == "duck" and abs(e["t1"] - t) < 0.1 for e in s.fx):
        s.fx.append({"type": "duck", "t0": round(a, 3), "t1": round(t, 3), "db": db})


def plan(sp: Screenplay) -> list[str]:
    """Add the breath and the layer in place. Returns what was added, as plain lines."""
    rng = random.Random(f"{sp.key}:{sp.seed}:sound")
    notes: list[str] = []
    last = len(sp.shots) - 1
    for i, s in enumerate(sp.shots):
        s.sfx = [(t, k, round(g + rng.uniform(-GAIN_JITTER_DB, GAIN_JITTER_DB), 1))
                 if k == "hit" else (t, k, g) for t, k, g in s.sfx]  # fmt: skip
        hit = _impact(s)
        if hit is None:
            continue
        t, big = hit
        if s.freezes:
            _dip(s, t, FREEZE_BREATH_DB)
            notes.append(f"shot {i}: quiet breath before the freeze")
        elif i == last and big:
            _dip(s, t, BREATH_DB)
            notes.append(f"shot {i}: quiet breath before the payoff hit")
        if i == last and big and not any(k == "boom" and abs(x - t) < 0.3 for x, k, _ in s.sfx):
            s.sfx.append((t, "boom", LAYER_GAIN_DB))
            notes.append(f"shot {i}: low boom layered under the payoff")
    return notes
