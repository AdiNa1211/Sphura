"""Lore Studio logic with no I/O: frame tagging prompts, scenes from frame tags + transcript,
lore passages from wiki pages, and story ideas that must cite both footage and sources."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from typing import Any

import numpy as np

from sphura.config import _env
from sphura.pipeline.judge import CAST

INDEX_VERSION = 2  # v2: on-screen cast only; names heard are "mentioned", not "seen"
FRAME_STEP_S = 10.0  # one look every 10 s: scenes in games rarely last less
FRAMES_PER_CALL = 6
FRAME_WIDTH = 512
SCENE_MAX_S = 120.0

KINDS = ("cinematic", "dialogue", "combat", "exploration", "puzzle", "menu", "other")
SKIP_KINDS = {"menu"}  # menus, maps and loading screens are never story footage

# Where lore comes from per game. Fandom and Wikipedia both serve the MediaWiki API.
GAMES: dict[str, dict[str, Any]] = {
    "gow": {
        "name": "God of War Ragnarök",
        "wiki": ("https://godofwar.fandom.com/api.php", "God of War Wiki", "CC BY-SA 3.0"),
        "myth": "Norse mythology",
        "cast": sorted(CAST - {"soul", "leidang", "grandmaster"}),
        # Talked about in Ragnarök but not physically in it (Baldur died in God of War
        # 2018): never tagged on screen, never an idea's subject
        "offscreen": {"baldur", "magni", "modi"},
        # Wiki section headings that place a fact in another game of the series
        "eras": [
            (r"ragnar", ""),
            (r"\(2018\)|god of war 2018|^god of war$", "God of War (2018)"),
            (
                r"ghost of sparta|chains of olympus|ascension|god of war i{1,3}\b|greek|"
                r"betrayal|a call from the wilds|god of war \(2005\)",
                "the Greek-era games",
            ),
        ],
    },
    "pbz": {
        "name": "Phantom Blade Zero",
        "wiki": None,  # no established community wiki yet: Wikipedia only
        "myth": "",
        "cast": ["soul", "leidang", "grandmaster"],
        "offscreen": set(),
        "eras": [],
    },
}
WIKIPEDIA = ("https://en.wikipedia.org/w/api.php", "Wikipedia", "CC BY-SA 4.0")

CATEGORIES = {
    "hidden": "Hidden details & easter eggs",
    "lore": "Lore explained",
    "moment": "Story moments explained",
    "facts": "Interesting facts",
    "foreshadow": "Foreshadowing & connections",
    "character": "Character deep dive",
    "myth": "Myth vs game",
}


def game_of(name: str) -> str | None:
    n = name.lower()
    if "ragnar" in n or "god of war" in n or "kratos" in n:
        return "gow"
    if "phantom blade" in n or "phantomblade" in n:
        return "pbz"
    p = " " + " ".join(plain(name.replace("_", " ")).split()) + " "
    for key, g in GAMES.items():  # games added in Lore Studio: their name in the title
        if g.get("custom") and f" {plain(g['name'])} " in p:
            return key
    return None


def game_key(name: str) -> str:
    """A stable key for a game added by name: 'Ghost of Yotei' -> 'ghost-of-yotei'."""
    return "-".join(plain(name).split())[:48] or "game"


def wiki_api(url: str) -> str | None:
    """A community wiki's MediaWiki API from any page of it (Fandom or a self-hosted wiki)."""
    m = re.match(r"^https?://([a-z0-9-]+(?:\.[a-z0-9-]+)+)(/[^?#]*)?", url.strip(), re.I)
    if not m:
        return None
    host, path = m.group(1).lower(), m.group(2) or ""
    if host.endswith(".fandom.com"):
        return f"https://{host}/api.php"
    if path.endswith("api.php"):
        return f"https://{host}{path}"
    return f"https://{host}/w/api.php" if "/wiki/" in path else f"https://{host}/api.php"


