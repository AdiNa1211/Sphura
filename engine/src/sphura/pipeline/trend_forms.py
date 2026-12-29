"""Trend forms: the storytelling mechanic of a viral format, rebuilt with this recording.

A form borrows a trend's structure (a rule that bites the narrator, a villain's point of view,
an understatement followed by proof), never its footage or its sound. It writes scenes: one
spoken line and the pictures that answer it. `stage` then cuts each picture to the length of
its line, so the edit follows the narration instead of a template's timing.

Every number and name in a line comes from the story bible; a form that lacks the facts for
its joke returns None rather than bending them."""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sphura.pipeline.screenplay import Card, Line, Screenplay, Shot, Sound
from sphura.pipeline.story import Arc, Beat, Bible

BEAT_S = 60 / 130  # montage cuts sit on this grid, so a 130 BPM song lines up later
WORDS_PER_S = 2.7  # only until the line has been spoken for real
GAP_S = 0.22  # a breath between two lines
MAX_S = 58.0
FIT_LIVE = 0.85
WAY_BACK_S = 120.0  # a run this soon after a death is the way back to the boss
DUCK_DB = -9.0  # the game under the narrator
WIN_S, WIN_POST_S = 7.2, 3.7  # the win shot, and how much of it follows the banner's start
DEATH_CLOSE_S = 20.0  # a fight ending this near a death is the same attempt
# What a trend edit may use: hits on the words that need them. Shake, flash and RGB stay off
FX_OFF = ["cold_open", "shake", "flash", "rgb", "trail"]


@dataclass(slots=True)
class Cut:
    at: float  # the instant (recording time)
    align: str = "end"  # end: the instant lands `post` before the cut ends; start: opens on it
    post: float = 0.8
    speed: float = 1.0
    card: str = ""
    size: float = 1.7  # of the card
    hit: str = ""  # a sound on the instant
    zoom: float = 0.0  # a punch-in on the instant


@dataclass(slots=True)
class Scene:
    say: str
    cuts: list[Cut]
    min_s: float = 1.4
    mood: str = ""
    header: str = ""  # on-screen title that opens the scene
    big: str = ""  # one large line in the middle
    split: list[float] = field(default_factory=list)  # share of the scene per cut (else equal)
    chant: dict[str, Any] | None = None  # the format's own sound instead of a line


Durations = Callable[[list[str]], list[float]]


def estimate(lines: list[str]) -> list[float]:
    return [len(t.split()) / WORDS_PER_S + 0.35 if t else 0.0 for t in lines]


def stage(
    scenes: list[Scene],
    durs: list[float],
    duration_s: float,
    gap: float = GAP_S,
    duck: float = DUCK_DB,
) -> tuple[list[Shot], list[Line], list[float]]:
    """Cut every scene to its line. Returns the shots, the timed lines and each scene's start."""
    shots: list[Shot] = []
    lines: list[Line] = []
    starts: list[float] = []
    out = 0.0
    for sc, d in zip(scenes, durs, strict=True):
        length = max(sc.min_s, d + gap if sc.say else 0.0)
        shares = sc.split or [1 / len(sc.cuts)] * len(sc.cuts)
        first = len(shots)
        starts.append(out)
        into = 0.0
        for c, share in zip(sc.cuts, shares, strict=True):
            src = length * share * c.speed
            a = c.at if c.align == "start" else c.at + min(c.post, src * 0.6) - src
            a = min(max(0.0, a), max(0.0, duration_s - src))
            s = Shot(round(a, 3), round(a + src, 3), speed=c.speed, gain_db=duck if sc.say else 0.0)
            if c.hit:
                s.sfx.append((c.at, c.hit, -8.0))
            if c.zoom:
                s.punches.append((c.at, c.zoom, False))
            if c.card:
                s.cards.append(Card(c.card, s.a, length * share, "caps", 0.16, c.size))
            for h in (sc.chant or {}).get("hits", ()):
                if into <= h + 0.02 < into + length * share:
                    at = s.a + max(h - into, 0.0) * c.speed
                    s.cards.append(Card("HUSS", at, 0.17, "caps", 0.44, 2.0))
            into += length * share
            shots.append(s)
        head = shots[first]
        if sc.header:
            head.cards.append(Card(sc.header, head.a, max(2.6, length), "caps", 0.1, 0.85))
        if sc.big:
            head.cards.append(Card(sc.big, head.a, length, "caps", 0.2, 3.4))
        if sc.say:
            lines.append(Line(round(out + 0.05, 2), sc.say, sc.mood))
        out += length
    return shots, lines, starts


