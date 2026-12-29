"""Creative concepts: each recipe is a different editing grammar for the same footage.

A recipe reads the story bible and, when the recording has the right shape for its idea,
writes a screenplay: not a clip of a moment but a made thing (a counter that escalates, five
stages of grief, a sports-broadcast replay, a boss trailer, a countdown). Choices that could
repeat (voice, sounds, pacing) come from a seed, so another seed is another take."""

from __future__ import annotations

import random
from collections.abc import Callable

from sphura.pipeline.screenplay import Card, Screenplay, Shot, fit_to
from sphura.pipeline.story import Arc, Beat, Bible

Recipe = Callable[[Bible, random.Random], "Screenplay | list[Screenplay] | None"]
LIVE_MIN = 0.7  # a shot needs this much real gameplay: no menus, black or frozen frames
DEATH_SFX = ("sad_trombone", "bonk", "game_over")

# How the on-screen lines talk. Each voice has the same slots, so a recipe never repeats itself.
VOICES: dict[str, dict[str, tuple[str, ...]]] = {
    "deadpan": {
        "death": ("That went well.", "Skill issue.", "Again.", "Fine.", "Noted.", "Expected."),
        "win": ("Anyway.", "Easy.", "As planned.", "Never in doubt."),
        "replay": ("Note the footwork.", "A bold strategy.", "Textbook.", "Unfortunate."),
    },
    "hype": {
        "death": ("NO WAY", "AGAIN?!", "BRUH", "NOT AGAIN", "I'M DONE", "HOW?!"),
        "win": ("LET'S GOOO", "FINALLY!!", "SIT DOWN", "GET REKT"),
        "replay": ("LOOK AT THAT!", "SEND IT", "UNREAL", "WHAT WAS THAT?!"),
    },
    "broadcast": {
        "death": (
            "Down again.",
            "And that's another.",
            "The crowd goes quiet.",
            "Brutal.",
            "He's struggling.",
            "Not his round.",
        ),
        "win": ("And he does it!", "What a comeback.", "History made.", "Unbelievable."),
        "replay": (
            "Let's take another look.",
            "Watch the left side.",
            "In slow motion now.",
            "Incredible footwork.",
        ),
    },
}
STAGES = ("DENIAL", "ANGER", "BARGAINING", "DEPRESSION", "ACCEPTANCE")
QUIPS = {
    "DENIAL": ("that didn't happen.", "lag. definitely lag.", "that was a practice run."),
    "ANGER": ("THAT'S NOT FAIR", "WHO DESIGNED THIS", "I HATE THIS GAME"),
    "BARGAINING": ("ok one more, just one", "if I win this I log off", "I can see the pattern"),
    "DEPRESSION": ("...", "why do I do this", "maybe I should stop"),
    "ACCEPTANCE": ("I understand now.", "ok. let's do this.", "this is fine."),
}


def _win(x: Beat, pre: float, post: float) -> tuple[float, float]:
    """A shot around a beat. A fight's beat is its payoff, so the shot ends right after it:
    the victory stays in and nothing of the aftermath is shown. A fight with no banner
    ends where its HUD does, so no seconds are added past it."""
    if x.kind == "fight":
        return x.t_s - pre - 1.0, x.t_s + (min(post, 1.5) if x.note.endswith("won") else 0.3)
    return x.t_s - pre, x.t_s + post


def _shown(b: Bible, x: Beat) -> bool:
    """With defeat banners readable, a fight is shown only when it was won: a fight whose HUD
    merely went (a death, a retreat, a missed banner) has no ending, and a judged "boss" moment
    is a guess. Without banners (landscape streams) every fight counts."""
    if not b.banners_seen:
        return True
    return x.kind != "boss" and (x.kind != "fight" or x.note.endswith("won"))


def _boss(a: Arc) -> str:
    return (a.boss or "the boss").strip()


