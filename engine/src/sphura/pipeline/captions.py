"""Caption fixes: game names Whisper misheard, found with the Voice Intelligence dictionary
(its known mishearings first, then close spellings of a name)."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

# Caption looks for dialogue (sub) and narration (narr) lines, picked in the editor:
# (label, font, size factor, text colour BGR, outline, box behind, speaker name, game-subs band)
# "creator" (the default) shows dialogue a few words at a time, the spoken word lit in gold,
# the way gaming Shorts caption speech; the others show the whole line.
CAPTION_PRESETS: dict[str, tuple[str, str, float, str, float, bool, bool, bool]] = {
    "creator": ("Creator, word by word", "Arial Black", 1.35, "FFFFFF", 1.45, False, False, True),
    "classic": ("Classic", "Arial", 1.0, "FFFFFF", 1.0, False, True, True),
    "bold": ("Bold yellow", "Arial Black", 1.12, "00D7FF", 1.4, False, True, True),
    "boxed": ("Boxed", "Arial", 0.95, "FFFFFF", 0.0, True, True, False),
    "plain": ("Plain, no names", "Arial", 1.0, "FFFFFF", 1.0, False, False, False),
    "minimal": ("Minimal", "Arial", 0.85, "FFFFFF", 0.8, False, False, True),
}


def caption_preset(name: str) -> str:
    """Never chosen ("bold_pop", the stored default) or unknown: the creator look."""
    return name if name in CAPTION_PRESETS else "creator"


CHUNK_WORDS, CHUNK_CHARS, CHUNK_PAUSE_S = 3, 16, 0.35


def word_chunks(
    words: list[tuple[str, float, float]],
) -> list[list[tuple[str, float, float]]]:
    """Spoken words grouped the way they are read on a phone: up to three words or about
    sixteen letters, a new group after a sentence mark or a pause. The editor's preview
    (editor.js edCapChunks) groups the same way."""
    out: list[list[tuple[str, float, float]]] = []
    cur: list[tuple[str, float, float]] = []
    for w in words:
        if cur:
            chars = sum(len(x[0]) + 1 for x in cur) + len(w[0])
            if (
                len(cur) >= CHUNK_WORDS
                or chars > CHUNK_CHARS
                or cur[-1][0][-1:] in ".,!?;:"
                or w[1] - cur[-1][2] > CHUNK_PAUSE_S
            ):
                out.append(cur)
                cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def even_words(text: str, start: float, end: float) -> list[tuple[str, float, float]]:
    """Words of a line without timings (game subtitles, edited text): the line's time shared
    out by word length."""
    ws = text.split()
    total = sum(len(w) + 1 for w in ws) or 1
    out, at = [], start
    for w in ws:
        b = at + (end - start) * (len(w) + 1) / total
        out.append((w, at, b))
        at = b
    return out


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