# ---------------------------------------------------------------- facts


def clock(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


_ONES = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
)  # fmt: skip
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def spoken(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10 - 2] + (f"-{_ONES[n % 10]}" if n % 10 else "")
    return str(n)


def _clean(b: Bible, d: Beat) -> bool:
    return b.live_share(d.t_s - 4.0, d.t_s + 1.0) >= FIT_LIVE


def _arc(b: Bible, least: int) -> tuple[Arc, list[Beat]] | None:
    """The boss that killed the player most, with the deaths that are clean to show."""
    if not b.verified:  # without the fight scan a death is only a dark screen
        return None
    best: tuple[Arc, list[Beat]] | None = None
    for a in b.arcs:
        good = [d for d in a.deaths if _clean(b, d)]
        if len(good) >= least and (best is None or len(good) > len(best[1])):
            best = (a, good)
    return best


def _way_back(b: Bible, deaths: list[Beat]) -> list[float]:
    """Where the player is on the way back to the boss: the seconds before each next fight."""
    out = []
    for d in deaths:
        f = b.fight_at(d.t_s, 0.0, 4.0)
        if f is None:
            continue
        a = f.start_s - 7.5
        if not any(0 < a - x.t_s < WAY_BACK_S for x in b.of("death")):
            continue  # the first visit can be a cutscene; the runs after a death never are
        if a > 0 and b.live_share(a, f.start_s - 0.5) >= FIT_LIVE and b.fight_at(a + 2.0) is None:
            out.append(a)
    return out


def _spread(xs: list[Beat], n: int) -> list[Beat]:
    if len(xs) <= n:
        return list(xs)
    return [xs[round(i * (len(xs) - 1) / (n - 1))] for i in range(n)] if n > 1 else xs[:1]


def _peak(b: Bible, a: Arc) -> tuple[float, int] | None:
    """The best run of parries in the last third of the attempts, the latest when equal: (its
    middle, which attempt it was). Told near the end, so it must also have happened there.
    The sparks counted can be blocks or hits, so the lines only say "fighting back"."""
    best: tuple[int, float, int] | None = None
    for i, d in enumerate(a.deaths):
        f = b.fight_at(d.t_s, 0.0, 4.0)
        if f is None or i + 1 <= len(a.deaths) * 2 / 3:
            continue
        ts = [t for t in b.parry_times if f.start_s + 2 <= t <= f.end_s - 4]
        for t in ts:
            n = sum(1 for x in ts if t <= x <= t + 4.0)
            whole = b.live_share(t - 3.0, t + 4.5) >= 0.99  # the stream can stall mid-fight
            if n >= 4 and whole and (best is None or n >= best[0]):
                best = (n, t + 2.0, i + 1)
    return (best[1], best[2]) if best else None


def _until(a: Arc, good: list[Beat], peak: tuple[float, int] | None) -> list[Beat]:
    """The deaths to tell before the closing beats, so the attempt numbers only ever go up:
    those before the peak's attempt, or all but the last one."""
    if peak is None:
        return good if a.end is not None else good[:-1]
    late = {id(d) for d in a.deaths[peak[1] - 1 :]}
    return [d for d in good if id(d) not in late] or good[:1]


def _last_seen(b: Bible, a: Arc) -> float:
    """When the last fight with this boss on the recording ends, whatever its outcome."""
    t = a.deaths[-1].t_s
    later = [x.b_s for x in b.of("fight") if x.a_s > t and x.label == a.boss]
    return max(later, default=t)


def _name(a: Arc, cap: bool = True) -> str:
    return a.boss or ("The boss" if cap else "the boss")


# ---------------------------------------------------------------- forms


