"""Lore Studio Phase 2: a narration script from a story idea. Every factual line cites the
sources it rests on; theories are said to be theories; quotes must be in the footage; a
second pass checks each cited claim against its sources. Nothing here is recorded: the
script waits for the creator's review."""

from __future__ import annotations

import re
from typing import Any

from sphura.pipeline.lore import GAMES, _mmss, _quote_in, _short, plain

WORDS_PER_S = 2.6  # narration pace before the voice's own speed setting

# id -> (label, how it reads, narrator personality used when it's voiced)
STYLES: dict[str, tuple[str, str, str]] = {
    "storyteller": (
        "Cinematic storyteller",
        "Measured and cinematic. Short sentences with weight. Let moments land.",
        "cinematic",
    ),
    "lore": (
        "Lore expert",
        "Conversational expert. Open with a question, explain clearly, one idea per line.",
        "lore",
    ),
    "documentary": (
        "Documentary",
        "Clear and informative. Facts in plain words, neutral, no hype.",
        "documentary",
    ),
    "dark": (
        "Dark & mysterious",
        "Atmospheric and restrained. Fewer words, tension, questions left hanging.",
        "dark",
    ),
    "hype": (
        "Gaming hype",
        "Energetic, like a creator reacting. Punchy lines, but every fact stays exact.",
        "hype",
    ),
    "casual": (
        "Casual & funny",
        "Relaxed and human, light jokes as opinions, never invented facts.",
        "casual",
    ),
}
KINDS = ("hook", "fact", "theory", "quote", "opinion")
_HEDGE = re.compile(
    r"\b(theor\w*|fans? (believe|think|suspect|argue)|some (say|believe|think)|might|may|"
    r"could|possibly|perhaps|rumou?r\w*|speculat\w*|it'?s said|legend says|supposedly)\b",
    re.I,
)

SCRIPT_SYSTEM = (
    "You write narration for a gaming lore Short made from the creator's own footage. You only "
    "state what the numbered SOURCES say or what is spoken in the FOOTAGE. Theories are always "
    "said to be theories. Reactions are clearly opinions. You never invent events, names, "
    "numbers or quotes."
)
SCRIPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "sources": {"type": "array", "items": {"type": "string"}},
                    "scenes": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "kind", "sources", "scenes"],
            },
        },
    },
    "required": ["title", "lines"],
}
VERIFY_SYSTEM = (
    "You check a narration script against its sources, strictly. A line is supported only if "
    "the cited sources (or the quoted footage) say it. Added details, names, numbers or "
    "certainty the sources don't have make it 'partly' or 'no'."
)
VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "checks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line": {"type": "integer"},
                    "verdict": {"type": "string", "enum": ["yes", "partly", "no"]},
                    "note": {"type": "string"},
                },
                "required": ["line", "verdict", "note"],
            },
        }
    },
    "required": ["checks"],
}
REWRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
}


def short(v: Any, n: int) -> str:
    return _short(v, n)


def words(text: str) -> int:
    return len(re.findall(r"[\w']+", text))


def seconds(text: str) -> float:
    return round(words(text) / WORDS_PER_S, 1)


def target_seconds(idea: dict[str, Any]) -> int:
    """Shorts first: 35-75 s of narration, whatever length the idea suggested."""
    return int(min(max(int(idea.get("seconds") or 60), 35), 75))


