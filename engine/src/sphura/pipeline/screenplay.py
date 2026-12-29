"""A screenplay: the creative idea written as shots, and its compiler.

A recipe (or the LLM director) writes shots in recording time: which stretch, how fast, where
to punch in, freeze, flash, sound and caption. `compile_into` turns that into the ordinary edit
list of a Clip (parts, effects, text), so everything stays editable in the timeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sphura.domain.models import Clip, TextOverlay, TimeRange
from sphura.pipeline.effects import PUNCH_S, STYLE_VERSION
from sphura.pipeline.fx_context import filter_off, fx_off_of
from sphura.pipeline.sfx import SOUNDS

MIN_SHOT_S = 0.4
MIN_PIECE_S = 0.05  # the renderer ignores shorter speed pieces
FREEZE_HOLD_S = 0.6
MAX_SHORT_S = 58.0


@dataclass(slots=True)
class Card:
    """On-screen text. `at` is a recording time, `dur` is seconds of finished video."""

    text: str
    at: float
    dur: float = 1.4
    style: str = "caps"  # caps | hook | plain
    y: float | None = None
    size: float = 1.0
    color: str = ""


@dataclass(slots=True)
class Line:
    """One narrated line. `at` is where it starts in the finished video."""

    at: float
    text: str
    mood: str = ""


@dataclass(slots=True)
class Sound:
    """An audio file laid under the finished video; it lands on the editor's own tracks."""

    at: float  # seconds of finished video
    path: str
    name: str
    dur_s: float
    file_s: float  # length of the whole file
    gain_db: float = 0.0
    fade_out_s: float = 0.0


@dataclass(slots=True)
class Shot:
    """One stretch of the recording. Every time inside is a recording time."""

    a: float
    b: float
    speed: float = 1.0  # the whole shot, except the ramps
    ramps: list[tuple[float, float, float]] = field(default_factory=list)  # (from, to, factor)
    freezes: list[float] = field(default_factory=list)
    punches: list[tuple[float, float, bool]] = field(default_factory=list)  # (at, zoom, shake)
    pushes: list[tuple[float, float, float]] = field(default_factory=list)  # (from, to, zoom)
    flashes: list[float] = field(default_factory=list)
    sfx: list[tuple[float, str, float]] = field(default_factory=list)  # (at, kind, gain_db)
    cards: list[Card] = field(default_factory=list)
    fx: list[dict[str, Any]] = field(default_factory=list)  # {"type", "t"|"t0"+"t1", ...}
    gain_db: float = 0.0  # the game's volume in this shot
    tin: dict[str, Any] | None = None  # transition into this shot (see pipeline.transitions)


@dataclass(slots=True)
class Screenplay:
    key: str  # the idea: slowburn | grief | replay | trailer | countdown | wildcard
    name: str
    logline: str  # the concept in one line: what the viewer gets and why it works
    shots: list[Shot]
    format: str = "short"  # short | video
    title: str = ""
    description: str = ""
    fit: float = 0.5  # 0-1: how well this recording suits the idea
    seed: int = 0
    why: list[str] = field(default_factory=list)  # the editing decisions, plainly
    music: str = ""  # a mood for the score (the editor's music panel can use it)
    lines: list[Line] = field(default_factory=list)  # narration, spoken over the shots
    sounds: list[Sound] = field(default_factory=list)
    voice: str = ""  # story | gamer: which narrator suits it
    fx_off: list[str] | None = None  # this edit's own effect switches; None = the defaults

    def duration_s(self) -> float:
        return sum(max(s.b - s.a, 0.0) / (s.speed or 1.0) for s in self.shots)

    def card(self) -> dict[str, Any]:
        return {"key": self.key, "name": self.name, "logline": self.logline,
                "format": self.format, "title": self.title, "fit": round(self.fit, 2),
                "seed": self.seed, "why": self.why, "music": self.music,
                "duration_s": round(self.duration_s(), 1), "shots": len(self.shots)}  # fmt: skip


