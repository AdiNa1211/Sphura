"""Story moments: dialogue scenes and cutscenes found from the transcript, because quiet
scenes never win on loudness and motion. A walkthrough's best Short is often the reveal
of its episode ("The Norns say Atreus will be killed by Heimdall"), not its 40th fight.

A scene is a run of spoken lines. It scores for the episode's own topic (words of the
video title, and names the video keeps repeating), named characters, revelation words,
camera cuts while people talk (cutscenes cut; gameplay chatter doesn't), and coming late
in the video, where episodes pay off. Directions and loot chatter count against it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

import numpy as np

from sphura.domain.transcript import Transcript, TranscriptSegment
from sphura.pipeline.candidates import CandidateWindow, _summary
from sphura.pipeline.timeline import SignalTimeline

STORY = "story scene"
LINE_GAP_S = 4.0  # lines closer than this belong to one scene
SCENE_MIN_S, SCENE_MAX_S = 15.0, 75.0
# Phase 5: a scene starts a little earlier, so the line that sets up the exchange is
# in the window (and in what the judge reads) even when the scene itself opens cold.
PAD_BEFORE_S, PAD_AFTER_S = 4.0, 2.5
GAP_BETWEEN_S = 45.0  # two story windows must be this far apart (peak to peak)

_REVEAL = re.compile(
    r"\b(prophec\w*|fate|destin\w*|die[sd]?|dead|death|kill\w*|truth|secret|lie[sd]?|lying|"
    r"betray\w*|father|son|mother|brother|sister|daughter|wife|promise\w*|forgive\w*|"
    r"never|always|war|ragnar\w*|end of|future|vision|chosen|born|blood|curse\w*|"
    r"why|how could|what have|i am|you are|we must|i will|remember)\b",
    re.I,
)
_CHATTER = re.compile(
    r"\b(over here|this way|that way|up there|down there|chest|loot|hacksilver|upgrade|"
    r"material|resource|shop|puzzle|lever|chain|door|climb|jump|grab|push|pull|block|"
    r"shield|watch out|look out|behind you|heal|health|careful|ledge|path|map|"
    r"let'?s go|come on|keep moving|follow me|hurry|wait)\b",
    re.I,
)
_WORD = re.compile(r"[a-z][a-z'\u2019-]{3,}")
_COMMON_WORDS = (
    "that this with have from they what your there them then when will were been would "
    "about could which their these those just like know here only well more some into "
    "over think come time back going yeah right something nothing need want make look "
    "good still where must even never always because very much does said tell take "
    "away should other again thing things might being doing anything everything "
    "another place around people little maybe enough first better while every "
    "brother boy father kratos sister"
)
_COMMON = set(_COMMON_WORDS.split())


@dataclass(frozen=True, slots=True)
class StoryHints:
    title: str = ""
    title_terms: frozenset[str] = frozenset()  # e.g. {"norns"} from "Part 8: The Norns"
    cast: frozenset[str] = frozenset()  # lower-case character names of the game
    cutscenes: tuple[tuple[float, float], ...] = ()  # from the Lore index, when present


def title_terms(title: str) -> frozenset[str]:
    """Distinctive words of a video title: "God of War Ragnarök Walkthrough Part 8: The
    Norns" -> {"norns"}. Generic walkthrough words and the game's name drop out."""
    stop = {"god", "war", "ragnarok", "ragnarök", "walkthrough", "part", "gameplay", "live",
            "phantom", "blade", "zero", "the", "and", "with", "first", "minutes", "full",
            "game", "playthrough", "episode", "chapter", "guide", "4k", "pc", "ps5"}  # fmt: skip
    words = re.findall(r"[a-zà-ÿ][a-zà-ÿ'\u2019-]{2,}", title.lower())
    return frozenset(_fold(w) for w in words if w not in stop and not w.isdigit())


def _fold(w: str) -> str:
    w = w.replace("ö", "o").replace("æ", "ae").replace("ø", "o").replace("ð", "d")
    return w.rstrip("s") if len(w) > 4 else w