def slowburn(b: Bible, rng: random.Random) -> Screenplay | None:
    """Attempt counter: every failure gets shorter and faster, the last try plays straight."""
    arcs = [a for a in b.arcs if len(a.deaths) >= 2]
    if not arcs:
        return None
    arc = max(arcs, key=lambda a: (a.won, len(a.deaths)))
    voice = rng.choice(list(VOICES))
    lines = list(VOICES[voice]["death"])
    rng.shuffle(lines)
    order = list(DEATH_SFX)
    rng.shuffle(order)
    shown = list(arc.deaths)[-5:]
    shots: list[Shot] = []
    for i, d in enumerate(shown):
        p = i / max(len(shown) - 1, 1)
        t = d.t_s
        s = Shot(t - (5.0 - 2.0 * p), t + (1.5 if i == 0 else 0.8), speed=round(2.5 + 0.5 * p, 2))
        s.cards.append(Card(lines[i % len(lines)], t + 0.1, 1.2, "hook", 0.5, 0.8))
        s.sfx.append((t - 0.05, order[i % 3], -6.0))
        s.fx += [
            {"type": "rgb", "t": t, "dur_s": 0.15},
            {"type": "vignette", "t0": t - 1.2, "t1": s.b, "angle": round(0.75 - 0.3 * p, 2)},
        ]
        shots.append(s)
    k = arc.end.t_s if arc.end else None
    if k is not None:
        a = max(shown[-1].b_s + 1.0, k - 10.0)
        s = Shot(a, k + 4.0)
        s.ramps += [(k - 3.2, k - 0.3, 0.55), (k - 0.3, k + 1.8, 0.3)]
        s.pushes.append((k - 4.0, k, 0.2))
        s.freezes.append(k + 0.25)
        s.sfx += [(k - 2.6, "riser", -8.0), (k - 0.9, "epic_drop", -3.0)]
        win = rng.choice(VOICES[voice]["win"])
        s.cards += [
            Card(win.upper(), k + 0.5, 1.9, "caps", 0.42, 1.3),
            Card(f"{len(arc.deaths)} DEATHS. ONE WIN.", k + 1.4, 2.0, "hook", 0.6, 0.8),
        ]
        shots.append(s)
    else:
        shots[-1].cards.append(Card("TO BE CONTINUED", shots[-1].b - 1.0, 1.6, "caps", 0.42))
    n = len(arc.deaths)
    boss = _boss(arc)
    return Screenplay(
        "slowburn",
        "The Slow Burn",
        f"{n} failed attempts at {boss}, each shorter and faster, "
        + ("then the win, played straight." if arc.won else "and it isn't over yet."),
        shots,
        title=f"{n} Deaths Later, {boss} Finally Falls" if arc.won else f"{boss} Beat Me {n} Times",
        fit=min(1.0, 0.5 + 0.08 * min(n, 5) + (0.2 if arc.won else 0.0)),
        why=[
            "Failures speed up (1x to 2.2x) so the grind feels like a grind",
            "Only the first two deaths get slow-motion; later ones are brushed past",
            "Each death gets a different sound, and a vignette that tightens every time",
            "The last attempt plays at normal speed, then slows on the killing blow",
            f"On-screen voice: {voice}",
        ],
        music="tense, building, then triumphant",
    )


