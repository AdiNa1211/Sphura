"""Game identity and genre for ANY game, learned from what a project holds.

SPHURA used to know two games by name. This module works for every game, including one that
came out last week: the name is read from the titles (the library's own titles teach where
the series name ends), and the genre is inferred from what the AI judge saw in the moments
(parries, headshots, laps, jump scares, ...) plus the events found in the picture, never from
a list of games. A game with a hand-tuned entry in `pipeline.games` keeps it; everything
else gets its genre's small defaults, and a game whose genre is unclear gets none: the
neutral universal analysis, exactly as before.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from sphura.pipeline.games import GENRE_BIAS

GENERIC = "generic"
MIN_HITS = 4.0  # cue hits needed before a genre is believed
MIN_MARGIN = 1.5  # the best genre needs this many times the runner-up's hits
TITLE_WEIGHT = 3.0  # a cue in the title counts more than one in a moment's description


@dataclass(frozen=True, slots=True)
class Genre:
    label: str
    cues: re.Pattern[str]  # words that show this kind of play, in titles or what the judge saw
    bias: Mapping[str, float]  # format weights (same scale as pipeline.games.GAME_BIAS)
    deaths_matter: bool  # a loss followed by a win is a story here (soulslikes, bosses, roguelikes)
    vocabulary: str  # what a highlight is called in this kind of game


def _rx(words: str) -> re.Pattern[str]:
    return re.compile(words, re.I)


GENRES: dict[str, Genre] = {
    "soulslike": Genre(
        "Soulslike",
        _rx(
            r"\bparr(?:y|ies|ied)\b|\bdodg(?:e|es|ed|ing)\b|\bposture\b|\bstamina\b|\bbonfire\b"
            r"|\bsouls?(?:like|-like)?\b|\bhellwalker\b|\bboss(?:es)? (?:fight|bar|battle)\b"
            r"|\bdeflect|\bperfect (?:dodge|block|parry)\b|\bretry\b|\bcheckpoint\b"
        ),
        GENRE_BIAS["soulslike"],
        True,
        "perfect parries and dodges, boss phases, a boss finally falling",
    ),
    "action_rpg": Genre(
        "Action RPG",
        _rx(
            r"\bspell\b|\bskill tree\b|\bquest\b|\bloot\b|\bmagic\b|\bsorcer|\bsummon|\bspirit\b"
            r"|\btransform|\bstaff\b|\bcompanion\b|\blevel(?:ed)? up\b|\bxp\b"
        ),
        GENRE_BIAS["action_rpg"],
        True,
        "boss encounters, spell and skill combos, story reveals",
    ),
    "action_adventure": Genre(
        "Action-adventure",
        _rx(
            r"\bwalkthrough\b|\bcutscene\b|\bpuzzle\b|\bexplor|\bwhat'?s behind\b|\bchapter\b"
            r"|\bstory\b|\bdialogue\b|\bcinematic\b"
        ),
        GENRE_BIAS["action_adventure"],
        True,
        "set-piece fights, story beats, discoveries",
    ),
    "fps": Genre(
        "Shooter",
        _rx(
            r"\bheadshots?\b|\bone[- ]?tap\b|\bsniper\b|\bscope[sd]?\b|\bammo\b|\breload"
            r"|\bace\b|\bclutch\b|\b1v[1-5]\b|\bspray\b|\bcrosshair\b|\bkill ?feed\b|\bfrag\b"
            r"|\bround win\b|\bdefus|\bshoot|\brifle\b|\bpistol\b|\bone[- ]?shot\b"
        ),
        GENRE_BIAS["fps"],
        False,
        "aces, clutches, headshot streaks, round wins",
    ),
    "battle_royale": Genre(
        "Battle royale",
        _rx(
            r"\bsquad\b|\bzone\b|\bstorm\b|\bcircle\b|\bdrop(?:ped)? (?:in|into)\b|\bchampion\b"
            r"|\bwinner\b|\btop ?[1-9]\b|\bvictory royale\b|\bloot(?:ed|ing)?\b|\bknocked\b"
        ),
        GENRE_BIAS["battle_royale"],
        False,
        "final-circle wins, squad wipes, comebacks",
    ),
    "fighting": Genre(
        "Fighting",
        _rx(
            r"\bk\.?o\.?\b|\bcombo\b|\bjuggle\b|\brounds?\b|\bfighter\b|\bversus\b|\bround [123]\b"
            r"|\bsuper meter\b|\bsuper move\b|\bhitstun\b|\bopponent\b|\btekken\b|\bfinish him\b"
        ),
        GENRE_BIAS["fighting"],
        False,
        "combos, comeback rounds, last-hit KOs",
    ),
    "racing": Genre(
        "Racing",
        _rx(
            r"\blaps?\b|\bdrift|\bovertake|\bpit ?stop\b|\bpodium\b|\bcheckered\b|\bgrid\b"
            r"|\bcorner\b|\bslipstream\b|\bphoto finish\b|\bcrash(?:ed|es)?\b|\bspeedometer\b"
            r"|\bnitro\b|\bcar\b"
        ),
        GENRE_BIAS["racing"],
        False,
        "overtakes, crashes, photo finishes, near misses",
    ),
    "horror": Genre(
        "Horror",
        _rx(
            r"\bjump ?scare\b|\bmonster\b|\bscream|\bflashlight\b|\bhide\b|\bhiding\b|\bcreepy\b"
            r"|\bchas(?:ed|es|e)\b|\bterrif|\bghost\b|\bdemon\b|\bhaunted\b|\bscary\b|\bsurviv"
        ),
        GENRE_BIAS["horror"],
        False,
        "jump scares, chases, reactions, close escapes",
    ),
    "sports": Genre(
        "Sports",
        _rx(
            r"\bgoals?\b|\bscor(?:e|ed|es|ing)\b|\btouchdown\b|\bdunk\b|\bpenalt(?:y|ies)\b"
            r"|\bhat[- ]?trick\b|\bassist\b|\bkeeper\b|\bstriker\b|\bpenalty kick\b"
        ),
        GENRE_BIAS["sports"],
        False,
        "goals, saves, game-winners, upsets",
    ),
    "platformer": Genre(
        "Platformer / puzzle",
        _rx(
            r"\bplatform(?:er|ing)?\b|\bjump(?:s|ing)?\b|\bspeedrun\b|\bglitch\b|\bsecret\b"
            r"|\bpuzzle\b|\blevel \d+\b|\bcollectible\b|\bclimb(?:ing)?\b"
        ),
        GENRE_BIAS["platformer"],
        True,
        "hard jumps, secrets, glitches, finally clearing a section",
    ),
}

# Words that name the kind of footage, never the game
_NOISE = re.compile(
    r"#\w+|\b(?:full |complete )?(?:play ?through|walk ?through|gameplay|let'?s play)\b"
    r"|\b(?:first (?:time|look|playthrough|impressions?)(?: playing)?)\b|\blive(?: stream)?\b"
    r"|\bstream(?:ing)?\b|\b(?:short|chill|casual|weekend|late night) stream\b"
    r"|\b(?:day|part|pt|ep(?:isode)?|chapter)\s*#?\d+\b|\bno commentary\b|\b\d{3,4}p\b|\b\d+ ?fps\b"
    r"|\b(?:pc|ps5|ps4|xbox|4k|hdr|1440p|1080p)\b|\bfinal (?:fight|boss)\b|\bpt\.? ?\d+\b"
    r"|\bshorts?\b|\bsubscribe\b|\bgrind\b",
    re.I,
)
_SEPARATORS = re.compile("\\s+[|\\-\u2013\u2014:]\\s+|\\s*[|\u2022]\\s*|\\(|\\[")
_LEFTOVER = re.compile(r"^(?:the|a|an|and|of|in|on|at|to|with|for)$", re.I)


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).replace("_", ":")


def clean_title(name: str) -> str:
    """The game's name out of a stream or video title: 'ONIMUSHA: WAY OF THE SWORD Day 4 -
    LIVE Gameplay' -> 'Onimusha: Way of the Sword'."""
    text = "".join(ch for ch in _plain(name) if ch.isalnum() or ch in " '&:.-\u2013\u2014|()[]#!")
    text = _NOISE.sub(" ", text).replace("!", " ")
    pieces = [p.strip(" -\u2013\u2014:|.") for p in _SEPARATORS.split(text)]
    pieces = [re.sub(r"\s+", " ", p) for p in pieces if len(re.sub(r"\W", "", p)) >= 2]
    if not pieces:
        return ""
    words = pieces[0].split()
    # a subtitle after the colon belongs to the name ("Black Myth: Wukong"); a leading colon
    # split above removed it only when spaced, so rejoin when the first piece ended on one
    if re.search(r"\w:\s", _plain(name)[: len(" ".join(words)) + 2]) and len(pieces) > 1:
        words += pieces[1].split()
    while words and _LEFTOVER.match(words[-1]):
        words.pop()
    out = " ".join(words)
    if out.isupper() or out.islower():
        out = " ".join(
            w.lower() if w.lower() in {"of", "the", "and"} else w.capitalize() for w in out.split()
        )
    return out.strip()