def register(key: str, name: str, wiki: str | None = None) -> None:
    """A game added in Lore Studio. Its cast isn't known up front: characters come from
    what the vision model names on screen and from the subtitles."""
    host = re.sub(r"^https?://", "", wiki or "").split("/")[0]
    GAMES[key] = {
        "name": name,
        "wiki": (wiki, f"{host} wiki", "CC BY-SA") if wiki else None,
        "myth": "",
        "cast": [],
        "offscreen": set(),
        "eras": [],
        "custom": True,
    }


def onscreen_cast(game: str | None) -> list[str]:
    g = GAMES.get(game or "")
    return [c for c in g["cast"] if c not in g.get("offscreen", set())] if g else []


def offscreen(game: str | None, name: str) -> bool:
    return plain(name) in GAMES.get(game or "", {}).get("offscreen", set())


def on_screen(scene: dict[str, Any]) -> list[str]:
    """Who is visibly in a scene. Scenes indexed before v2 have no separate mentions, so
    their "seen" (vision tags only) is used; "characters" there also holds names heard."""
    return list(scene.get("seen", scene.get("characters", [])))


def era_of(p: dict[str, Any], game: str | None) -> str:
    """The other game a passage is about ("God of War (2018)"), or "" for this game or
    unknown. A character who isn't in this game makes their whole page backstory."""
    if p.get("era") is not None and p.get("era_v") == 1:
        return str(p["era"])
    g = GAMES.get(game or "", {})
    head = (p.get("section") or "").lower()
    for pat, label in g.get("eras", []):
        if re.search(pat, head):
            return str(label)
    if plain(str(p.get("entity") or "")) in g.get("offscreen", set()):
        return "earlier games"
    return ""


def plain(s: str) -> str:
    """'Frækni' -> 'fraekni', 'Mímir' -> 'mimir': names compare across spellings."""
    s = s.lower().replace("æ", "ae").replace("ø", "o").replace("ð", "d").replace("þ", "th")
    s = unicodedata.normalize("NFKD", s)
    return re.sub(r"[^a-z0-9 ]", "", "".join(c for c in s if not unicodedata.combining(c))).strip()


def nice(name: str) -> str:
    return " ".join(w if w.isupper() and len(w) <= 3 else w.capitalize() for w in name.split())


# ---------- frame tagging ----------

FRAME_SYSTEM = (
    "You catalogue gameplay footage for a lore video editor. Describe only what is visible "
    "or written on screen in each frame. Name a character only if you recognise them for "
    "sure or the subtitles/HUD name them; otherwise describe them (e.g. 'hooded woman'). "
    "A name heard in the speech is not proof that character is on screen: people talk "
    "about the absent and the dead."
)

FRAME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "frames": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "characters": {"type": "array", "items": {"type": "string"}},
                    "location": {"type": "string"},
                    "objects": {"type": "array", "items": {"type": "string"}},
                    "what": {"type": "string"},
                },
                "required": ["n", "kind", "characters", "location", "objects", "what"],
            },
        }
    },
    "required": ["frames"],
}