def grief(b: Bible, rng: random.Random) -> Screenplay | None:
    """Five stages of grief, one per death, with the win as acceptance."""
    arcs = [a for a in b.arcs if len(a.deaths) + (1 if a.won else 0) >= 3]
    if not arcs:
        return None
    arc = max(arcs, key=lambda a: (len(a.deaths), a.won))
    deaths = list(arc.deaths)[-(4 if arc.won else 5) :]
    total = len(deaths) + (1 if arc.won else 0)
    names = {3: (0, 1, 4), 4: (0, 1, 2, 4), 5: (0, 1, 2, 3, 4)}[total]
    stages = [STAGES[i] for i in names]
    shots: list[Shot] = []
    for st, d in zip(stages, deaths, strict=False):
        t = d.t_s
        s = Shot(t - 3.4, t + 2.6)
        s.sfx.append((t - 0.05, rng.choice(DEATH_SFX), -7.0))
        if st == "ANGER":
            s.punches.append((t, 1.3, True))
            s.fx += [
                {"type": "glitch", "t": t, "dur_s": 0.25},
                {"type": "rgb", "t": t, "dur_s": 0.2},
            ]
        elif st == "BARGAINING":
            s.pushes.append((t - 3.0, t, 0.25))
            s.flashes.append(t)
        elif st == "DEPRESSION":
            s.ramps.append((t, t + 2.4, 0.6))
            s.fx += [
                {"type": "ghost", "t0": t, "t1": t + 2.6},
                {"type": "vignette", "t0": t - 1, "t1": t + 2.6},
            ]
        else:
            s.punches.append((t, 1.15, False))
        quip = rng.choice(QUIPS[st])
        s.cards += [
            Card(st, t + 0.2, 1.8, "caps", 0.38, 1.2),
            Card(quip, t + 0.7, 1.7, "hook", 0.52, 0.7),
        ]
        shots.append(s)
    if arc.end is not None:
        k = arc.end.t_s
        s = Shot(max(deaths[-1].b_s + 1.0, k - 8.0), k + 3.5)
        s.ramps += [(k - 0.3, k + 1.6, 0.35)]
        s.fx.append({"type": "letterbox", "t0": s.a, "t1": s.b, "bar": 0.1})
        s.freezes.append(k + 0.2)
        s.sfx += [(k - 0.9, "epic_drop", -3.0)]
        s.cards += [
            Card("ACCEPTANCE", k + 0.5, 2.2, "caps", 0.38, 1.2),
            Card(rng.choice(QUIPS["ACCEPTANCE"]), k + 1.4, 1.8, "hook", 0.52, 0.7),
        ]
        shots.append(s)
    else:
        shots[-1].cards[0].text = "ACCEPTANCE"
    boss = _boss(arc)
    return Screenplay(
        "grief",
        "Five Stages of Grief",
        f"{boss} as a grief arc: each death is a stage"
        + (", and the win lands as acceptance." if arc.won else ". Acceptance is still far away."),
        shots,
        title=f"I Went Through The 5 Stages Of Grief Fighting {boss}",
        fit=min(1.0, 0.45 + 0.1 * total + (0.15 if arc.won else 0.0)),
        why=[
            "The structure is borrowed from something everyone knows, so it needs no setup",
            "Each stage gets its own look: glitch and shake for anger, ghosting for depression",
            "Short reaction beat after every death keeps the streamer's voice in",
            "The win is the last stage, with letterbox bars and a freeze",
        ],
        music="melancholy to resolved",
    )


def replay(b: Bible, rng: random.Random) -> Screenplay | None:
    """A sports-broadcast replay desk: live, replay, super slow-mo, the reaction."""
    pool = [
        x for x in b.beats
        if x.kind in ("funny", "kill", "parries", "boss")
        and b.live_share(x.t_s - 5.5, x.t_s + 4.4) >= 0.9
    ]  # fmt: skip
    if not pool:
        return None
    pk = max(pool, key=lambda x: x.weight * (0.5 + min(b.energy(x.t_s - 3, x.t_s + 2), 2.5) / 2.5))
    p = pk.t_s if pk.kind != "kill" else pk.t_s - 0.3
    voice = rng.choice(list(VOICES))
    q = list(VOICES[voice]["replay"])
    rng.shuffle(q)
    live = Shot(p - 5.5, p + 1.2)
    live.punches.append((p, 1.18, True))
    live.freezes.append(p + 0.3)
    live.cards.append(
        Card(rng.choice(("WAIT.", "HOLD ON.", "...")).upper(), p + 0.5, 1.0, "caps", 0.4)
    )
    live.sfx.append((p + 0.3, "hit", -4.0))
    rp = Shot(p - 2.6, p + 2.0, speed=0.55)
    rp.pushes.append((p - 2.6, p, 0.22))
    rp.punches.append((p, 1.3, False))
    rp.sfx.append((p - 2.6, "whoosh", -8.0))
    rp.cards += [
        Card("INSTANT REPLAY", p - 2.6, 3.4, "caps", 0.1, 0.8),
        Card(q[0], p - 1.2, 2.4, "hook", 0.78, 0.7),
    ]
    sl = Shot(p - 1.5, p + 1.2, speed=0.28)
    sl.pushes.append((p - 1.5, p + 0.4, 0.55))
    sl.fx.append({"type": "rgb", "t": p, "dur_s": 0.3})
    sl.sfx += [(p - 1.5, "riser", -9.0), (p, "hit", -3.0)]
    sl.cards += [
        Card("ZOOM IN", p - 1.5, 2.2, "caps", 0.1, 0.8),
        Card(q[1], p - 0.4, 2.2, "hook", 0.78, 0.7),
    ]
    react = Shot(p + 1.2, p + 4.4)
    react.sfx.append((p + 1.2, "whoosh", -10.0))
    react.cards.append(
        Card(
            rng.choice(("NOTHING TO SEE HERE", "LET'S PRETEND THAT DIDN'T HAPPEN", "...ANYWAY")),
            p + 1.6,
            2.2,
            "hook",
            0.78,
            0.7,
        )
    )
    return Screenplay(
        "replay",
        "The Replay Desk",
        "One moment, shown like a sports broadcast: live, then replay, then super slow-motion, "
        "then the reaction. The joke is how seriously it is treated.",
        [live, rp, sl, react],
        title="Let's Take Another Look At That",
        fit=min(1.0, 0.4 + pk.weight * 0.6),
        why=[
            "The same few seconds three times, each with a different treatment",
            "A freeze on the live shot makes the cut to the replay feel earned",
            "Slow-mo gets slower (0.55x then 0.28x) while the zoom gets tighter",
            f"The reaction is kept at normal speed; on-screen voice: {voice}",
        ],
        music="stadium stings",
    )