def _key(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


def learn_names(titles: Iterable[str]) -> dict[str, str]:
    """Raw title -> the game's name, using the library itself: titles of one series share a
    prefix ('Phantom Blade Zero Hellwalker Day 2', 'Phantom Blade Zero | LIVE'), and the
    longest prefix most of them share is the game. A title nobody shares a prefix with is
    its own game."""
    raw = list(dict.fromkeys(t for t in titles if t))
    cleaned = {t: clean_title(t) for t in raw}
    support: Counter[tuple[str, ...]] = Counter()
    for c in cleaned.values():
        k = tuple(_key(c))
        for n in range(1, len(k) + 1):
            support[k[:n]] += 1
    out: dict[str, str] = {}
    for t, c in cleaned.items():
        k = tuple(_key(c))
        best: tuple[str, ...] = k
        for n in range(len(k), 0, -1):
            pre = k[:n]
            if support[pre] >= 2 and (n == len(k) or support[pre] >= 0.6 * support[k[:1]]):
                best = pre
                break
        words = c.split()
        out[t] = " ".join(words[: len(best)]) if best else c
    return out


@dataclass(frozen=True, slots=True)
class GameProfile:
    name: str  # display name, "" when the title says nothing about a game
    slug: str
    genre: str  # a GENRES key, or "generic"
    confidence: float  # 0..1, how sure the genre is
    key: str  # the bias key: a hand-tuned game ("gow"), "genre:<genre>", or ""
    known: bool  # the game has its own hand-tuned entry
    source: str  # "title", "moments", "override" or "none"
    evidence: dict[str, float] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return GENRES[self.genre].label if self.genre in GENRES else "Unknown genre"

    @property
    def deaths_matter(self) -> bool:
        return self.genre in GENRES and GENRES[self.genre].deaths_matter

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "slug": self.slug, "genre": self.genre, "label": self.label,
                "confidence": round(self.confidence, 2), "key": self.key, "known": self.known,
                "source": self.source}  # fmt: skip


