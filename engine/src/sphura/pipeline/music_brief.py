"""What a Short needs from its music, read from what SPHURA already knows about it."""

from __future__ import annotations

from dataclasses import dataclass

from sphura.domain.models import AIJudgement, Clip
from sphura.pipeline.fx_context import classify

# Moment kind -> the music mood it wants
MOODS = {
    "finisher": "boss", "clutch": "combat", "explosion": "combat", "death": "dark",
    "funny": "light", "story": "story", "action": "combat",
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Brief:
    mood: str  # boss | combat | dark | light | story
    intensity: float  # 0-10
    bpm_lo: int
    bpm_hi: int
    length_s: float
    key_hit_s: float | None  # in the Short
    dialogue_share: float  # 0-1 of the Short with speech
    style: str
    summary: str


def build(
    clip: Clip,
    judgement: AIJudgement | None,
    spoken: list[tuple[float, float]],
    key_hit_s: float | None,
) -> Brief:
    kind = classify(judgement)
    mood = MOODS.get(kind, "combat")
    if judgement is not None and "boss" in " ".join(judgement.tags).lower():
        mood = "boss"
    total = max(clip.output_duration_s, 1.0)
    cuts = [s.duration_s for s in clip.segments] or [total]
    avg_cut = sum(cuts) / len(cuts)
    intensity = float(getattr(judgement, "intensity", 0) or 0) if judgement else 0.0
    if intensity <= 0:
        intensity = 6.5 if mood in ("boss", "combat") else 4.0
    fast = avg_cut < 4.0 or intensity >= 7.5
    lo, hi = (135, 175) if fast else (105, 150)
    if mood == "story":
        lo, hi = 80, 125
    elif mood == "light":
        lo, hi = 100, 135
    talk = sum(min(b, total) - max(a, 0.0) for a, b in spoken if b > a)
    share = min(1.0, max(0.0, talk / total))
    what = (judgement.what_happens if judgement else "") or kind
    return Brief(
        mood=mood, intensity=min(10.0, intensity), bpm_lo=lo, bpm_hi=hi, length_s=total,
        key_hit_s=key_hit_s, dialogue_share=share, style=clip.style,
        summary=f"{mood} moment, {total:.0f} s, {lo}-{hi} BPM wanted: {what}"[:200],
    )  # fmt: skip


def as_prompt(b: Brief, game: str | None, what: str) -> str:
    drop = f"; key hit at {b.key_hit_s:.1f}s" if b.key_hit_s is not None else ""
    return (
        f"Game: {game or 'unknown'}\nMoment: {what}\nMood: {b.mood}, intensity "
        f"{b.intensity:.0f}/10\nShort: {b.length_s:.0f}s, style {b.style}{drop}\n"
        f"Speech over {b.dialogue_share * 100:.0f}% of it\nWanted tempo: {b.bpm_lo}-{b.bpm_hi} BPM"
    )