def boss_pov(b: Bible, rng: random.Random) -> tuple[list[Scene], dict[str, object]] | None:
    """The fight told by the boss, who is getting tired of killing the same person."""
    got = _arc(b, 4)
    if got is None:
        return None
    arc, good = got
    back = _way_back(b, good)
    if len(back) < 2:
        return None
    n = len(arc.deaths)
    head = f"POV: you're {arc.boss or 'the boss'}\nand he won't stay dead"
    number = {id(d): i + 1 for i, d in enumerate(arc.deaths)}
    peak = _peak(b, arc)
    told = _until(arc, good, peak)
    mid = _spread(told[2:-1], 9)
    trio, rush = mid[:3], mid[3:]
    s = [
        Scene("Someone walked into my arena today. So I killed him.",
              [Cut(back[0], "start"), Cut(good[0].t_s, hit="boom", zoom=1.12)], header=head,
              mood="calm", split=[0.5, 0.5]),
        Scene("He came back.", [Cut(back[1], "start", speed=1.5)], mood="calm"),
        Scene("So I killed him again.", [Cut(good[1].t_s, hit="hit")], mood="calm"),
    ]  # fmt: skip
    if trio:
        s.append(Scene("And again. And again. And again."[: 11 * len(trio) - 1],
                       [Cut(d.t_s, post=0.5, card=f"#{number[id(d)]}") for d in trio]))  # fmt: skip
    if rush:
        s.append(Scene("At some point I stopped counting. He didn't.",
                       [Cut(d.t_s, post=0.35, card=f"#{number[id(d)]}") for d in rush],
                       min_s=len(rush) * BEAT_S))  # fmt: skip
    tired = rng.choice(("Do you know how tiring this is? For me?",
                        "I have other people to kill, you know.",
                        "I'm starting to feel bad. A little."))  # fmt: skip
    if len(good) > 5:
        s.append(Scene(tired, [Cut(told[-1].t_s, post=1.0)]))
    if peak:
        s.append(Scene(f"Number {spoken(peak[1])}. Now he's fighting back.",
                       [Cut(peak[0], "end", post=1.6)], mood="tense"))  # fmt: skip
    total = f"{spoken(n).capitalize()} times. I have killed this man {spoken(n)} times."
    last = Cut(good[-1].t_s, post=1.2, hit="boom", zoom=1.15)
    if arc.end is not None:  # the killing blow, then the whole defeat screen
        win = Cut(arc.end.t_s, post=WIN_POST_S, hit="boom", zoom=1.12)
        end = Scene("And then one time, he didn't miss.", [win], min_s=WIN_S, mood="calm")
    else:  # nobody saw the boss fall, so the line doesn't say it did
        close = _last_seen(b, arc)
        if abs(close - good[-1].t_s) < DEATH_CLOSE_S:  # that death closes the Short instead
            last = Cut(good[-2].t_s - 5.0, "start", hit="boom", zoom=1.15)
        end = Scene("That's the last time I saw him. But I still hear footsteps.",
                    [Cut(close, post=0.8)], min_s=4.5, mood="calm")  # fmt: skip
    s += [Scene(total, [last], big=str(n), mood="tense"), end]
    boss = _name(arc)
    return s, {
        "title": f"POV: You're {boss} And He Won't Stop Coming Back",
        "logline": f"{boss} narrates killing you {n} times, and slowly loses patience.",
        "why": [
            f"Uses all {n} real deaths to {boss}: the grind is the joke, not something to hide",
            "The villain is the narrator, so losing on repeat becomes the reason to keep watching",
            "Each picture is cut to the length of its line, and the counting speeds up",
            "Ends on the last fight on record, and the line leads back into the first one"
            if arc.end is None else "Ends on the killing blow and the defeat screen",
        ],
        "music": "the In this town theme, under the same sped-up voice",
        "fit": min(1.0, 0.55 + n / 40), "voice": "town", "gap": 0.05, "duck": -15.0,
    }  # fmt: skip