def bossrush(b: Bible, rng: random.Random) -> Screenplay | None:
    """The stream's boss fights as one fast cut: name, a few seconds of the best of each."""
    pool = [
        x for x in b.of("boss", "kill", "fight")
        if x.weight >= 0.45 and _shown(b, x) and b.live_share(x.t_s - 3.5, x.t_s + 2.0) >= 0.8
    ]  # fmt: skip
    picked: list[Beat] = []

    def rank(x: Beat) -> float:
        return x.weight * (0.5 + min(b.energy(x.t_s - 3, x.t_s + 2), 2.5))

    for x in sorted(pool, key=rank, reverse=True):
        if all(abs(x.t_s - y.t_s) >= 20.0 for y in picked):
            picked.append(x)
        if len(picked) == 6:
            break
    if len(picked) < 3:
        return None
    picked.sort(key=lambda x: x.weight)
    shots: list[Shot] = []
    for i, x in enumerate(picked):
        t = x.t_s
        s = Shot(*_win(x, 3.5, 2.0))
        s.sfx.append((s.a, "whoosh", -9.0))
        s.punches.append((t, 1.2, True))
        s.flashes.append(t)
        if x.label and len(x.label) <= 28:
            s.cards.append(Card(x.label.upper(), s.a + 0.2, 1.8, "caps", 0.14, 1.3))
        if i == len(picked) - 1:
            s.ramps.append((t - 0.3, t + 1.6, 0.35))
            s.freezes.append(t + 0.3)
            s.sfx.append((t - 0.9, "epic_drop", -3.0))
        shots.append(s)
    return Screenplay(
        "bossrush",
        "Boss Rush",
        "Every big fight of the stream in one fast cut, the best saved for last.",
        shots,
        title=f"{len(picked)} Boss Fights In One Stream",
        fit=0.55 + 0.4 * sum(x.weight for x in picked) / len(picked),
        why=[
            "Each fight gets 5 seconds around its best hit, so nothing drags",
            "Boss names slam in so a viewer knows what they are watching",
            "Builds toward the strongest fight, which slows down and freezes",
        ],
        music="aggressive, driving",
    )


BEAT_S = 0.5  # one beat at 120 BPM
MONTAGE_BEATS = 3  # every shot is three beats, so every cut lands on the grid