def story_windows(
    transcript: Transcript | None,
    tl: SignalTimeline,
    hints: StoryHints,
    limit: int,
) -> list[CandidateWindow]:
    lines = [s for s in (transcript.segments if transcript else []) if s.text.strip()]
    if not lines or limit <= 0:
        return []
    topic = topic_of(transcript, hints)
    scenes = _scenes(lines)
    hop = tl.hop_s
    f = tl.features
    n = int(tl.length)
    cuts = np.nan_to_num(f.get("scene_cut", np.zeros(n)))
    hits = np.nan_to_num(f.get("z_flux", np.zeros(n)))
    still = np.nan_to_num(f.get("still", np.zeros(n)))
    scored: list[tuple[float, float, float, list[TranscriptSegment], dict[str, float]]] = []
    for sc in scenes:
        start = max(0.0, sc[0].start_s - PAD_BEFORE_S)
        end = min(tl.duration_s, sc[-1].end_s + PAD_AFTER_S)
        if end - start < SCENE_MIN_S:
            mid = (start + end) / 2
            start, end = max(0.0, mid - SCENE_MIN_S / 2), min(tl.duration_s, mid + SCENE_MIN_S / 2)
        a, b = int(start / hop), max(int(start / hop) + 1, int(end / hop))
        if float(still[a:b].mean()) > 0.6:  # a paused menu with voice over it
            continue
        text = " ".join(s.text for s in sc).lower()
        words = [_fold(w) for w in _WORD.findall(text)]
        names = {w for w in words if w in hints.cast}
        on_topic = sum(1 for w in words if w in topic)
        reveal = len(_REVEAL.findall(text))
        chatter = len(_CHATTER.findall(text))
        minutes = max((end - start) / 60, 0.25)
        cuts_pm = float(cuts[a:b].sum()) / minutes
        fight = float(np.mean(hits[a:b] > 2.0))
        talk = sum(s.end_s - s.start_s for s in sc) / max(end - start, 1.0)
        lore = max((_overlap(start, end, c) for c in hints.cutscenes), default=0.0)
        late = start / max(tl.duration_s, 1.0)
        score = (
            1.2 * min(on_topic, 4)
            + 0.6 * min(len(names), 3)
            + 0.5 * min(reveal / minutes, 8) / 2
            + 0.25 * min(cuts_pm, 12)
            + 2.0 * talk
            + 3.0 * lore
            + (1.0 if late > 0.75 else 0.5 if late > 0.5 else 0.0)
            - 0.8 * min(chatter / minutes, 6) / 2
            - 3.0 * fight
        )
        feats = {"story_score": round(score, 2), "on_topic": on_topic, "names": len(names),
                 "reveal": reveal, "cuts_per_min": round(cuts_pm, 1), "talk": round(talk, 2),
                 "chatter": chatter, "lore_cutscene": round(lore, 2)}  # fmt: skip
        scored.append((score, start, end, sc, feats))
    scored.sort(key=lambda x: -x[0])
    picked: list[tuple[float, float, float, list[TranscriptSegment], dict[str, float]]] = []
    for item in scored:
        mid = (item[1] + item[2]) / 2
        if all(abs(mid - (p[1] + p[2]) / 2) >= GAP_BETWEEN_S for p in picked):
            picked.append(item)
        if len(picked) >= limit:
            break
    if not picked:
        return []
    top = picked[0][0]
    out = []
    for score, start, end, sc, feats in picked:
        a, b = int(start / hop), max(int(start / hop) + 1, int(end / hop))
        peak = _peak_line(sc, topic, hints.cast)
        drivers = [STORY]
        if feats["lore_cutscene"] > 0.3 or feats["cuts_per_min"] >= 4:
            drivers.append("cutscene")
        if feats["on_topic"]:
            drivers.append("episode topic")
        out.append(
            CandidateWindow(
                start_s=round(start, 2), end_s=round(end, 2), peak_s=peak,
                peak_score=float(score),
                # Story windows rank by their own score, spread over the same 0.9..1 band
                # action peaks use, so neither kind starts with a built-in advantage
                signal_score=0.9 + 0.1 * max(0.0, min(1.0, score / top)) if top > 0 else 0.9,
                drivers=tuple(drivers), features=_summary(f, a, b) | feats, transcript=list(sc),
            )
        )  # fmt: skip
    return out


def _recurring(lines: list[TranscriptSegment], cast: frozenset[str]) -> frozenset[str]:
    """Names this video keeps saying: the episode's topic ("Norns", "Aesir"). Proper nouns
    are spotted as words capitalised mid-sentence; the cast is counted separately."""
    caps: Counter[str] = Counter()
    for s in lines:
        for m in re.finditer(
            r"(?<![.!?]\s)(?<!^)\b([A-Z][a-z\u00e0-\u00ff]{3,})\b", s.text.strip()
        ):
            caps[_fold(m.group(1).lower())] += 1
    common = {_fold(w) for w in _COMMON}
    ranked = [w for w, n in caps.most_common(50)
              if n >= 4 and w not in common and w not in cast]  # fmt: skip
    return frozenset(ranked[:3])


