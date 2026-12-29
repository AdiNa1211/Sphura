"""The cutter's pass: small corrections an experienced editor makes to any cut.

It runs on a screenplay before the grammar and the sound plan. It never adds an effect; it
moves cut points so that nobody is interrupted mid-sentence and nothing waits before the first
action. Each change is explained, so the Direction can show why."""

from __future__ import annotations

from sphura.pipeline.screenplay import Screenplay, Shot
from sphura.pipeline.story import Bible

RUN_OVER_S = 1.4  # a cut may move this far to let a sentence finish
RUN_IN_S = 0.9  # and this far back to catch its first word
PAD_S = 0.12
HOOK_S = 2.6  # the first shot has to be doing something by now
CALM = 0.8  # motion under this share of the stream's median is waiting
FAST = 1.5
TURN = {"type": "black", "dur": 0.35}


def _events(s: Shot) -> list[float]:
    """Every instant the shot is there for."""
    return sorted([p[0] for p in s.punches] + s.freezes + s.flashes + [x[0] for x in s.sfx]
                  + [c.at for c in s.cards] + [r[0] for r in s.ramps])  # fmt: skip


def _on_a_grid(sp: Screenplay) -> bool:
    """Shots of one length were cut to a beat; moving one cut would break it."""
    long = [s.b - s.a for s in sp.shots]
    return len(long) >= 4 and max(long) - min(long) < 0.06


def _finish_sentences(sp: Screenplay, b: Bible) -> list[str]:
    notes: list[str] = []
    if _on_a_grid(sp):
        return notes
    for i, s in enumerate(sp.shots):
        if s.speed != 1.0:  # sped-up speech is texture, not a sentence
            continue
        after = sp.shots[i + 1].a if i + 1 < len(sp.shots) else b.duration_s
        for x, y, _ in b.speech:
            if x < s.b < y and y + PAD_S - s.b <= RUN_OVER_S:
                end = min(y + PAD_S, after) if after > s.b else y + PAD_S
                if end > s.b:
                    s.b = round(end, 3)
                    notes.append(f"shot {i}: held until the sentence ends")
            if x < s.a < y and s.a - x <= RUN_IN_S:
                s.a = round(max(0.0, x - PAD_S), 3)
                notes.append(f"shot {i}: starts on the first word")
    return notes


def _open_on_action(sp: Screenplay, b: Bible) -> list[str]:
    """Drop the quiet lead of the first shot, but keep the run-up to its first event."""
    if b.motion is None or not sp.shots:
        return []
    s = sp.shots[0]
    first = next((t for t in _events(s) if t > s.a + 0.3), s.b)
    room = (first - s.a) / (s.speed or 1.0) - HOOK_S
    t = s.a
    while room > 0 and t < s.a + room * (s.speed or 1.0) and b.energy(t, t + b.hop_s) < CALM:
        t += b.hop_s
    if t - s.a < b.hop_s or any(x < t < y for x, y, _ in b.speech):
        return []
    cut = t - s.a
    s.a = round(t, 3)
    return [f"opens {cut:.1f} s later: nothing was happening yet"]


def _mark_the_turn(sp: Screenplay) -> list[str]:
    """One dip to black where a fast montage gives way to the shot it was building to."""
    if len(sp.shots) < 3 or sp.shots[-1].speed != 1.0 or sp.shots[-1].tin:
        return []
    if not all(s.speed >= FAST for s in sp.shots[-3:-1]):
        return []
    sp.shots[-1].tin = dict(TURN)
    return ["a short dip to black before the last shot: the montage is over, this one counts"]


def polish(sp: Screenplay, b: Bible) -> list[str]:
    """Correct the cut in place; returns what changed. A narrated edit is already cut to its
    words, so it is left alone."""
    if sp.lines:
        return []
    return _open_on_action(sp, b) + _finish_sentences(sp, b) + _mark_the_turn(sp)