def montage(b: Bible, rng: random.Random) -> Screenplay | None:
    """The best moments cut to a 120 BPM grid: equal beats, a hit on each cut, the best last."""
    pool = [
        x for x in b.of("boss", "kill", "death", "parries", "funny", "moment", "fight")
        if x.weight >= 0.4 and b.live_share(x.t_s - 2.0, x.t_s + 1.0) >= 0.9
    ]  # fmt: skip
    picked: list[Beat] = []
    for x in sorted(pool, key=lambda y: y.weight * (0.5 + min(b.energy(y.t_s - 2, y.t_s + 1), 2.5)),
                    reverse=True):  # fmt: skip
        if all(abs(x.t_s - y.t_s) >= 15.0 for y in picked):
            picked.append(x)
        if len(picked) == 10:
            break
    if len(picked) < 6:
        return None
    picked.sort(key=lambda x: x.weight)
    length = BEAT_S * MONTAGE_BEATS
    shots = []
    for x in picked:
        s = Shot(x.t_s - 2.0 * length / 3, x.t_s + length / 3)
        s.sfx.append((s.a, "whoosh", -12.0))
        s.punches.append((x.t_s, 1.15, False))
        shots.append(s)
    shots[-1].punches = [(picked[-1].t_s, 1.25, True)]
    shots[-1].freezes.append(picked[-1].t_s + 0.2)
    return Screenplay(
        "montage", "Beat Montage",
        "Ten of the best moments on a steady beat, one hit per cut, the best saved for last.",
        shots, title=f"{len(picked)} Moments, One Beat", fit=0.5 + 0.3 * len(picked) / 10,
        why=["Every shot is three beats long, so the cuts land on the same pulse",
             "One zoom per cut and nothing else keeps it clean at this speed",
             "The strongest moment is last and holds a freeze"],
        music="driving, 120 bpm",
    )  # fmt: skip


def trailer(b: Bible, rng: random.Random) -> Screenplay | None:
    """A boss trailer: title card, a fast montage of the fight, the toll, the fall."""
    kills = [k for k in b.of("kill") if k.b_s - k.a_s >= 20.0]
    if not kills:
        return None
    arc = next((a for a in b.arcs if a.end in kills), None)
    kb = arc.end if arc and arc.end else max(kills, key=lambda k: k.b_s - k.a_s)
    ks, ke = kb.a_s, kb.b_s
    boss = (kb.label or (arc.boss if arc else "") or "THE BOSS").upper()
    shots: list[Shot] = []
    intro = Shot(ks - 1.0, ks + 6.0, speed=0.75)
    intro.fx.append({"type": "letterbox", "t0": ks - 1.0, "t1": ks + 6.0, "bar": 0.1})
    intro.pushes.append((ks, ks + 6.0, 0.16))
    intro.sfx += [(ks - 1.0, "riser", -7.0), (ks + 1.5, "boom", -3.0)]
    intro.cards += [
        Card(boss, ks + 1.6, 3.0, "caps", 0.42, 1.2),
        Card("BOSS FIGHT", ks + 2.2, 2.4, "hook", 0.54, 0.6),
    ]
    shots.append(intro)
    hits = [t for t in b.parry_times if ks + 8 <= t <= ke - 6]
    if len(hits) < 4:
        span = (ke - 6) - (ks + 8)
        hits = [ks + 8 + span * i / 5 for i in range(1, 6)]
    last = -9.0
    picked: list[float] = []
    for t in hits:
        if t - last >= 1.5 and len(picked) < 6:
            picked.append(t)
            last = t
    for t in picked:
        s = Shot(t - 0.5, t + 0.5)
        s.punches.append((t, 1.2, True))
        s.flashes.append(t)
        s.sfx.append((t - 0.5, "whoosh", -11.0))
        shots.append(s)
    if arc and arc.deaths:
        for d in arc.deaths[-4:]:
            s = Shot(d.t_s - 4.5, d.t_s + 0.8, speed=3.0)
            s.sfx.append((d.t_s - 0.05, "hit", -5.0))
            s.fx.append({"type": "rgb", "t": d.t_s, "dur_s": 0.15})
            shots.append(s)
    fin = Shot(ke - 4.0, ke + 3.5)
    fin.ramps.append((ke - 0.3, ke + 1.8, 0.3))
    fin.pushes.append((ke - 4.0, ke, 0.2))
    fin.freezes.append(ke + 0.2)
    fin.sfx += [(ke - 0.9, "epic_drop", -3.0), (ke + 0.2, "fanfare", -8.0)]
    fin.cards += [
        Card(boss, ke + 0.4, 2.0, "caps", 0.38, 1.1),
        Card("DEFEATED", ke + 1.2, 2.2, "caps", 0.5, 1.3, "#E8B923"),
    ]
    shots.append(fin)
    return Screenplay(
        "trailer",
        "The Boss Trailer",
        f"{boss} sold like a game trailer: a slow title reveal, a rapid montage, the toll in "
        "deaths, then the fall.",
        shots,
        title=f"{boss.title()}: The Trailer",
        fit=0.55 + (0.25 if arc and arc.deaths else 0.0),
        why=[
            "Slow, letterboxed reveal with a riser into a bass drop on the name",
            "The fight is cut to half-second slices on the hits, each with a whoosh and flash",
            "The deaths fly past at 3x, so the toll shows without a counter",
            "Ends on a slow-mo kill, a freeze, a fanfare and a gold DEFEATED",
        ],
        music="orchestral trailer",
    )