def in_this_town(b: Bible, rng: random.Random) -> tuple[list[Scene], dict[str, object]] | None:
    """One strange rule, "everybody except me", and the rule bites the narrator."""
    got = _arc(b, 3)
    if got is None:
        return None
    arc, good = got
    back = _way_back(b, good)
    if len(back) < 3:
        return None
    n = len(arc.deaths)
    boss = _name(arc)
    peak = _peak(b, arc)
    before = _until(arc, good, peak)
    three = _spread(before[2:-1] or before, 3)
    number = {id(d): i + 1 for i, d in enumerate(arc.deaths)}
    told = " ".join(f"{_ordinal(number[id(d)])} time." for d in three)
    runs = _spread_f(back[2:] or back, 6)

    def chant(k: int, sets: int = 2) -> Scene:
        """The panted beat: one run back per set, sped up."""
        got = [runs[(k + i) % len(runs)] for i in range(sets)]
        return Scene(("Huss, huss, huss! " * sets).strip(),
                     [Cut(t, "start", speed=2.2) for t in got], min_s=0.0)  # fmt: skip

    s = [
        Scene("In this arena, everybody gets one life. Everybody except me.",
              [Cut(back[0], "start", speed=1.3)]),
        chant(0),
        Scene("If you die, you go home. That's the rule.",
              [Cut(good[0].t_s, post=1.0, hit="boom", zoom=1.12)]),
        Scene("So I died. And then I just walked back in.", [Cut(back[1], "start", speed=1.6)]),
        Scene(f"{boss} looked at me and said, didn't I just kill you?",
              [Cut(good[1].t_s - 2.6, "start")]),
        Scene("I said, yeah.", [Cut(good[1].t_s, post=0.5, hit="hit")], min_s=0.95),
        chant(2, 1),
        Scene(told, [Cut(d.t_s, post=0.5, card=f"#{number[id(d)]}") for d in three]),
        Scene("Everybody said, bro, go to sleep. I said, one more.",
              [Cut(before[-1].t_s, post=1.2)]),
        chant(3),
    ]  # fmt: skip
    if peak:
        turn = (
            f"{_ordinal(peak[1])} time, something strange happened. I was actually fighting back."
        )
        s.append(Scene(turn, [Cut(peak[0], post=1.8)]))
    if arc.end is not None:
        s.append(Scene(f"{spoken(n).capitalize()} deaths. And that's when I understood the rule.",
                       [Cut(arc.end.t_s, post=2.0, hit="boom", zoom=1.12)], min_s=3.6))  # fmt: skip
        s.append(Scene("It was never one life. It was one more try.", [Cut(back[-1], "start")]))
    else:
        s.append(Scene(f"{spoken(n).capitalize()} deaths. And that's when I understood the rule.",
                       [Cut(good[-1].t_s, post=1.0)]))  # fmt: skip
        s.append(Scene("Everybody gets one life. I just haven't used mine yet.",
                       [Cut(back[-1], "start", speed=1.3)]))  # fmt: skip
    s.append(chant(5, 1))
    return s, {
        "title": "In This Arena, Everybody Gets One Life. Except Me.",
        "logline": f"The one-strange-rule story, with {boss} enforcing the rule {n} times.",
        "why": [
            "The rule is said in the first second and every scene after tests it",
            f"The {n} deaths are real; the numbers on screen are the actual attempt numbers",
            "The narrator is the format's own sound: the Adam voice sped up like a tape",
            "The run back up is the chant beat, panted in threes right after the first line",
            "The last line flips the rule, so the ending is a punchline and not a fade-out",
        ],
        "music": "none, or something quiet: the voice carries this format",
        "fit": min(1.0, 0.5 + n / 40), "voice": "town", "gap": 0.05, "duck": -15.0,
    }  # fmt: skip