def slugify(name: str) -> str:
    return "-".join(_key(name))[:60]


def genre_scores(
    texts: Iterable[tuple[str, float]], stats: Mapping[str, float]
) -> dict[str, float]:
    """Cue hits per genre: weighted text first, then what the picture showed."""
    score = dict.fromkeys(GENRES, 0.0)
    for text, weight in texts:
        for g, spec in GENRES.items():
            score[g] += weight * len(spec.cues.findall(text))
    # Events are genre-neutral on their own; together with the words they tip a close call
    if stats.get("boss_bars", 0) >= 1 and stats.get("deaths", 0) >= 2:
        score["soulslike"] += 2.0
    if stats.get("parries", 0) >= 3:
        score["soulslike"] += 2.0
    return score


def infer_genre(
    texts: Iterable[tuple[str, float]], stats: Mapping[str, float] | None = None
) -> tuple[str, float, dict[str, float]]:
    scores = genre_scores(texts, stats or {})
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    (top, hits), (_, second) = ranked[0], ranked[1]
    if hits < MIN_HITS or hits < MIN_MARGIN * max(second, 0.01):
        return GENERIC, 0.0, scores
    # 4 clear hits is a fair guess, 15 or more near certain; a close runner-up lowers it
    lead = min(1.0, hits / max(second, 0.01) / 3.0 + 0.4)
    return top, min(0.95, 0.3 + 0.04 * hits) * lead, scores


def bias_key(genre: str, confidence: float) -> str:
    return f"genre:{genre}" if genre in GENRES and confidence >= 0.35 else ""


def profile_for(
    name: str,
    library: Iterable[str] = (),
    moments: Iterable[object] = (),
    stats: Mapping[str, float] | None = None,
    known: str = "",
    override: Mapping[str, str] | None = None,
) -> GameProfile:
    """Everything SPHURA needs to adapt to this game. `moments` are the stored candidates
    (their AI judgements carry titles, descriptions and tags); `known` is the hand-tuned
    key when the title matches one."""
    override = override or {}
    names = learn_names([name, *library])
    game = override.get("name") or names.get(name) or clean_title(name)
    texts: list[tuple[str, float]] = [(_plain(name), TITLE_WEIGHT)]
    for m in moments:
        j = getattr(m, "judgement", None)
        if j is not None:
            texts.append((f"{j.title}. {j.what_happens}. {' '.join(j.tags)}", 1.0))
    genre, conf, scores = infer_genre(texts, stats)
    source = "moments" if genre != GENERIC else "none"
    if override.get("genre") in GENRES:
        genre, conf, source = override["genre"], 1.0, "override"
    elif genre != GENERIC and scores[genre] <= TITLE_WEIGHT * len(GENRES[genre].cues.findall(name)):
        source = "title"
    key = known or bias_key(genre, conf)
    return GameProfile(game, slugify(game), genre, conf, key, bool(known), source,
                       {g: round(s, 1) for g, s in scores.items() if s})  # fmt: skip