def names_for(idea: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Short ids for the prompt (S1, F1...) both ways: real id -> short, short -> real."""
    fwd: dict[str, str] = {}
    for i, p in enumerate(idea["passages"], 1):
        fwd[p] = f"S{i}"
    for i, s in enumerate(idea["scenes"], 1):
        fwd[s] = f"F{i}"
    return fwd, {v: k for k, v in fwd.items()}


def _ids(ids: list[str], fwd: dict[str, str]) -> str:
    return ", ".join(fwd[x] for x in ids if x in fwd)


def script_prompt(
    idea: dict[str, Any],
    passages: dict[str, Any],
    scenes: dict[str, Any],
    style: str,
    target_s: int,
) -> str:
    fwd, _ = names_for(idea)
    label, how, _p = STYLES[style]
    foot = "\n".join(
        f"{fwd[s]} [{sc['kind']}] {_mmss(sc['start_s'])}-{_mmss(sc['end_s'])} · "
        f"{', '.join(sc['characters']) or 'no named characters'} · {' / '.join(sc['what'][:2])}"
        + "".join(f'\n    "{d["text"]}"' for d in sc["dialogue"][:4])
        for s in idea["scenes"]
        if (sc := scenes.get(s))
    )
    src = "\n".join(
        f"{fwd[p]} ({pa['kind']}, {pa['site']}: {pa['page']} > {pa['section']}) {pa['text']}"
        for p in idea["passages"]
        if (pa := passages.get(p))
    )
    beats = "\n".join(
        f"{i}. {b['says']} (sources {_ids(b['sources'], fwd) or 'footage'}"
        f"; shows {_ids(b['scenes'], fwd) or '-'})"
        for i, b in enumerate(idea["beats"], 1)
    )
    n = int(target_s * WORDS_PER_S)
    return (
        f"Game: {GAMES[idea.get('game') or 'gow']['name']}.\nVideo idea: {idea['title']}\n"
        f"Pitch: {idea['pitch']}\n\nOUTLINE:\n{beats}\n\nFOOTAGE (scene ids, time, who, speech):\n"
        f"{foot}\n\nSOURCES (cite their ids):\n{src}\n\n"
        f"Write the narration in the style '{label}': {how}\n"
        f"Length: about {n} words in total ({target_s} s spoken), 6 to 12 lines.\n"
        "Rules:\n"
        "- Line 1 is a hook (kind 'hook'): a question or tension, no unsupported fact.\n"
        "- kind 'fact': state only what its 'sources' say. Cite the S ids.\n"
        "- kind 'theory': only from theory sources, and say it's a theory ('fans believe', "
        "'one theory says').\n"
        "- kind 'quote': repeat words actually spoken in a cited F scene; sources may be [].\n"
        "- kind 'opinion': a reaction (no facts in it); sources [].\n"
        "- 'scenes': the F ids that should be on screen while the line is said.\n"
        "- Spoken English: contractions, short sentences, numbers in words, no lists, no "
        "brackets, no emojis. Don't open with 'Did you know'.\n"
        "- Title: a curiosity hook for a Short, max 70 characters, no clickbait lies."
    )


def validate_script(
    raw: dict[str, Any], idea: dict[str, Any], passages: dict[str, Any], scenes: dict[str, Any]
) -> list[dict[str, Any]]:
    """Lines with their checks. Nothing is dropped: problems are flagged for the review."""
    _, back = names_for(idea)
    out = []
    for i, ln in enumerate(raw.get("lines") or []):
        text = short(ln.get("text"), 400)
        if not text:
            continue
        kind = ln.get("kind") if ln.get("kind") in KINDS else "fact"
        srcs = [back[x] for x in ln.get("sources") or [] if back.get(x) in passages]
        scs = [back[x] for x in ln.get("scenes") or [] if back.get(x) in scenes]
        seg = {
            "id": f"l{i + 1}",
            "text": text,
            "kind": kind,
            "sources": srcs,
            "scenes": scs,
            "owner": "ai",
        }
        seg["check"] = rule_check(seg, passages, scenes)
        out.append(seg)
    return out


def rule_check(
    seg: dict[str, Any], passages: dict[str, Any], scenes: dict[str, Any]
) -> dict[str, str]:
    """The checks that need no AI: citations exist, theories hedged, quotes really said."""
    kind, text, srcs = seg["kind"], seg["text"], seg["sources"]
    if kind == "quote":
        ok = any(_quote_in(text, scenes[s]) for s in seg["scenes"] if s in scenes)
        note = "Said in the footage" if ok else "These words aren't in the cited scenes' dialogue"
        return {"status": "ok" if ok else "no", "note": note}
    if kind in ("hook", "opinion"):
        return {"status": "ok", "note": "Hook" if kind == "hook" else "Opinion: no facts needed"}
    if not srcs:
        return {"status": "no", "note": "No source backs this line"}
    theory = any(passages[p]["kind"] == "theory" for p in srcs)
    if (kind == "theory" or theory) and not _HEDGE.search(text):
        return {"status": "partly", "note": "Rests on a theory: say it's a theory"}
    return {"status": "unchecked", "note": "Cited; not checked against the sources yet"}


def verify_prompt(
    segs: list[dict[str, Any]], passages: dict[str, Any], scenes: dict[str, Any]
) -> str:
    rows = []
    for i, s in enumerate(segs, 1):
        cited = "\n".join(f"  - {passages[p]['text']}" for p in s["sources"] if p in passages)
        rows.append(f"LINE {i} ({s['kind']}): {s['text']}\n SOURCES:\n{cited or '  (none)'}")
    return (
        "For each LINE, answer whether its SOURCES support it: yes, partly or no, with a short "
        "note naming what isn't supported.\n\n" + "\n\n".join(rows)
    )


def apply_verdicts(segs: list[dict[str, Any]], data: dict[str, Any]) -> None:
    """The AI's verdicts on lines that passed the rules; it can only make a line stricter."""
    marks = {"yes": "ok", "partly": "partly", "no": "no"}
    for c in data.get("checks") or []:
        i = int(c.get("line") or 0) - 1
        if 0 <= i < len(segs) and segs[i]["check"]["status"] == "unchecked":
            v = marks.get(str(c.get("verdict")), "partly")
            note = short(c.get("note"), 200)
            segs[i]["check"] = {
                "status": v,
                "note": note or ("Supported by its sources" if v == "ok" else ""),
            }
    for s in segs:
        if s["check"]["status"] == "unchecked":
            s["check"] = {
                "status": "partly",
                "note": "The check gave no answer: read it against the sources",
            }


def rewrite_prompt(seg: dict[str, Any], passages: dict[str, Any], style: str, hint: str) -> str:
    label, how, _p = STYLES[style]
    cited = "\n".join(f"- {passages[p]['text']}" for p in seg["sources"] if p in passages)
    return (
        f"Rewrite this narration line in the style '{label}' ({how}). Keep its meaning and keep "
        f"it about the same length. Use only what the sources say.\nLINE ({seg['kind']}): "
        f"{seg['text']}\nSOURCES:\n{cited or '(none: it must stay a hook or an opinion)'}\n"
        f"{('Creator wants: ' + hint) if hint else ''}\n"
        "Return the new line only."
    )


def mentions(text: str, name: str) -> bool:
    return plain(name) in plain(text)