def frame_times(duration_s: float) -> list[float]:
    n = int(max(0.0, duration_s - 3.0) // FRAME_STEP_S) + 1
    return [round(2.0 + i * FRAME_STEP_S, 2) for i in range(n)]


KEEP_EVERY_S = 30.0  # even an unchanging stretch gets looked at this often
QUIET_NOVELTY_Z = 0.5


def skip_still_frames() -> bool:
    """SPHURA_LORE_SKIP_STILL=1: skip unchanged frames and use keyframe stills. Off by
    default (changes which frames the AI sees); read at call time."""
    return _env("LORE_SKIP_STILL", "0").lower() in ("1", "true", "on", "yes")


def sample_plan(times: list[float], tl: Any | None) -> tuple[list[float], dict[float, float]]:
    """Which of the 10 s frame times need the AI, from the highlight analysis's signals:
    a frame after no camera cut and little visual change since the last one looked at shows
    the same scene, and so does a still (paused, menu) picture. Those copy the last tags.
    Returns (times to look at, {skipped time: the time whose tags it copies})."""
    if tl is None or "z_novelty" not in tl.features or not times:
        return list(times), {}
    hop, f = tl.hop_s, tl.features
    nov = np.nan_to_num(f["z_novelty"])
    cuts = np.nan_to_num(f.get("scene_cut", np.zeros_like(nov)))
    still = np.nan_to_num(f.get("still", np.zeros_like(nov)))
    n = nov.size
    keep, follow = [times[0]], {}
    for t in times[1:]:
        a, b = min(n - 1, int(keep[-1] / hop) + 1), min(n, int(t / hop) + 1)
        if a >= b:  # past the end of the signals: look
            keep.append(t)
            continue
        changed = bool(cuts[a:b].any()) or float(nov[a:b].max()) >= QUIET_NOVELTY_Z
        paused = float(still[max(0, b - 4) : b].mean()) > 0.5
        if (changed and not paused) or t - keep[-1] >= KEEP_EVERY_S:
            keep.append(t)
        else:
            follow[t] = keep[-1]
    return keep, follow


def frame_prompt(game: str | None, times: list[float], lines: list[str]) -> str:
    g = GAMES.get(game or "")
    cast = (
        f"Characters who can appear on screen: {', '.join(nice(c) for c in onscreen_cast(game))}"
        ". Anyone else named in the speech is only being talked about.\n"
        if g and onscreen_cast(game)
        else ""
    )
    heard = "\n".join(lines) or "(nothing said)"
    return (
        f"Game: {g['name'] if g else 'unknown'}.\n{cast}"
        f"{len(times)} frames, 10 s apart. Speech heard around them:\n{heard}\n\n"
        "For each frame give: kind (cinematic = cutscene, letterboxed or no HUD; dialogue = "
        "characters talking during play; combat; exploration; puzzle; menu = menus, maps, "
        "loading or pause screens; other), the characters on screen, the location if it can "
        "be told (e.g. 'Sindri's house', 'snowy forest'), notable objects (weapons, symbols, "
        "murals, runes, statues) and one short sentence of what happens. Number frames from 1."
    )


def parse_frames(data: dict[str, Any], times: list[float]) -> dict[float, dict[str, Any]]:
    out: dict[float, dict[str, Any]] = {}
    for f in data.get("frames") or []:
        try:
            i = int(f.get("n", 0)) - 1
        except (TypeError, ValueError):
            continue
        if not 0 <= i < len(times):
            continue
        kind = str(f.get("kind", "other")).lower()
        out[times[i]] = {
            "kind": kind if kind in KINDS else "other",
            "characters": _names(f.get("characters")),
            "location": _short(f.get("location"), 60),
            "objects": [_short(o, 40) for o in (f.get("objects") or [])[:6] if _short(o, 40)],
            "what": _short(f.get("what"), 160),
        }
    for t in times:  # frames the model skipped still count as looked at
        out.setdefault(
            t,
            {
                "kind": "other",
                "characters": [],
                "location": "",
                "objects": [],
                "what": "",
                "missing": True,
            },
        )
    return out


def _short(v: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


_VAGUE = re.compile(
    r"\b(man|woman|boy|girl|warrior|enemy|enemies|player|character|figure|person|people|"
    r"creature|soldier|guard|someone|unknown|npc|monster|child|hooded|bearded)\b",
    re.I,
)


def _names(v: Any) -> list[str]:
    """Named characters only; 'bearded man' is a description, not a name to research."""
    out: list[str] = []
    for n in v or []:
        n = _short(n, 40)
        if n and not _VAGUE.search(n) and len(n) > 2 and plain(n) not in {plain(x) for x in out}:
            out.append(n)
    return out[:6]


# ---------- scenes ----------


def canonical(name: str, cast: list[str]) -> str:
    p = plain(name)
    for c in cast:
        if p == c or p.split(" ")[0] == c:
            return nice(c)
    return nice(name)


def build_scenes(
    frames: dict[float, dict[str, Any]],
    transcript: list[dict[str, Any]],
    moments: list[dict[str, Any]],
    game: str | None,
    asset_id: str,
    project_id: str,
) -> list[dict[str, Any]]:
    """Neighbouring frames that show the same kind of footage in the same place with the
    same people make one scene; speech and found highlights inside it are attached."""
    cast = GAMES.get(game or "", {}).get("cast", [])
    away = GAMES.get(game or "", {}).get("offscreen", set())
    groups: list[list[tuple[float, dict[str, Any]]]] = []
    for t in sorted(frames):
        f = frames[t]
        if f.get("missing") or f["kind"] in SKIP_KINDS:
            groups.append([])  # a gap ends the scene
            continue
        cur = groups[-1] if groups and groups[-1] else None
        if cur and _same_scene(cur, f) and t - cur[0][0] < SCENE_MAX_S:
            cur.append((t, f))
        else:
            groups.append([(t, f)])
    scenes = []
    for g in (g for g in groups if g):
        start = max(0.0, g[0][0] - FRAME_STEP_S / 2)
        end = g[-1][0] + FRAME_STEP_S / 2
        # Seen: from the vision tags only, minus characters not physically in this game
        # (a model that knows the cast list tends to "see" them in look-alikes)
        chars = Counter(
            canonical(n, cast) for _, f in g for n in f["characters"] if plain(n) not in away
        )
        heard = [s for s in transcript if s["end"] > start and s["start"] < end]
        mentioned = [
            nice(c)
            for c in cast
            if nice(c) not in chars and any(re.search(rf"\b{c}\b", plain(s["text"])) for s in heard)
        ]
        kinds = Counter(f["kind"] for _, f in g)
        locs = Counter(f["location"] for _, f in g if f["location"])
        objs = Counter(o for _, f in g for o in f["objects"])
        scenes.append(
            {
                "id": hashlib.sha1(f"{asset_id}:{start:.1f}".encode()).hexdigest()[:16],
                "asset_id": asset_id,
                "project_id": project_id,
                "game": game,
                "start_s": round(start, 2),
                "end_s": round(end, 2),
                "kind": kinds.most_common(1)[0][0],
                "characters": ([c for c, _ in chars.most_common(6)] + mentioned)[:8],
                "seen": [c for c, _ in chars.most_common(6)],
                "mentioned": mentioned[:6],
                "location": locs.most_common(1)[0][0] if locs else "",
                "objects": [o for o, _ in objs.most_common(6)],
                "what": list(dict.fromkeys(f["what"] for _, f in g if f["what"]))[:4],
                "dialogue": [{"t": round(s["start"], 1), "text": s["text"].strip()} for s in heard][
                    :24
                ],
                "moments": [m for m in moments if m["start_s"] < end and m["end_s"] > start][:3],
            }
        )
    return scenes


def _same_scene(cur: list[tuple[float, dict[str, Any]]], f: dict[str, Any]) -> bool:
    last = cur[-1][1]
    cine = {"cinematic", "dialogue"}
    if (last["kind"] in cine) != (f["kind"] in cine):
        return False
    a, b = {plain(n) for n in last["characters"]}, {plain(n) for n in f["characters"]}
    same_people = not a or not b or bool(a & b)
    la, lb = plain(last["location"]), plain(f["location"])
    same_place = not la or not lb or la == lb or la in lb or lb in la
    return same_people and same_place


def entity_stats(scenes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """How much footage each character / place has: what discovery can show on screen."""
    stats: dict[str, dict[str, Any]] = {}
    for s in scenes:
        dur = s["end_s"] - s["start_s"]
        for kind, names in (("character", on_screen(s)), ("place", [s["location"]])):
            for n in names:
                if not n or (kind == "place" and len(n) < 4):
                    continue
                e = stats.setdefault(
                    nice(n),
                    {"kind": kind, "scenes": 0, "seconds": 0.0, "cinematic": 0, "videos": set()},
                )
                e["scenes"] += 1
                e["seconds"] += dur
                e["cinematic"] += s["kind"] in ("cinematic", "dialogue")
                e["videos"].add(s["asset_id"])
    for e in stats.values():
        e["videos"] = len(e["videos"])
        e["seconds"] = round(e["seconds"])
    return stats


# ---------- lore passages ----------

_SKIP_SECTION = re.compile(
    r"gallery|navigation|appearances|see also|^references|external links|notes$|"
    r"bibliography|further reading|sources|videos?$|concept art|merchandise|achievements|trophies",
    re.I,
)


def passage_kind(source: str, section: str) -> str | None:
    s = section.lower()
    if _SKIP_SECTION.search(s):
        return None
    if re.search(r"theor|speculat", s):
        return "theory"
    if re.search(r"trivia|behind the scenes|easter|reference|development", s):
        return "trivia"
    if re.search(r"quote", s):
        return "quote"
    if source == "myth" or re.search(r"mytholog|norse|etymolog|legend", s):
        return "myth"
    return "canon"


def passages_from(
    sections: list[tuple[str, list[str]]],
    game: str,
    entity: str,
    source: str,
    page: dict[str, str],
) -> list[dict[str, Any]]:
    """Paragraphs as citable passages; long ones split at sentence ends."""
    out = []
    for section, paras in sections:
        kind = passage_kind(source, section)
        if kind is None:
            continue
        for para in paras:
            for chunk in _chunks(para):
                if len(chunk) < 60:
                    continue
                pid = hashlib.sha1(f"{game}|{source}|{page['url']}|{chunk}".encode()).hexdigest()[
                    :14
                ]
                era = era_of({"section": section, "entity": entity}, game)
                out.append({"id": pid, "kind": kind, "text": chunk, "section": section,
                            "era": era, "era_v": 1, **page})  # fmt: skip
    return out


def _chunks(text: str, n: int = 520) -> list[str]:
    text = re.sub(r"\s+", " ", re.sub(r"\[\d+\]|\[citation needed\]", "", text)).strip()
    if len(text) <= n:
        return [text]
    out, cur = [], ""
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if cur and len(cur) + len(sent) > n:
            out.append(cur.strip())
            cur = ""
        cur += sent + " "
    if cur.strip():
        out.append(cur.strip())
    return out


def pick_passages(
    passages: list[dict[str, Any]], footage_words: set[str], n: int = 14, game: str | None = None
) -> list[dict[str, Any]]:
    """The passages worth showing the writer: this game's facts before backstory from other
    games, trivia and myth first (they make ideas), then canon that mentions what the
    footage shows, spread across sections."""
    order = {"trivia": 0, "myth": 1, "quote": 2, "canon": 3, "theory": 4}

    def score(p: dict[str, Any]) -> tuple[bool, int, int]:
        words = set(plain(p["text"]).split())
        return (bool(era_of(p, game)), order.get(p["kind"], 5), -len(words & footage_words))

    chosen: list[dict[str, Any]] = []
    per_section: Counter[str] = Counter()
    for p in sorted(passages, key=score):
        key = p["source"] + p.get("section", "")
        if per_section[key] >= 3:
            continue
        per_section[key] += 1
        chosen.append(p)
        if len(chosen) >= n:
            break
    return chosen


# ---------- discovery ----------

IDEA_SYSTEM = (
    "You are a gaming lore YouTuber planning videos from the creator's own footage. "
    "You never state anything that is not in the numbered SOURCES or said in the FOOTAGE "
    "dialogue. Fan theories stay labelled as theories. Every idea must be showable with the "
    "listed footage."
)

IDEA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ideas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "pitch": {"type": "string"},
                    "why": {"type": "string"},
                    "format": {"type": "string", "enum": ["short", "long", "both"]},
                    "seconds": {"type": "integer"},
                    "beats": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "says": {"type": "string"},
                                "sources": {"type": "array", "items": {"type": "string"}},
                                "scenes": {"type": "array", "items": {"type": "string"}},
                                "shows": {"type": "string"},
                            },
                            "required": ["says", "sources", "scenes", "shows"],
                        },
                    },
                },
                "required": ["title", "category", "pitch", "why", "format", "seconds", "beats"],
            },
        }
    },
    "required": ["ideas"],
}


