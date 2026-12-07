"""Caption fixes: game names Whisper misheard, found with the Voice Intelligence dictionary
(its known mishearings first, then close spellings of a name)."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

# Caption looks for dialogue (sub) and narration (narr) lines, picked in the editor:
# (label, font, size factor, text colour BGR, outline, box behind, speaker name, game-subs band)
CAPTION_PRESETS: dict[str, tuple[str, str, float, str, float, bool, bool, bool]] = {
    "classic": ("Classic", "Arial", 1.0, "FFFFFF", 1.0, False, True, True),
    "bold": ("Bold yellow", "Arial Black", 1.12, "00D7FF", 1.4, False, True, True),
    "boxed": ("Boxed", "Arial", 0.95, "FFFFFF", 0.0, True, True, False),
    "plain": ("Plain, no names", "Arial", 1.0, "FFFFFF", 1.0, False, False, False),
    "minimal": ("Minimal", "Arial", 0.85, "FFFFFF", 0.8, False, False, True),
}


def caption_preset(name: str) -> str:
    return name if name in CAPTION_PRESETS else "classic"  # "bold_pop" (older Shorts) = classic


_WORD = re.compile(r"[A-Za-zÀ-ÿ][\w'À-ÿ-]*")


def name_fixes(texts: list[str], terms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """[{heard, name, count}]: words in the captions that look like a misheard name."""
    names: dict[str, str] = {}  # lower-case heard form -> canonical
    canon = {}
    for t in terms:
        c = str(t.get("canonical") or "").strip()
        if not c:
            continue
        canon[c.lower()] = c
        for h in [*(t.get("heard") or []), *(t.get("aliases") or [])]:
            if str(h).strip() and str(h).lower() != c.lower():
                names[str(h).lower()] = c
    seen: dict[tuple[str, str], int] = {}
    for text in texts:
        for w in _WORD.findall(text):
            lw = w.lower()
            if lw in canon or len(w) < 4:
                continue
            name = names.get(lw)
            if name is None and w[0].isupper():
                best = max(canon.values(), key=lambda c: _sim(lw, c.lower()), default=None)
                if best and " " not in best and _sim(lw, best.lower()) >= 0.75:
                    name = best
            if name:
                seen[(w, name)] = seen.get((w, name), 0) + 1
    return [{"heard": h, "name": n, "count": k}
            for (h, n), k in sorted(seen.items(), key=lambda x: -x[1])]  # fmt: skip


def replace_word(text: str, heard: str, name: str) -> str:
    """Whole-word, case-insensitive replacement."""
    return re.sub(rf"(?<![\w'-]){re.escape(heard)}(?![\w'-])", name, text, flags=re.I)


def apply_known(text: str, terms: list[dict[str, Any]]) -> str:
    """Known mishearings (Voice Intelligence 'heard') turned into the right name."""
    for t in terms:
        c = str(t.get("canonical") or "")
        for h in t.get("heard") or []:
            if c and str(h).strip():
                text = replace_word(text, str(h), c)
    return text


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()