def fit_to(sp: Screenplay, duration_s: float, limit: float = MAX_SHORT_S) -> Screenplay:
    """Clamp shots to the recording and drop the weakest from the middle until a Short fits."""
    shots = []
    for s in sp.shots:
        s.a, s.b = max(0.0, s.a), min(duration_s, s.b)
        if s.b - s.a >= MIN_SHOT_S:
            shots.append(s)
    sp.shots = shots
    while sp.format == "short" and len(sp.shots) > 3 and sp.duration_s() > limit:
        del sp.shots[len(sp.shots) // 2]
    return sp


def _pieces(
    a: float, b: float, speed: float, ramps: list[tuple[float, float, float]]
) -> list[tuple[float, float, float]]:
    out: list[tuple[float, float, float]] = []
    t = a
    for r0, r1, f in sorted(ramps):
        r0, r1 = max(r0, t), min(r1, b)
        if r1 - r0 < MIN_PIECE_S:
            continue
        if r0 - t >= MIN_PIECE_S and speed != 1.0:
            out.append((t, r0, speed))
        out.append((r0, r1, f))
        t = r1
    if b - t >= MIN_PIECE_S and speed != 1.0:
        out.append((t, b, speed))
    return out


def compile_into(clip: Clip, sp: Screenplay) -> None:
    """Fill the clip's parts, effects and text from the screenplay."""
    fx: list[dict[str, Any]] = [{"type": "style", "version": STYLE_VERSION}]
    cards: list[tuple[float, Card]] = []
    clip.segments = [TimeRange(s.a, s.b) for s in sp.shots]
    if any(s.gain_db or s.tin for s in sp.shots):
        clip.segment_audio = [
            {"gain_db": s.gain_db, "mute": False} | ({"tin": s.tin} if s.tin else {})
            for s in sp.shots
        ]
    body = 0.0
    for si, s in enumerate(sp.shots):
        first = len(fx)

        def at(t: float, s: Shot = s, body: float = body) -> float:
            return round(body + min(max(t, s.a), s.b) - s.a, 3)

        ramps = list(s.ramps)
        for t in s.freezes:
            ramps.append((t, t + MIN_PIECE_S, MIN_PIECE_S / FREEZE_HOLD_S))
        for t0, t1, f in _pieces(s.a, s.b, s.speed, ramps):
            e: dict[str, Any] = {"type": "speed", "start_s": at(t0), "end_s": at(t1),
                                 "factor": round(f, 3)}  # fmt: skip
            if any(abs(t0 - t) < 1e-6 and f == MIN_PIECE_S / FREEZE_HOLD_S for t in s.freezes):
                e["freeze"] = True
            fx.append(e)
        for t in s.freezes:
            fx.append({"type": "flash", "t_s": at(t), "dur_s": 0.08})
        for t, z, shake in s.punches:
            fx.append({"type": "punch", "t_s": at(t), "zoom": z, "dur_s": PUNCH_S,
                       "shake": shake})  # fmt: skip
        for t0, t1, z in s.pushes:
            fx.append({"type": "push", "start_s": at(t0), "end_s": at(t1), "zoom": z})
        for t in s.flashes:
            fx.append({"type": "flash", "t_s": at(t), "dur_s": 0.1})
        for t, kind, gain in s.sfx:
            if kind in SOUNDS:
                fx.append({"type": "sfx", "kind": kind, "t_s": at(t), "gain_db": gain})
        for raw in s.fx:
            e = {k: v for k, v in raw.items() if k not in ("t", "t0", "t1")}
            if "t" in raw:
                e["t_s"] = at(raw["t"])
            if "t0" in raw:
                e["start_s"], e["end_s"] = at(raw["t0"]), at(raw["t1"])
            fx.append(e)
        for e in fx[first:]:
            e["ref"] = f"s{si}"
        cards += [(at(c.at), c) for c in s.cards]
        body += s.b - s.a
    off = sp.fx_off if sp.fx_off is not None else fx_off_of(clip.publish)
    clip.effects = filter_off(fx, off)
    clip.overlays = []
    for t, c in sorted(cards, key=lambda x: x[0]):
        start = round(clip.to_output_time(t), 2)
        clip.overlays.append(TextOverlay(c.text, start, round(start + c.dur, 2), c.style,
                                         c.y, c.size, c.color))  # fmt: skip
