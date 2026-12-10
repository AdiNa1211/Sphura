"""Lore Studio Phase 2: a narration script from a story idea. Every factual line cites the
sources it rests on; theories are said to be theories; quotes must be in the footage; a
second pass checks each cited claim against its sources. Nothing here is recorded: the
script waits for the creator's review."""

from __future__ import annotations

import math
import re
from collections.abc import Collection
from typing import Any

from sphura.pipeline.lore import GAMES, _mmss, _quote_in, _short, on_screen, plain, who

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
_PAST = re.compile(
    r"\b(previous|last|earlier|first|original|old|before|years? (ago|before|earlier)|back then|"
    r"once|used to|had (been|once)|2018|in the past|long ago|greek)\b",
    re.I,
)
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
                    "verdict": {
                        "type": "string",
                        "enum": ["yes", "partly", "no", "other_game"],
                    },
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


def _footage(idea: dict[str, Any], scenes: dict[str, Any], fwd: dict[str, str]) -> str:
    return "\n".join(
        f"{fwd[s]} [{sc['kind']}] {_mmss(sc['start_s'])}-{_mmss(sc['end_s'])} · "
        f"{who(sc)} · {' / '.join(sc['what'][:2])}"
        + "".join(f'\n    "{d["text"]}"' for d in sc["dialogue"][:4])
        for s in idea["scenes"]
        if (sc := scenes.get(s))
    )


def _sources(idea: dict[str, Any], passages: dict[str, Any], fwd: dict[str, str]) -> str:
    return "\n".join(
        f"{fwd[p]} ({pa['kind']}, {pa['site']}: {pa['page']} > {pa['section']})"
        f"{' BACKSTORY (' + pa['backstory'] + ')' if pa.get('backstory') else ''} {pa['text']}"
        for p in idea["passages"]
        if (pa := passages.get(p))
    )


def _head(idea: dict[str, Any], passages: dict[str, Any], scenes: dict[str, Any]) -> str:
    fwd, _ = names_for(idea)
    beats = "\n".join(
        f"{i}. {b['says']} (sources {_ids(b['sources'], fwd) or 'footage'}"
        f"; shows {_ids(b['scenes'], fwd) or '-'})"
        for i, b in enumerate(idea["beats"], 1)
    )
    return (
        f"Game: {GAMES.get(idea.get('game') or 'gow', GAMES['gow'])['name']}.\n"
        f"Video idea: {idea['title']}\n"
        f"Pitch: {idea['pitch']}\n\nOUTLINE:\n{beats}\n\nFOOTAGE (scene ids, time, who, speech):\n"
        f"{_footage(idea, scenes, fwd)}\n\nSOURCES (cite their ids):\n"
        f"{_sources(idea, passages, fwd)}\n\n"
    )


RULES = (
    "Rules:\n"
    "- kind 'fact': state only what its 'sources' say. Cite the S ids.\n"
    "- kind 'theory': only from theory sources, and say it's a theory ('fans believe', "
    "'one theory says').\n"
    "- kind 'quote': repeat words actually spoken in a cited F scene; sources may be [].\n"
    "- kind 'opinion': a reaction (no facts in it); sources [].\n"
    "- 'scenes': the F ids that should be on screen while the line is said.\n"
    "- A BACKSTORY source is about another game: frame its facts as the past ('in the "
    "previous game', 'years before'), never as what happens in this footage.\n"
    "- Spoken English: contractions, short sentences, numbers in words, no lists, no "
    "brackets, no emojis. Don't open with 'Did you know'.\n"
)


def script_prompt(
    idea: dict[str, Any],
    passages: dict[str, Any],
    scenes: dict[str, Any],
    style: str,
    target_s: int,
) -> str:
    label, how, _p = STYLES[style]
    n = int(target_s * WORDS_PER_S)
    return (
        _head(idea, passages, scenes) + f"Write the narration in the style '{label}': {how}\n"
        f"Length: about {n} words in total ({target_s} s spoken), 6 to 12 lines.\n"
        "- Line 1 is a hook (kind 'hook'): a question or tension, no unsupported fact.\n"
        + RULES
        + "- Title: a curiosity hook for a Short, max 70 characters, no clickbait lies."
    )


# ---------- long-form (16:9, chapters): an outline first, then one call per chapter ----------

LONG_MINUTES = (3, 5, 8)
OUTLINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "chapters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "goal": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "goal", "sources"],
            },
        },
    },
    "required": ["title", "chapters"],
}


