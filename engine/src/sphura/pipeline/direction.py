"""The direction of an edit: what was chosen for each shot, and why.

A Direction is stored beside the clip (`clip.publish["direction"]`), never inside the effect
dicts, because the editor rebuilds those from a fixed parameter list. Effects carry only a
`ref` ("s3") that points at the decision for their shot. Everything here is deterministic:
the same screenplay always yields the same Direction and fingerprint."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any

from sphura.pipeline.screenplay import Card, Screenplay, Shot

RULES_VERSION = 1
TREATMENTS = ("freeze", "slowmo_ramp", "punch", "push_in", "fast_forward", "flash", "none")
ACCENTS = ("punch", "flash", "freeze")  # the hits the grammar budgets


@dataclass(slots=True)
class Decision:
    id: str  # "s3": the shot, and the `ref` its effects carry
    shot: int
    treatment: str  # the strongest treatment on the shot
    applied: list[str]  # every treatment on the shot
    rule_id: str  # the recipe or rule that chose it
    why: str
    features: dict[str, Any] = field(default_factory=dict)
    rejected: list[tuple[str, str]] = field(default_factory=list)  # (treatment, reason)


@dataclass(slots=True)
class Direction:
    key: str
    seed: int
    game: str = ""
    rules_version: int = RULES_VERSION
    revision: int = 0
    parent: str = ""  # the clip this one was revised from
    decisions: list[Decision] = field(default_factory=list)
    fingerprint: str = ""
    screenplay: dict[str, Any] = field(default_factory=dict)
    review: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def treatments_of(s: Shot) -> list[str]:
    out: list[str] = []
    if s.freezes:
        out.append("freeze")
    if s.ramps:
        out.append("slowmo_ramp")
    if s.punches:
        out.append("punch")
    if s.pushes:
        out.append("push_in")
    if s.speed > 1.05:
        out.append("fast_forward")
    if s.flashes:
        out.append("flash")
    return out or ["none"]


def decide(i: int, s: Shot, rule_id: str, why: str = "") -> Decision:
    applied = treatments_of(s)
    return Decision(
        id=f"s{i}", shot=i, treatment=applied[0], applied=applied, rule_id=rule_id,
        why=why or f"{' + '.join(applied)} on {s.b - s.a:.1f} s of the {rule_id} idea",
        features={"len_s": round(s.b - s.a, 2), "speed": round(s.speed, 2),
                  "hits": len(s.punches) + len(s.freezes) + len(s.flashes),
                  "cards": len(s.cards)},
    )  # fmt: skip


def fingerprint(key: str, seed: int, sequence: list[str]) -> str:
    raw = f"{RULES_VERSION}:{key}:{seed}:{','.join(sequence)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def build(
    sp: Screenplay, game: str = "", notes: dict[int, list[tuple[str, str]]] | None = None
) -> Direction:
    """The Direction of a screenplay. `notes` maps a shot to treatments the grammar rejected."""
    notes = notes or {}
    decisions = []
    for i, s in enumerate(sp.shots):
        d = decide(i, s, sp.key)
        d.rejected = list(notes.get(i, []))
        decisions.append(d)
    return Direction(
        key=sp.key, seed=sp.seed, game=game, decisions=decisions,
        fingerprint=fingerprint(sp.key, sp.seed, [d.treatment for d in decisions]),
        screenplay=asdict(sp),
    )  # fmt: skip


def screenplay_of(raw: dict[str, Any]) -> Screenplay:
    """Rebuild a Screenplay from its stored dict (tuples come back from JSON as lists)."""
    shots = []
    for s in raw["shots"]:
        shots.append(Shot(
            a=s["a"], b=s["b"], speed=s["speed"],
            ramps=[(a, b, f) for a, b, f in s["ramps"]], freezes=list(s["freezes"]),
            punches=[(a, z, bool(k)) for a, z, k in s["punches"]],
            pushes=[(a, b, z) for a, b, z in s["pushes"]], flashes=list(s["flashes"]),
            sfx=[(a, k, g) for a, k, g in s["sfx"]], cards=[Card(**c) for c in s["cards"]],
            fx=[dict(e) for e in s["fx"]],
        ))  # fmt: skip
    keep = {k: v for k, v in raw.items() if k != "shots"}
    return Screenplay(shots=shots, **keep)


def view(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the editor shows: the decisions by id, without the stored screenplay."""
    if not raw:
        return None
    return {
        "key": raw.get("key"), "revision": raw.get("revision", 0),
        "fingerprint": raw.get("fingerprint"),
        "decisions": {d["id"]: d for d in raw.get("decisions") or []},
    }  # fmt: skip


def locked_shots(effects: list[dict[str, Any]]) -> set[int]:
    """Shots the user has touched: an effect they own that points at the shot. Revisions
    never change these."""
    out: set[int] = set()
    for e in effects:
        ref = str(e.get("ref") or "")
        if e.get("owner") == "user" and ref.startswith("s") and ref[1:].isdigit():
            out.add(int(ref[1:]))
    return out