def countdown(b: Bible, rng: random.Random, n: int = 5, fmt: str = "short") -> Screenplay | None:
    """Top N moments, counted down, each treated to suit what it is."""
    pool = sorted(
        (x for x in b.beats if x.kind in ("funny", "kill", "parries", "boss", "moment", "fight")),
        key=lambda x: -x.weight,
    )
    pre, post = (3.5, 2.5) if fmt == "short" else (5.0, 4.0)
    chosen: list[Beat] = []
    for x in pool:
        # A moment hidden by a menu or loading screen would be cut later and leave a number out
        if all(abs(x.t_s - y.t_s) > 30.0 for y in chosen) and (
            b.live_share(*_win(x, pre, post)) >= LIVE_MIN
        ):
            chosen.append(x)
        if len(chosen) == n:
            break
    if len(chosen) < max(4, n - 1):
        return None
    chosen.sort(key=lambda x: x.weight)  # worst first, best last
    shots: list[Shot] = []
    for i, x in enumerate(chosen):
        num = len(chosen) - i
        t = x.t_s
        s = Shot(*_win(x, pre, post))
        s.cards.append(Card(f"#{num}", s.a + 0.1, 1.1, "caps", 0.14, 1.5 if num > 1 else 2.0))
        s.sfx.append((s.a, "whoosh", -9.0))
        if x.kind == "funny":
            s.freezes.append(t + 0.3)
            s.sfx.append((t + 0.3, "bonk", -8.0))
        elif x.kind == "kill":
            s.ramps.append((t - 0.3, t + 1.5, 0.35))
            s.sfx.append((t - 0.9, "victory_hit", -6.0))
        elif x.kind == "parries":
            s.pushes.append((t - 2.0, t, 0.2))
            s.flashes.append(t)
        else:
            s.punches.append((t, 1.22, True))
            s.flashes.append(t)
        if num == 1:
            s.ramps.append((t - 0.4, t + 1.5, 0.4))
            s.sfx.append((t - 0.9, "epic_drop", -3.0))
        shots.append(s)
    return Screenplay(
        "countdown",
        f"Top {len(chosen)} Countdown",
        "A ranked countdown from the weakest to the best, each moment treated to suit it.",
        shots,
        format=fmt,
        title=f"Top {len(chosen)} Moments From This Stream",
        fit=min(1.0, 0.3 + sum(x.weight for x in chosen) / len(chosen) * 0.5),
        why=[
            "Weakest first, so the video gets better as it goes",
            "Funny moments freeze on the punchline, kills slow down, parries push in",
            "The number card slams in with a whoosh; the #1 gets the biggest treatment",
        ],
        music="driving, rising",
    )


def _won_fights(b: Bible) -> list[Beat]:
    return [
        x for x in b.of("fight")
        if x.t_s - x.a_s >= 20.0 and not x.note.endswith("lost") and _shown(b, x)
    ]  # fmt: skip