def hold_on(b: Bible, rng: random.Random) -> tuple[list[Scene], dict[str, object]] | None:
    """The gaming-fail beat: "hold on, hold on" and then the exact thing you feared."""
    if not b.verified:
        return None
    pool = [d for d in b.of("death") if _clean(b, d) and b.energy(d.t_s - 4, d.t_s) >= 0.9]
    if len(pool) < 3:
        return None
    pool.sort(key=lambda d: -b.energy(d.t_s - 2.0, d.t_s + 0.5))
    picks: list[Beat] = []
    for d in pool:  # three different attempts, not one minute of the stream
        if all(abs(d.t_s - p.t_s) > 120 for p in picks):
            picks.append(d)
        if len(picks) == 3:
            break
    if len(picks) < 3:
        return None
    s = []
    for i, (d, length) in enumerate(zip(picks, (5.6, 4.6, 5.2), strict=True)):
        s.append(Scene("", [Cut(d.t_s, post=1.5 if i == 2 else 1.1, hit="bonk", zoom=1.18)],
                       min_s=length))  # fmt: skip
    return s, {
        "title": "hold on hold on hold on",
        "logline": "Three times you nearly had it. Three times you did not.",
        "why": [
            "Three attempts with the same setup, so the viewer starts waiting for the fall",
            "The words arrive faster and bigger, then stop dead on the hit",
            "No narration and no music needed: it is built to loop",
        ],
        "music": "none", "fit": 0.62, "voice": "", "count": "hold on",
    }  # fmt: skip


def not_much(b: Bible, rng: random.Random) -> tuple[list[Scene], dict[str, object]] | None:
    """The understatement: "I haven't done much", then a wall of timestamped proof."""
    if not b.verified:
        return None
    marks: list[tuple[Beat, str]] = [
        (d, "died") for d in b.of("death") if _clean(b, d)
    ] + [(x, "won") for x in b.of("fight") if x.note.endswith("won")]  # fmt: skip
    marks.sort(key=lambda m: m[0].t_s)
    if len(marks) < 8:
        return None
    back = _way_back(b, [m[0] for m in marks if m[1] == "died"])
    if len(back) < 2:
        return None
    n = min(len(marks), 14)
    shown = [marks[round(i * (len(marks) - 1) / (n - 1))] for i in range(n)]
    half = n // 2
    cuts = [Cut(m.t_s, post=0.45, card=f"{clock(m.t_s)}\n{what}", size=1.35) for m, what in shown]
    s = [
        Scene("Honestly, I haven't done much this stream.", [Cut(back[0], "start")], mood="calm"),
        Scene("", cuts[:half], min_s=half * BEAT_S * 2),
        Scene("", cuts[half:], min_s=(n - half) * BEAT_S),
        Scene("Slow day.", [Cut(back[-1], "start")], min_s=2.6, mood="calm"),
    ]
    deaths = sum(1 for m in marks if m[1] == "died")
    return s, {
        "title": f"I Haven't Done Much This Stream ({deaths} Deaths)",
        "logline": f"A calm lie, then {n} timestamped receipts, then another calm lie.",
        "why": [
            "The year-end recap format, told by the stream clock instead of the calendar",
            "Every label is the real time in the stream, so it reads as evidence",
            "The proof doubles its speed halfway, on a 130 BPM grid",
            "Opens and closes on the same quiet walk, so it loops",
        ],
        "music": "hard cut to phonk at 130 BPM on the first receipt",
        "fit": min(1.0, 0.5 + len(marks) / 70), "voice": "gamer",
    }  # fmt: skip


def _spread_f(xs: list[float], n: int) -> list[float]:
    return xs if len(xs) <= n else [xs[round(i * (len(xs) - 1) / (n - 1))] for i in range(n)]


def _ordinal(n: int) -> str:
    irregular = {1: "First", 2: "Second", 3: "Third", 5: "Fifth", 8: "Eighth", 9: "Ninth",
                 12: "Twelfth"}  # fmt: skip
    if n in irregular:
        return irregular[n]
    if n < 20:
        return spoken(n).capitalize() + "th"
    if n % 10 == 0:
        return spoken(n).capitalize()[:-1] + "ieth"
    return f"{_TENS[n // 10 - 2].capitalize()}-{_ordinal(n % 10).lower()}"


FORMS = {
    "boss_pov": boss_pov,
    "in_this_town": in_this_town,
    "hold_on": hold_on,
    "not_much": not_much,
}
# What each form is, for matching a newly found trend to one
FORM_NOTES = {
    "boss_pov": "the villain's point of view, undercut by something ordinary",
    "in_this_town": "a story on one strange rule that everyone follows except the narrator",
    "hold_on": "a near miss or fail: a build-up of 'wait, wait' and then the crash",
    "not_much": "an understatement or recap: a modest claim followed by rapid proof",
}  # fmt: skip