def _scenes(lines: list[TranscriptSegment]) -> list[list[TranscriptSegment]]:
    """Runs of spoken lines. Two phase-5 cases keep setup with its exchange instead of
    losing it: a scene split by the 75 s cap carries the line it split on into the new
    scene, and a short (<12 word) run between two scenes joins the scene it follows."""
    out: list[list[TranscriptSegment]] = [[lines[0]]]
    for s in lines[1:]:
        cur = out[-1]
        if s.start_s - cur[-1].end_s <= LINE_GAP_S and s.end_s - cur[0].start_s <= SCENE_MAX_S:
            cur.append(s)
        elif s.start_s - cur[-1].end_s <= LINE_GAP_S and s.end_s - cur[-1].start_s <= SCENE_MAX_S:
            out.append([cur[-1], s])  # split by length, not by a pause: keep the setup line
        else:
            out.append([s])
    kept: list[list[TranscriptSegment]] = []
    for sc in out:
        words = sum(len(s.text.split()) for s in sc)
        if (
            kept
            and words < 12
            and sc[0].start_s - kept[-1][-1].end_s <= LINE_GAP_S
            # the setup exception may stretch a full scene, but never double it
            and sc[-1].end_s - kept[-1][0].start_s <= SCENE_MAX_S + 15.0
        ):
            # same exchange: the short run is setup, not a scene (skip the line the
            # 75 s split already carried over, so it is not counted or read twice)
            kept[-1].extend(s for s in sc if s not in kept[-1])
        else:
            kept.append(sc)
    return [sc for sc in kept if sum(len(s.text.split()) for s in sc) >= 12]


def _peak_line(sc: list[TranscriptSegment], topic: frozenset[str], cast: frozenset[str]) -> float:
    """The line that carries the scene: most topic and reveal words; later wins ties."""

    def weight(s: TranscriptSegment) -> float:
        t = s.text.lower()
        ws = [_fold(w) for w in _WORD.findall(t)]
        return (
            2 * sum(w in topic for w in ws)
            + len(_REVEAL.findall(t))
            + 0.5 * sum(w in cast for w in ws)
        )

    best = max(range(len(sc)), key=lambda i: (weight(sc[i]), i))
    return round((sc[best].start_s + sc[best].end_s) / 2, 2)


def _overlap(a: float, b: float, c: tuple[float, float]) -> float:
    inter = min(b, c[1]) - max(a, c[0])
    return max(0.0, inter) / max(1e-6, b - a)


def combine(
    action: list[CandidateWindow],
    story: list[CandidateWindow],
    duration_s: float,
    hints: StoryHints,
    topic: frozenset[str] = frozenset(),
) -> list[CandidateWindow]:
    """Action and story windows together. Where both found the same stretch, a fight
    finale stays (it covers the payoff) and otherwise the story window does (it covers the
    whole exchange). Every window gets its place in the episode for the judge."""
    out = list(story)
    for w in action:
        clash = next((s for s in story if _same(s, w)), None)
        if clash is None:
            out.append(w)
        elif "fight finale" in w.drivers:
            out.remove(clash)
            out.append(w)
    for w in out:
        w.context = episode_context(w, duration_s, hints, topic)
    return sorted(out, key=lambda w: w.start_s)


def episode_context(w: CandidateWindow, duration_s: float, hints: StoryHints,
                    topic: frozenset[str]) -> str:  # fmt: skip
    pos = w.peak_s / max(duration_s, 1.0)
    where = "near the end" if pos > 0.8 else "in the second half" if pos > 0.5 else (
        "in the first half" if pos > 0.15 else "near the start")  # fmt: skip
    parts = [f"Episode: {hints.title or 'a gameplay recording'}. This moment is at "
             f"{_hms(w.peak_s)} of {_hms(duration_s)}, {where} of the episode."]  # fmt: skip
    if topic:
        parts.append(f"What this episode is about (its title and most repeated names): "
                     f"{', '.join(sorted(topic))}.")  # fmt: skip
    if STORY in w.drivers:
        f = w.features
        parts.append(
            f"Found as a story scene: {int(f.get('names', 0))} named character(s) mentioned, the "
            f"episode's topic comes up {int(f.get('on_topic', 0))} time(s)"
            + (", and it is an indexed cutscene" if f.get("lore_cutscene", 0) > 0.3 else "")
            + ". Judge it by what it means for the episode's story, not by action."
        )  # fmt: skip
    return " ".join(parts)


def _hms(t: float) -> str:
    t = int(t)
    return (
        f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"
    )


def topic_of(transcript: Transcript | None, hints: StoryHints) -> frozenset[str]:
    lines = [s for s in (transcript.segments if transcript else []) if s.text.strip()]
    return hints.title_terms | (_recurring(lines, hints.cast) if lines else frozenset())


def _same(a: CandidateWindow, b: CandidateWindow) -> bool:
    return (_overlap(a.start_s, a.end_s, (b.start_s, b.end_s)) > 0.6
            or _overlap(b.start_s, b.end_s, (a.start_s, a.end_s)) > 0.6)  # fmt: skip