def fightstory(b: Bible, rng: random.Random) -> Screenplay | None:
    """The best boss fight of the recording as one idea."""
    fights = _won_fights(b)
    if not fights:
        return None
    return _fight_play(b, max(fights, key=lambda x: (x.weight, x.t_s - x.a_s)), False)


def fightstories(b: Bible, rng: random.Random) -> list[Screenplay]:
    """One idea per boss beaten in the recording (in the order they happened). Where wins
    can't be read off the screen, only the best fight of each named boss counts."""
    fights = _won_fights(b)
    if not b.banners_seen:
        best: dict[str, Beat] = {}
        for f in sorted(fights, key=lambda x: (x.weight, x.t_s - x.a_s)):
            best[f.label] = f
        if len(best) > 1:
            best.pop("", None)
        fights = list(best.values())
    plays = [(f, _fight_play(b, f, len(fights) > 1)) for f in fights]
    return [sp for _, sp in sorted(plays, key=lambda p: p[0].a_s) if sp is not None][:10]


def _fight_play(b: Bible, best: Beat, many: bool) -> Screenplay | None:
    """One whole boss fight, condensed: how it starts, its best exchange, how it ends."""
    t0, t1 = best.a_s, best.t_s
    shots = [Shot(t0 - 0.5, t0 + 3.5)]
    hits = [t for t in b.parry_times if t0 + 4.5 <= t <= t1 - 8.0]
    at = (t0 + t1) / 2 - 5.0
    if hits:  # the 12 s with the most parries: the fight's best exchange
        at = max(hits, key=lambda h: sum(1 for t in hits if h - 1.0 <= t <= h + 11.0)) - 1.0
    peak = Shot(at, at + 12.0)
    if shots[0].b <= peak.a and peak.b <= t1 - 4.0:
        shots.append(peak)
    shots.append(Shot(t1 - 3.5, t1 + 2.5))
    if len(shots) < 3:
        return None
    boss = best.label or "The boss"
    return Screenplay(
        f"fight_{int(t0)}" if many else "fight",
        f"The Whole Fight: {boss}" if many else "The Whole Fight",
        "One boss fight from the first swing to the final blow, with nothing cut from the ending.",
        shots, title=f"{boss}: The Whole Fight", fit=0.5 + 0.4 * best.weight,
        why=["Opens as the fight starts, so the viewer knows what is at stake",
             "The middle is the busiest exchange of the fight, not an arbitrary stretch",
             "Ends on the final blow and the defeat, never before the victory"],
        music="driving",
    )  # fmt: skip


RECIPES: dict[str, Recipe] = {
    "slowburn": slowburn,
    "grief": grief,
    "replay": replay,
    "trailer": trailer,
    "bossrush": bossrush,
    "montage": montage,
    "fight": fightstories,
    "countdown": countdown,
}


def propose(b: Bible, seed: int = 0, duration_s: float | None = None) -> list[Screenplay]:
    """Every idea this recording supports, best fit first."""
    out: list[Screenplay] = []
    for key, fn in RECIPES.items():
        res = fn(b, random.Random(f"{b.asset_id}:{key}:{seed}"))
        for sp in res if isinstance(res, list) else [res]:
            if sp is None:
                continue
            sp.shots = [s for s in sp.shots if b.live_share(s.a, s.b) >= LIVE_MIN]
            if len(sp.shots) >= 3:
                sp.seed = seed
                out.append(fit_to(sp, duration_s or b.duration_s))
    if len(b.of("funny", "kill", "parries", "boss", "moment")) >= 8:
        v = countdown(b, random.Random(f"{b.asset_id}:video:{seed}"), 8, "video")
        if v is not None:
            v.key, v.name, v.seed = "countdown_video", f"Top {len(v.shots)} (full video)", seed
            v.shots = [s for s in v.shots if b.live_share(s.a, s.b) >= LIVE_MIN]
            out.append(fit_to(v, duration_s or b.duration_s))
    return sorted((s for s in out if s.shots), key=lambda s: -s.fit)