def idea_prompt(
    game: str,
    subject: list[str],
    scenes: list[dict[str, Any]],
    passages: list[dict[str, Any]],
    names: dict[str, str],
) -> str:
    g = GAMES[game]
    foot = "\n".join(
        f"{names[s['id']]} [{s['kind']}] {_mmss(s['start_s'])}-{_mmss(s['end_s'])} · "
        f"{who(s)}"
        f"{' · ' + s['location'] if s['location'] else ''} · {' / '.join(s['what'][:2])}"
        + "".join(f'\n    "{d["text"]}"' for d in s["dialogue"][:3])
        for s in scenes
    )
    src = "\n".join(
        f"{names[p['id']]} ({p['kind']}, {p['site']}: {p['page']} > {p['section']})"
        f"{backstory_tag(p, game)} {p['text']}"
        for p in passages
    )
    cats = "\n".join(f"- {k}: {v}" for k, v in CATEGORIES.items())
    return (
        f"Game: {g['name']}. Subject: {' & '.join(subject)}.\n\n"
        "FOOTAGE the creator has (scene ids, time in the video, who is on screen, speech):\n"
        f"{foot}\n\n"
        f"SOURCES (facts you may use; cite their ids):\n{src}\n\n"
        f"Propose up to 3 video ideas about {' & '.join(subject)}, each in a different "
        f"category:\n{cats}\n\n"
        "Rules:\n"
        "- Title: a curiosity hook a gamer would click, not a wiki heading. No clickbait lies.\n"
        "- Beats: 3 to 6 story steps. 'says' is the point made in plain words; 'sources' lists the "
        "S ids that back it (or [] if a scene's own dialogue proves it); 'scenes' lists the F "
        "ids that show it; 'shows' says what is on screen.\n"
        "- Only use F and S ids from the lists. Don't invent events, quotes or details.\n"
        "- The subject must be ON SCREEN in the scenes you pick. Characters listed as "
        "'mentioned' are only talked about there; they can't carry an idea's footage.\n"
        "- BACKSTORY sources are about another game. Use them only as background and say so "
        "('in the previous game'); never present them as events of this footage.\n"
        "- Theories (sources marked theory) must be called theories in 'says'.\n"
        "- hidden ideas need a scene where the detail can actually be seen.\n"
        "- format: short (30-90 s) when one point carries it, long (3-10 min) when it needs "
        "context, both when it works either way. seconds = a sensible length."
    )


