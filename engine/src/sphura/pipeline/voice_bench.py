"""A fixed set of narration scenes for comparing voice engines: every scene type, names
from different games, delivery tags. Original lines, written for this benchmark."""

from __future__ import annotations

import difflib
import itertools
import re
from typing import Any

SCENES: list[dict[str, Any]] = [
    {"id": "emotional", "kind": "Emotional dialogue", "game": "gow",
     "text": "[sad, slow] He didn't say goodbye. He just stood there... and for once, Kratos "
             "let Atreus see how much it hurt."},
    {"id": "boss", "kind": "Boss fight", "game": "gow",
     "text": "[epic] Thor doesn't hold back this time. Every swing of Mjölnir shakes the ice, "
             "and Kratos has maybe one opening left."},
    {"id": "intro", "kind": "Character introduction", "game": "gow",
     "text": "[warm] Meet Mímir. Smartest man in the nine realms, according to Mímir. He's also "
             "just a head, which somehow doesn't slow him down."},
    {"id": "lore", "kind": "Lore narration", "game": "gow",
     "text": "[mysterious] Long before Ragnarök, Jörmungandr was flung back in time. That's why "
             "the World Serpent already knows how this story ends."},
    {"id": "suspense", "kind": "Suspense", "game": "pbz",
     "text": "[tense, slow] The hall goes quiet. Soul doesn't draw his blade yet... he's "
             "counting the footsteps behind the door."},
    {"id": "funny", "kind": "Humorous scene", "game": "gow",
     "text": "[playful] Brok just insulted Sindri, Freya and a dragon in one sentence. Honestly? "
             "Impressive."},
    {"id": "action", "kind": "Fast-paced action", "game": "pbz",
     "text": "[urgent, fast] Parry. Dodge. Counter. Soul cuts through three of them before the "
             "first one even hits the ground."},
]  # fmt: skip

# What a "pass" means for each benchmark number (shown next to results, never hidden)
NOTES = {
    "latency_s": "Wall time to generate the line on this PC (includes model loading if cold).",
    "rtf": "Generation time divided by audio length: below 1 is faster than real time.",
    "names_ok": "Share of game names speech recognition heard as expected. Recognition also "
                "mishears correct fictional names, so treat this as a lower bound.",
    "consistency": "Average speaker-model similarity between this engine's scenes (same "
                   "narrator expected). Measured, not a judgement of quality.",
    "loudness_spread_lu": "Difference between the quietest and loudest scene.",
    "rating": "Your own 1-5 rating while listening: the only naturalness score here.",
}  # fmt: skip


# ---------- stress test: where a voice engine breaks ----------
# Original lines. "script" is one Short's voice-over, said line by line, twice (takes A, B)
STRESS_REPEAT = "[calm] Some fights are won with strength. This one will be won with patience."
STRESS_SCRIPT = [
    "[tense] The ice cracks under Kratos, and he doesn't look down.",
    "Atreus is already halfway across the lake.",
    "[urgent] Behind them, something huge is moving under the surface.",
    "Mímir tries to joke about it. Nobody laughs.",
    "[epic] Then Jörmungandr rises, and the whole realm goes dark.",
    "Kratos raises the Leviathan Axe.",
    "[sad, slow] He's done this before. He knows what it costs.",
    "Freya shouts a warning, but it's already too late.",
    "[excited] One throw. One perfect throw.",
    "[reflective] And for a moment, everything is quiet again.",
]
STRESS_NAMES = "Atreus, Freya, Mímir and Jörmungandr. Then Angrboda, Brok and Sindri."
STRESS_LONG = (
    "[mysterious] Nobody in the nine realms remembers exactly when the wolves first started "
    "chasing the sun and the moon, but every story agrees on one thing: when they finally "
    "catch them, the long winter ends, and Ragnarök begins."
)
STRESS_TESTS = {
    "repeat": "Same line, 5 times",
    "script": "A 10-line voice-over",
    "takes": "The same script again",
    "words": "Word accuracy",
    "names": "Names, 3 times",
    "long": "One long line",
}


def stress_items() -> list[dict[str, Any]]:
    """Every clip the stress test generates, in order: id, test, take, index, text."""
    items: list[dict[str, Any]] = []
    for i in range(5):
        items.append({"test": "repeat", "take": "A", "idx": i, "text": STRESS_REPEAT})
    for take in ("A", "B"):
        for i, t in enumerate(STRESS_SCRIPT):
            items.append({"test": "script", "take": take, "idx": i, "text": t})
    for i in range(3):
        items.append({"test": "names", "take": "A", "idx": i, "text": STRESS_NAMES})
    items.append({"test": "long", "take": "A", "idx": 0, "text": STRESS_LONG})
    for it in items:
        it.update(id=f"{it['test']}_{it['take']}{it['idx']}", game="gow",
                  kind=STRESS_TESTS[it["test"]])  # fmt: skip
    return items


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower().replace("\u2019", "'"))


def word_diff(said: str, heard: list[str], names: set[str]) -> dict[str, Any]:
    """Script vs what speech recognition heard. Differences on game names don't count
    (recognition mishears fictional names); the rest are skipped, extra or swapped words."""
    ref, hyp = _words(said), [w for h in heard for w in _words(h)]
    missing: list[str] = []
    extra: list[str] = []
    errors = 0
    ops = difflib.SequenceMatcher(None, ref, hyp, autojunk=False).get_opcodes()
    for op, a1, a2, b1, b2 in ops:
        if op == "equal" or any(w in names for w in ref[a1:a2]):
            continue
        errors += max(a2 - a1, b2 - b1)
        missing += ref[a1:a2]
        extra += hyp[b1:b2]
    meant = {w for w, v in itertools.pairwise(ref) if w == v}  # "very very" in the script
    repeats = [w for w, v in itertools.pairwise(hyp) if w == v and len(w) > 2 and w not in meant]
    tail = len(ref) >= 6 and ref[-3:] != hyp[-3:] and set(ref[-3:]).isdisjoint(names)
    wer = round(errors / max(len(ref), 1), 3)
    return {"wer": wer, "missing": missing[:12], "extra": extra[:12], "repeats": repeats[:6],
            "cut_end": bool(tail)}  # fmt: skip