KITS = {"boss_pov": "in_this_town"}  # a form that borrows another one's sounds
CHANT_TAIL_S = 0.05
THEME_DB, CHANT_DB = -9.0, 0.0


def _use_kit(scenes: list[Scene], kit: dict[str, Any]) -> None:
    """The user's own recording of the chant replaces the narrator panting it."""
    for sc in scenes:
        sets = sc.say.lower().count("huss") // 3
        clip = kit["chants"].get(str(sets)) if sets else None
        if clip:
            sc.say, sc.chant = "", clip
            sc.min_s = clip["dur_s"] + CHANT_TAIL_S
            if sets == 2:  # the second run starts on the second set's first breath
                turn = (clip["hits"][3] - 0.02) / sc.min_s
                sc.split = [turn, 1 - turn]


def _lay_kit(sp: Screenplay, scenes: list[Scene], starts: list[float], kit: dict[str, Any]) -> None:
    if kit.get("theme"):  # only with a recording of the music alone: a loop repeats the chant
        total = sp.duration_s()
        sp.sounds.append(Sound(0.0, kit["theme"], "Theme", min(total, kit["theme_s"]),
                               kit["theme_s"], THEME_DB, 0.4))  # fmt: skip
    for sc, at in zip(scenes, starts, strict=True):
        if sc.chant:
            d = sc.chant["dur_s"]
            sp.sounds.append(
                Sound(round(at, 3), sc.chant["file"], "Huss huss huss", d, d, CHANT_DB)
            )


def write(
    form: str,
    b: Bible,
    seed: int = 0,
    speak: Durations | None = None,
    kit: dict[str, Any] | None = None,
) -> Screenplay | None:
    """The form as a screenplay for this recording; None when the facts for it aren't there.
    `speak` gives the real length of each spoken line; without it lengths are estimated.
    `kit`: the sounds the user added for this format."""
    fn = FORMS.get(form)
    got = fn(b, random.Random(f"{b.asset_id}:{form}:{seed}")) if fn else None
    return finish(form, got[0], got[1], b, seed, speak, kit) if got else None


def finish(
    form: str,
    scenes: list[Scene],
    about: dict[str, object],
    b: Bible,
    seed: int = 0,
    speak: Durations | None = None,
    kit: dict[str, Any] | None = None,
) -> Screenplay | None:
    """Written scenes, cut to their lines."""
    if kit:
        _use_kit(scenes, kit)
    durs = (speak or estimate)([s.say for s in scenes])
    shots, lines, starts = stage(
        scenes,
        durs,
        b.duration_s,
        float(str(about.get("gap", GAP_S))),
        float(str(about.get("duck", DUCK_DB))),
    )
    if about.get("count"):
        _hold_cards(shots)
    sp = Screenplay(
        f"trend:{form}", form, str(about["logline"]), shots, title=str(about["title"]),
        fit=float(str(about["fit"])), seed=seed, why=[str(w) for w in about["why"]],  # type: ignore[attr-defined]
        music=str(about["music"]), lines=lines, voice=str(about["voice"]), fx_off=list(FX_OFF),
    )  # fmt: skip
    if kit:
        _lay_kit(sp, scenes, starts, kit)
    return sp if sp.duration_s() <= MAX_S else None


def _hold_cards(shots: list[Shot]) -> None:
    """ "hold on" gets louder and closer together until the hit, then silence says the rest."""
    for i, s in enumerate(shots):
        t = s.punches[0][0]
        steps = (
            (2.7, "hold on", 1.0),
            (1.8, "hold on\nhold on", 1.3),
            (0.95, "HOLD ON", 2.0),
        )
        for back, text, size in steps:
            if t - back > s.a:
                s.cards.append(Card(text, t - back, back - (0 if back < 1 else 0.1) if back < 1
                                    else 0.8, "caps", 0.2, size))  # fmt: skip
        s.cards.append(Card("..." if i < 2 else "ok.", t + 0.45, 0.9, "caps", 0.2, 1.4))