def who(s: dict[str, Any]) -> str:
    seen = on_screen(s)
    heard = s.get("mentioned") or []
    out = f"on screen: {', '.join(seen)}" if seen else "no named characters on screen"
    return out + (f"; mentioned: {', '.join(heard)}" if heard else "")


def backstory_tag(p: dict[str, Any], game: str | None) -> str:
    era = era_of(p, game)
    return f" BACKSTORY ({era})" if era else ""


def _mmss(t: float) -> str:
    t = int(t)
    return (
        f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"
    )


def validate_idea(
    raw: dict[str, Any],
    ids: dict[str, str],
    scenes: dict[str, dict[str, Any]],
    passages: dict[str, dict[str, Any]],
    subject: list[str],
) -> dict[str, Any] | None:
    """Keeps only beats backed by real sources or the footage's own speech; an idea needs
    at least two such beats. Scene picks the writer didn't make are matched by name."""
    cat = str(raw.get("category", ""))
    if cat not in CATEGORIES:
        return None
    beats = []
    for b in raw.get("beats") or []:
        srcs = [ids[x] for x in b.get("sources") or [] if ids.get(x) in passages]
        scs = [ids[x] for x in b.get("scenes") or [] if ids.get(x) in scenes]
        text = _short(b.get("says"), 300)
        if not text:
            continue
        spoken = any(_quote_in(text, scenes[s]) for s in scs)
        if not srcs and not spoken:
            continue  # an unsupported claim: dropped, never shown as fact
        shows = _short(b.get("shows"), 160)
        match = _match(scs, f"{text} {shows}", scenes, subject)
        beats.append(
            {
                "says": text,
                "shows": shows,
                "sources": srcs,
                "scenes": match["scenes"],
                "fit": match["fit"],
            }
        )
    if len(beats) < 2:
        return None
    used = list(dict.fromkeys(s for b in beats for s in b["scenes"]))
    if used and not _subject_visible(subject, [scenes[s] for s in used if s in scenes]):
        return None  # e.g. a story about someone who is only talked about in this footage
    used_p = list(dict.fromkeys(p for b in beats for p in b["sources"]))
    used_s = list(dict.fromkeys(s for b in beats for s in b["scenes"]))
    fmt = str(raw.get("format", "short"))
    return {
        "title": _short(raw.get("title"), 110),
        "category": cat,
        "pitch": _short(raw.get("pitch"), 400),
        "why": _short(raw.get("why"), 300),
        "format": fmt if fmt in ("short", "long", "both") else "short",
        "seconds": int(min(max(int(raw.get("seconds") or 60), 20), 1200)),
        "subject": subject,
        "beats": beats,
        "passages": used_p,
        "scenes": used_s,
        "theory": any(passages[p]["kind"] == "theory" for p in used_p),
        **confidence(beats, scenes, passages),
    }