def chapters_for(minutes: int) -> int:
    return min(6, max(3, minutes))


def outline_prompt(idea: dict[str, Any], passages: dict[str, Any], scenes: dict[str, Any],
                   style: str, minutes: int) -> str:  # fmt: skip
    label, how, _p = STYLES[style]
    n = chapters_for(minutes)
    return (
        _head(idea, passages, scenes)
        + f"Plan a {minutes}-minute YouTube video (16:9) on this idea in the style '{label}' "
        f"({how}). Split it into exactly {n} chapters that build on each other: an opening "
        "that sets up the question, then the story in order, then what it means. For each "
        "chapter give a short title (max 5 words, no numbering), its goal in one sentence and "
        "the S ids it will use. Use every source at most twice across chapters. Only plan "
        "what the sources support.\nTitle: a curiosity hook, max 70 characters, no clickbait lies."
    )


def chapter_prompt(idea: dict[str, Any], passages: dict[str, Any], scenes: dict[str, Any],
                   style: str, chapters: list[dict[str, Any]], i: int, words_each: int,
                   last: str) -> str:  # fmt: skip
    label, how, _p = STYLES[style]
    fwd, _ = names_for(idea)
    ch = chapters[i]
    plan = "\n".join(f"{k + 1}. {c['title']}: {c['goal']}" for k, c in enumerate(chapters))
    where = ("This is the first chapter: line 1 is a hook (kind 'hook'), a question or "
             "tension with no unsupported fact." if i == 0 else
             f"The previous chapter ended with: \"{last}\". Carry on from it naturally; "
             "don't repeat it or re-introduce the topic.")  # fmt: skip
    end = ("This is the last chapter: end with a short closing thought (kind 'opinion')."
           if i == len(chapters) - 1 else "")  # fmt: skip
    uses = _ids(ch.get("sources") or [], fwd) or "the sources"
    lo, hi = max(4, words_each // 22), max(6, words_each // 12)
    return (
        _head(idea, passages, scenes)
        + f"The video has these chapters:\n{plan}\n\nWrite ONLY chapter {i + 1}, "
        f"'{ch['title']}' ({ch['goal']}), mainly from {uses}, in the style '{label}': {how}\n"
        f"Length: about {words_each} words, {lo} to {hi} lines.\n{where} {end}\n"
        + RULES
        + "- Title: repeat the video title."
    )


def extra_passages(
    idea: dict[str, Any],
    passages: dict[str, Any],
    by_entity: dict[str, list[dict[str, Any]]],
    cap: int = 32,
) -> list[str]:
    """More passages about the same subjects, so a long video has enough to say."""
    have = set(idea["passages"])
    out: list[str] = []
    for p in idea["passages"]:
        ent = (passages.get(p) or {}).get("entity")
        for q in by_entity.get(ent or "", []):
            if len(have) + len(out) >= cap:
                return out
            if q["id"] not in have and q["id"] not in out:
                out.append(q["id"])
    return out


def validate_script(
    raw: dict[str, Any],
    idea: dict[str, Any],
    passages: dict[str, Any],
    scenes: dict[str, Any],
    chapter: int | None = None,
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
            "id": f"l{i + 1}" if chapter is None else f"c{chapter + 1}l{i + 1}",
            "text": text,
            "kind": kind,
            "sources": srcs,
            "scenes": scs,
            "owner": "ai",
        }
        if chapter is not None:
            seg["chapter"] = chapter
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
    past = [passages[p]["backstory"] for p in srcs if passages[p].get("backstory")]
    if past and not _PAST.search(text):
        note = f"This fact is from {past[0]}: say so, it isn't in this footage"
        return {"status": "partly", "note": note}
    return {"status": "unchecked", "note": "Cited; not checked against the sources yet"}


def _past_tag(p: dict[str, Any]) -> str:
    return f"[BACKSTORY: {p['backstory']}] " if p.get("backstory") else ""


def verify_prompt(
    segs: list[dict[str, Any]], passages: dict[str, Any], scenes: dict[str, Any]
) -> str:
    rows = []
    for i, s in enumerate(segs, 1):
        cited = "\n".join(
            f"  - {_past_tag(passages[p])}{passages[p]['text']}"
            for p in s["sources"]
            if p in passages
        )
        shown = "\n".join(
            f"  - {', '.join(on_screen(scenes[x])) or 'no named characters'} on screen: "
            f"{' / '.join(scenes[x].get('what', [])[:2])}"
            for x in s.get("scenes", [])
            if x in scenes
        )
        rows.append(f"LINE {i} ({s['kind']}): {s['text']}\n SOURCES:\n{cited or '  (none)'}"
                    f"\n FOOTAGE UNDER IT:\n{shown or '  (none)'}")  # fmt: skip
    return (
        "For each LINE, answer whether its SOURCES support it: yes, partly or no, with a short "
        "note naming what isn't supported. Answer other_game when the line tells another "
        "game's events (a BACKSTORY source) as if they happen here, or describes someone as "
        "present who isn't on screen in the footage under it.\n\n" + "\n\n".join(rows)
    )


def apply_verdicts(segs: list[dict[str, Any]], data: dict[str, Any]) -> None:
    """The AI's verdicts on lines that passed the rules; it can only make a line stricter."""
    marks = {"yes": "ok", "partly": "partly", "no": "no", "other_game": "partly"}
    for c in data.get("checks") or []:
        i = int(c.get("line") or 0) - 1
        if 0 <= i < len(segs) and segs[i]["check"]["status"] == "unchecked":
            v = marks.get(str(c.get("verdict")), "partly")
            note = short(c.get("note"), 200)
            if c.get("verdict") == "other_game":
                note = f"Another game's story, or not shown here: {note}".strip(": ")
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


# ---------- Phase 3: cutting a narration-led Short from an approved script ----------

LEAD_S, TAIL_S, MIN_PART_S = 0.12, 0.25, 1.2


def videos_of(segs: list[dict[str, Any]], scenes: dict[str, Any]) -> list[str]:
    """Every video a line's own scenes come from, most used first."""
    count: dict[str, int] = {}
    for x in segs:
        for s in x["scenes"]:
            if s in scenes:
                count[scenes[s]["asset_id"]] = count.get(scenes[s]["asset_id"], 0) + 1
    return sorted(count, key=lambda a: -count[a])


def main_asset(segs: list[dict[str, Any]], scenes: dict[str, Any]) -> str | None:
    """The video most lines' scenes come from: a Short is cut from one recording."""
    count: dict[str, int] = {}
    for x in segs:
        for s in x["scenes"]:
            if s in scenes:
                count[scenes[s]["asset_id"]] = count.get(scenes[s]["asset_id"], 0) + 1
    if not count:
        first = next(iter(scenes.values()), None)
        return first["asset_id"] if first else None
    return max(count, key=lambda a: count[a])


def quote_span(
    seg: dict[str, Any], scenes: dict[str, Any], asset: str | Collection[str]
) -> tuple[float, float, str] | None:
    """Where the quoted words are said (in the main video, or any of several), to play them
    from the footage: (start, end, video)."""
    ok = {asset} if isinstance(asset, str) else set(asset)
    for sid in seg["scenes"]:
        sc = scenes.get(sid)
        if not sc or sc["asset_id"] not in ok:
            continue
        lines = sc.get("dialogue") or []
        for i, d in enumerate(lines):
            if _quote_in(seg["text"], {"dialogue": [d]}):
                nxt = lines[i + 1]["t"] if i + 1 < len(lines) else None
                est = words(d["text"]) / WORDS_PER_S + 0.6
                end = min(d["t"] + est, nxt) if nxt and nxt > d["t"] + 0.8 else d["t"] + est
                a, b = round(max(0.0, d["t"] - 0.15), 2), round(min(end, d["t"] + 8.0), 2)
                return a, b, str(sc["asset_id"])
    return None


def _named(text: str, sc: dict[str, Any]) -> int:
    return sum(1 for c in on_screen(sc) if mentions(text, c))


_DETAIL = re.compile(
    r"\b(look|notice|see|spot|hidden|detail|easter egg|carv\w*|symbol\w*|mural|inscri\w*|"
    r"rune\w*|painting|statue|engrav\w*|background|in the corner|closer)\b",
    re.I,
)


def detail_zooms(segs: list[dict[str, Any]], parts: list[dict[str, Any]],
                 hidden: bool) -> list[dict[str, Any]]:  # fmt: skip
    """A slow push-in on footage that shows what a line points at: every narrated part of a
    hidden-detail idea, else lines that ask the viewer to look. Times are on the Short; the
    recording range rides along so the zoom follows later cuts."""
    out, t = [], 0.0
    for p in parts:
        d = p["end_s"] - p["start_s"]
        text = segs[p["line"]]["text"]
        if not p["game"] and p.get("own") and d >= 1.5 and (hidden or _DETAIL.search(text)):
            out.append({"type": "push", "start_s": round(t + 0.15, 2),
                        "end_s": round(t + d - 0.1, 2), "zoom": 0.16, "lore": True,
                        "src_a": p["start_s"], "src_b": p["end_s"]})  # fmt: skip
        t += d
    return out


def cut_short(segs: list[dict[str, Any]], spans: list[tuple[float, float, str] | None],
              durations: list[float | None], scenes: dict[str, Any], pool: list[dict[str, Any]],
              asset: str | None, src_s: float | dict[str, float],
              max_shot: float = 5.0) -> dict[str, Any]:  # fmt: skip
    """Footage per line: narrated lines run over their own scenes (or the closest match in
    this video); quotes play from the footage. Returns parts, narration starts, warnings.
    asset None: scenes from every video in `pool` may be used (stitched afterwards); parts
    then say which video they come from, and src_s maps each video to its length."""
    used: dict[str, float] = {}  # scene id -> next unused second
    heard = [sp for sp in spans if sp is not None]  # quotes: don't also show them under narration
    parts: list[dict[str, Any]] = []
    starts: list[float] = []
    warns: list[str] = []
    t = 0.0
    for i, (x, span, dur) in enumerate(zip(segs, spans, durations, strict=True)):
        if span is not None:  # a quote, heard from the game itself
            parts.append({"line": i, "start_s": span[0], "end_s": span[1], "game": True,
                          "asset_id": span[2]})  # fmt: skip
            t += span[1] - span[0]
            continue
        need = max(MIN_PART_S, (dur or 0.0) + LEAD_S + TAIL_S)
        starts.append(round(t + LEAD_S, 2))
        own = [scenes[s] for s in x["scenes"]
               if s in scenes and (asset is None or scenes[s]["asset_id"] == asset)]  # fmt: skip
        if x["scenes"] and not own:
            warns.append(f"Line {i + 1}: its scene is in another video, so a scene from this "
                         "one is shown instead")  # fmt: skip
        text = x["text"]
        rest = sorted(
            (sc for sc in pool if sc not in own),
            key=lambda sc: (-_named(text, sc), sc.get("kind") != "cinematic"),
        )
        if not own and not rest:
            warns.append(f"Line {i + 1}: no footage to show")
            continue
        # A new shot at least every max_shot seconds, when there's footage for it
        n = max(1, min(math.ceil(need / max_shot), len(own) + len(rest)))
        each = need / n

        def start(sc: dict[str, Any], each: float = each) -> float:
            a = float(used.get(sc["id"], sc["start_s"]))
            for q0, q1, qa in heard:
                if qa == sc["asset_id"] and a < q1 and a + each > q0:
                    a = q1
            return a

        def fits(sc: dict[str, Any], each: float = each) -> bool:
            return bool(start(sc) + each <= max(sc["end_s"], sc["start_s"] + each) + 3)

        picks = [sc for sc in [*own, *rest] if fits(sc)][:n]
        if len(picks) < n:  # everything used up: show the line's own scene again
            picks += [sc for sc in [*own, *rest] if sc not in picks][: n - len(picks)]
            for sc in picks:
                used.pop(sc["id"], None)
        for sc in picks:
            length = src_s if isinstance(src_s, (int, float)) else src_s.get(sc["asset_id"], 1e9)
            a = min(start(sc), max(0.0, length - each))
            parts.append({"line": i, "start_s": round(a, 2), "end_s": round(a + each, 2),
                          "game": False, "own": sc in own, "asset_id": sc["asset_id"]})  # fmt: skip
            used[sc["id"]] = a + each
        t += need
    return {"parts": parts, "starts": starts, "warnings": warns, "duration_s": round(t, 2)}


def chapter_marks(chapters: list[dict[str, Any]], starts: dict[int, float]) -> list[str]:
    """YouTube chapter lines: the first at 0:00, at least 3, each 10 s or longer."""
    rows = sorted((t, i) for i, t in starts.items() if i < len(chapters))
    out: list[tuple[float, str]] = []
    for t, i in rows:
        t = 0.0 if not out else t
        if out and t - out[-1][0] < 10:
            continue
        out.append((t, chapters[i]["title"]))
    if len(out) < 3:
        return []
    return [f"{int(t // 60)}:{int(t % 60):02d} {title}" for t, title in out]