def _subject_visible(subject: list[str], scs: list[dict[str, Any]]) -> bool:
    """Most of the idea's scenes must show its subject (a character on screen, or the place)."""
    want = {plain(n) for n in subject}

    def shows(s: dict[str, Any]) -> bool:
        have = {plain(n) for n in on_screen(s)}
        return bool(want & have) or any(w and w in plain(s.get("location", "")) for w in want)

    return sum(shows(s) for s in scs) * 2 >= len(scs)


def _quote_in(text: str, scene: dict[str, Any]) -> bool:
    """The beat repeats something actually said in the scene (5+ words in a row)."""
    said = " ".join(plain(d["text"]) for d in scene.get("dialogue", []))
    words = plain(text).split()
    return any(" ".join(words[i : i + 5]) in said for i in range(max(0, len(words) - 4)))


def _match(
    picked: list[str], text: str, scenes: dict[str, dict[str, Any]], subject: list[str]
) -> dict[str, Any]:
    """How well the footage shows a beat: 1 = a picked scene has the named people/place,
    0.5 = only another scene does (swapped in), 0.25 = scenes picked but none fits, 0 = none."""
    want = {plain(n) for n in subject} | {
        c for c in {plain(w) for w in re.findall(r"[A-ZÀ-Þ][\w'\u2019-]+", text)} if len(c) > 2
    }

    def fits(s: dict[str, Any]) -> bool:
        have = {plain(n) for n in on_screen(s)} | set(plain(s["location"]).split())
        return bool(want & have)

    good = [s for s in picked if fits(scenes[s])]
    if good:
        return {"scenes": good[:3], "fit": 1.0}
    alt = sorted(
        (s for s in scenes.values() if fits(s)),
        key=lambda s: (s["kind"] not in ("cinematic", "dialogue"), -len(s["dialogue"])),
    )
    if alt:
        return {"scenes": [s["id"] for s in alt[:2]], "fit": 0.5}
    return {"scenes": picked[:2], "fit": 0.25 if picked else 0.0}


def confidence(
    beats: list[dict[str, Any]],
    scenes: dict[str, dict[str, Any]],
    passages: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """How well the creator's footage supports the story, plus how solid the sources are.
    Footage counts most: an idea that can't be shown isn't a video yet."""
    footage = sum(b["fit"] for b in beats) / len(beats)
    sourced = sum(
        1.0 if any(passages[p]["kind"] != "theory" for p in b["sources"]) else 0.6 for b in beats
    ) / len(beats)
    value = round(0.7 * footage + 0.3 * sourced, 2)
    level = "high" if value >= 0.75 else "medium" if value >= 0.5 else "low"
    missing = [b["shows"] or b["says"][:60] for b in beats if b["fit"] < 0.5]
    return {
        "confidence": value,
        "level": level,
        "footage_fit": round(footage, 2),
        "sourced": round(sourced, 2),
        "missing": missing[:3],
    }


def idea_id(game: str, title: str) -> str:
    return hashlib.sha1(f"{game}|{plain(title)}".encode()).hexdigest()[:14]
