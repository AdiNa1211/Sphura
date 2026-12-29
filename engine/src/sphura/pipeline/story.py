"""The story of one recording: what happened, in order, and how the pieces connect.

The signals, the judge and the event scan already know single moments. Here they become a
small story bible: beats (a death, a boss falling, a funny instant, a cutscene, a parry
chain) and arcs (the deaths a boss dealt before it finally fell). The creative recipes in
`concepts` read this, never the raw analysis, so a new idea needs no new detection."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any

ARC_GAP_S = 900.0  # deaths further apart than this are different fights
ARC_END_S = 1500.0  # a kill this soon after the last death ends the arc
PARRY_GAP_S, PARRY_MIN = 8.0, 3
MIN_QUALITY = 6
DEATH_DEDUP_S = 20.0  # one fall can show up as two death screens
LIVE_BEFORE = 0.6  # a death needs this much live gameplay in the 5 s before it
FIGHT_TAIL_S = 15.0  # a death or kill this long after the fight HUD went belongs to that fight
FALL_FIGHT_S = 28.0  # a lost attempt lasts at least this long; shorter HUD runs are the way back
FALL_DARK = 0.36  # the respawn's loading screen: darker than this share of the stream's median
FALL_WINDOW_S = (4.5, 14.0)  # it starts this long after the fight HUD goes (a fade is sooner)
LOAD_DIM, LOAD_CALM = 0.65, 1.1  # a loading screen: dim and nearly still (of the stream's median)
LOAD_S = (8.0, 17.0)  # how long a respawn loads; a boss's phase change is black for 4 s at most
LOAD_AFTER_S = 12.5  # it starts this soon after the fight HUD goes
LOAD_LOST_S = (8.5, 11.5)  # stricter where the HUD was not seen
LOAD_NEAR_S = 300.0  # and there only this close to a proven death
LOAD_FIGHT, LOAD_FURY = 1.1, 1.4  # motion before it: in the fight, or in 10 s without a HUD
# Once a few respawns are proven, their loading screen is known: others like it count too, if the
# picture before was one steady shot (you lie there). Fast travel and menus cut and flicker
LIKE_S, LIKE_MIN, LIKE_DARK, LIKE_WAKE = 1.0, 2, 0.30, 1.65  # length, proven ones, dim, wake
LIKE_FURY, LIKE_CUT, LIKE_FLICKER = 0.54, 1.75, 0.12  # motion before; cuts and flicker at the end
LIKE_DIM, LIKE_CALM = (0.325, 0.56), 0.42  # the screen itself: its mean light and motion
LOAD_WAKE = 1.4  # you respawn standing; a closed menu goes straight back to running
LIE_S = 8.5  # from the fatal hit to the loading screen
PHASE_S = 12.0  # the HUD back this soon, with no loading screen, is the boss's next phase
PHASE_GAP_S = 45.0  # a boss's phases, with a cutscene between them, are one attempt
FALL_RESUME_S = 8.0  # the HUD back within this time is a phase change, not a new attempt
DEATH_IN_FIGHT_S = 4.0  # with fights known, a death screen counts only this close to one
SAME_BOSS_GAP_S = 7200.0  # attempts at one named boss are one arc, however long the break
BANNER_NEAR_S = (6.0, 8.0)  # a defeat banner this long before / after the HUD goes ends the fight


@dataclass(frozen=True, slots=True)
class Beat:
    kind: str  # death | kill | funny | cutscene | boss | parries | moment
    t_s: float  # the instant: where a death begins, a boss falls, the joke lands
    a_s: float  # the span the beat lives in
    b_s: float
    label: str = ""  # who or what, as the judge read it
    weight: float = 0.5  # 0-1: how strong
    note: str = ""  # what happens, in the judge's words


@dataclass(frozen=True, slots=True)
class Arc:
    """Deaths against one boss, then the kill (None when the fight was left unfinished)."""

    deaths: tuple[Beat, ...]
    end: Beat | None
    boss: str

    @property
    def start_s(self) -> float:
        return self.deaths[0].a_s

    @property
    def won(self) -> bool:
        return self.end is not None


@dataclass(slots=True)
class Bible:
    asset_id: str
    duration_s: float
    vertical: bool
    game: str = ""
    beats: list[Beat] = field(default_factory=list)
    arcs: list[Arc] = field(default_factory=list)
    speech: list[tuple[float, float, str]] = field(default_factory=list)
    parry_times: list[float] = field(default_factory=list)
    fights: list[Any] = field(default_factory=list)  # encounters: the fight HUD's on-screen runs
    live: Any = None  # per signal hop: real gameplay on screen (no menu, black or still frame)
    hop_s: float = 0.5
    motion: Any = None  # per signal hop: picture motion relative to the stream's median
    banners_seen: bool = False  # a defeat banner was found, so a fight's win can be told

    def live_share(self, a: float, b: float) -> float:
        """Share of a..b that is live gameplay; 1.0 when the signals are unknown."""
        if self.live is None or b <= a:
            return 1.0
        i, j = int(a / self.hop_s), max(int(b / self.hop_s), int(a / self.hop_s) + 1)
        seg = self.live[i:j]
        return float(seg.mean()) if len(seg) else 1.0

    @property
    def verified(self) -> bool:
        """Fights were found, so every claim of combat can be checked against them."""
        return bool(self.fights)

    def fight_at(self, t: float, before: float = 0.0, after: float = 0.0) -> Any:
        return next((f for f in self.fights if f.start_s - before <= t <= f.end_s + after), None)

    def energy(self, a: float, b: float) -> float:
        """Mean motion over a..b against the stream's median (1.0 = ordinary)."""
        if self.motion is None or b <= a:
            return 1.0
        i = int(a / self.hop_s)
        seg = self.motion[i : max(int(b / self.hop_s), i + 1)]
        return float(seg.mean()) if len(seg) else 1.0

    def of(self, *kinds: str) -> list[Beat]:
        return [b for b in self.beats if b.kind in kinds]

    def digest(self) -> str:
        """A compact text view for the creative director (the LLM)."""
        lines = [f"Game: {self.game or 'unknown'}; length {self.duration_s / 60:.0f} min"]
        for i, a in enumerate(self.arcs):
            end = f"won at {_t(a.end.t_s)}" if a.end else "never beaten here"
            lines.append(f"Arc {i}: {a.boss}: {len(a.deaths)} deaths from {_t(a.start_s)}, {end}")
        for b in sorted(self.beats, key=lambda x: -x.weight)[:24]:
            lines.append(f"{b.kind} @{_t(b.t_s)} w{b.weight:.1f} {b.label} {b.note}"[:140])
        return "\n".join(lines)


def _t(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def build(
    asset_id: str,
    duration_s: float,
    vertical: bool,
    game: str,
    deaths: list[Any],
    kills: list[Any],
    parries: list[Any],
    moments: list[dict[str, Any]],
    speech: list[tuple[float, float, str]] | None = None,
    live: Any = None,
    hop_s: float = 0.5,
    motion: Any = None,
    fights: list[Any] | None = None,
    banners: list[tuple[float, float]] | None = None,
    dim: Any = None,
    cut_fights: list[Any] | None = None,
    cuts: Any = None,
) -> Bible:
    """deaths / kills / parries: the event scan's objects. moments: the judge's, as dicts
    (a, b, peak, category, tags, names, title, what, quality). fights: where the fight HUD
    was on screen; banners: (first, last) time of each boss-defeated banner. dim: per signal
    hop, brightness relative to the recording's median. cut_fights: fights whose start or end
    the scan missed; they only help to tell a death from a phase change. cuts: per signal hop,
    how much the picture jumps, relative to the recording's median."""
    bible = Bible(asset_id, duration_s, vertical, game, speech=list(speech or []),
                  fights=sorted(fights or [], key=lambda f: f.start_s), live=live,
                  hop_s=hop_s, motion=motion)  # fmt: skip
    names = [
        (m["a"], m["b"], n) for m in moments
        for n in [_boss_name(m.get("names") or [], game)] if n
    ]  # fmt: skip
    banners = banners or []
    bible.banners_seen = bool(banners)
    huds = sorted([*bible.fights, *(cut_fights or [])], key=lambda f: f.start_s)
    loads = _respawns(bible, dim, huds, banners, cuts)
    falls = [*loads, *(t for t in _falls(bible, dim, banners) if not _phase(huds, t, loads))]
    falls = [t for i, t in enumerate(falls)
             if i < len(loads) or all(abs(t - x) >= DEATH_DEDUP_S for x in loads)]  # fmt: skip
    dead: list[Beat] = [
        Beat("death", t, max(0.0, t - 6.0), t + 4.0, _name_at(names, t), 0.6, "fell in the fight")
        for t in falls
    ]
    for d in sorted(deaths, key=lambda d: d.start_s):
        if any(abs(d.start_s - x.t_s) < DEATH_DEDUP_S for x in dead):
            continue
        if not _died(d, moments) or not _real_death(bible, d, banners):
            continue
        if dim is not None and _phase(huds, d.start_s, loads):
            continue
        label = _name_at(names, d.start_s)
        dead.append(Beat("death", d.start_s, max(0.0, d.start_s - 6.0), d.end_s, label, 0.5))
    dead = _settle(sorted(dead, key=lambda b: b.t_s))
    won = [
        Beat("kill", k.end_s, k.start_s, k.end_s, _name_at(names, k.end_s), 0.9)
        for k in sorted(kills, key=lambda k: k.end_s)
        if not bible.verified or bible.fight_at(k.end_s, FIGHT_TAIL_S, FIGHT_TAIL_S)
    ]  # a boss bar with no fight HUD around it is a cutscene's gold, not a boss
    if banners:  # every fight's end was read for the banner, so a fall without one is a guess
        won = _banner_wins(bible, names, banners)
    bible.parry_times = sorted(p.t_s for p in parries)
    bible.beats += dead + won
    bible.arcs = _arcs(dead, won)
    bible.beats += [c for c in _parry_chains(parries) if not bible.fight_at(c.t_s)]
    bible.beats += _fight_beats(bible, dead, names, banners)
    for m in moments:
        j_tags, cat = set(m.get("tags") or ()), str(m.get("category") or "")
        q = int(m.get("quality") or 0)
        kind = (
            "funny" if "funny" in j_tags or cat == "funny" else
            "cutscene" if "cutscene" in j_tags or cat == "cinematic" else
            "boss" if "boss" in j_tags else "moment"
        )  # fmt: skip
        if q < MIN_QUALITY and kind != "cutscene":
            continue
        if bible.verified and kind in ("moment", "boss") and not _corroborated(bible, m):
            continue  # the judge calls it combat, but no fight HUD, parry or death backs it up
        bible.beats.append(Beat(kind, float(m["peak"]), float(m["a"]), float(m["b"]),
                                _boss_name(m.get("names") or [], game), min(q / 10, 1.0),
                                str(m.get("what") or "")[:90]))  # fmt: skip
    bible.beats.sort(key=lambda b: b.t_s)
    return bible


def _real_death(bible: Bible, d: Any, banners: list[tuple[float, float]]) -> bool:
    """A death needs live gameplay just before it, and not a won fight's fade-out after it."""
    if bible.live is not None and bible.live_share(d.start_s - 5.0, d.start_s) < LIVE_BEFORE:
        return False
    if bible.verified and bible.fight_at(d.start_s, 0.0, DEATH_IN_FIGHT_S) is None:
        return False  # a shrine, a menu or a cutscene fading, not a death
    f = bible.fight_at(d.start_s, 0.0, FIGHT_TAIL_S)
    if f is not None and getattr(d, "source", "screen") != "screen":
        return not _banner_at(banners, f.end_s)  # a boss that fell leaves a banner, not a loss
    return not (bible.verified and getattr(d, "source", "screen") != "screen" and f is None)


def _respawns(
    bible: Bible, dim: Any, huds: list[Any], banners: list[tuple[float, float]], cuts: Any = None
) -> list[float]:
    """The fatal hit of every death that a respawn's loading screen proves."""
    mo, hop = bible.motion, bible.hop_s
    if dim is None or mo is None or not huds:
        return []
    n = min(len(dim), len(mo))
    ok = [dim[i] < LOAD_DIM and mo[i] < LOAD_CALM for i in range(n)]
    runs: list[tuple[float, float]] = []
    i = 0
    while i < n:
        j = i
        while j < n and ok[j]:
            j += 1
        if (LOAD_S[0] <= (j - i) * hop <= LOAD_S[1] and min(dim[i:j]) < FALL_DARK
                and bible.energy(j * hop, j * hop + 3.0) < LOAD_WAKE):  # fmt: skip
            runs.append((i * hop, j * hop))
        i = j + 1
    out: list[float] = []
    lost: list[float] = []
    seen: list[float] = []  # how long the proven ones loaded
    for a, b in runs:
        f = next((f for f in reversed(huds) if f.end_s <= a + 1.0), None)
        if f is not None and a - f.end_s <= LOAD_AFTER_S:
            if (_banner_at(banners, f.end_s) is None
                    and bible.energy(f.start_s, f.end_s) >= LOAD_FIGHT):  # fmt: skip
                out.append(min(f.end_s, a - LIE_S))
                seen.append(b - a)
        elif (LOAD_LOST_S[0] <= b - a <= LOAD_LOST_S[1]
                and bible.energy(a - 12.0, a - 2.0) >= LOAD_FURY):  # fmt: skip
            lost.append(a - LIE_S)
    # The HUD scan can miss an attempt: believed only after a proven one, near one, before a win
    proven = list(out)
    for t in lost:
        last = max((x for x in proven if x < t), default=None)
        if last is None or any(last < x < t for x, _ in banners):
            continue
        if any(abs(t - x) < LOAD_NEAR_S for x in proven):
            out.append(t)
    for t in _alike(bible, dim, cuts, seen):
        if all(abs(t - x) >= DEATH_DEDUP_S for x in out):
            out.append(t)
    return sorted(out)


def _alike(bible: Bible, dim: Any, cuts: Any, seen: list[float]) -> list[float]:
    """Deaths the HUD scan has no fight for: the same loading screen as the proven ones, after
    a steady shot of the player lying there."""
    mo, hop = bible.motion, bible.hop_s
    if cuts is None or mo is None or len(seen) < LIKE_MIN:
        return []
    usual = sorted(seen)[len(seen) // 2]
    n = min(len(dim), len(mo), len(cuts))

    def part(xs: Any, a: float, b: float) -> Any:
        return xs[max(0, int(a / hop)) : max(1, int(b / hop))]

    out: list[float] = []
    i = 0
    while i < n:
        j = i
        while j < n and dim[j] < LOAD_DIM and mo[j] < LOAD_CALM:
            j += 1
        a, b = i * hop, j * hop
        if (
            j > i
            and a > 12.0
            and abs(b - a - usual) <= LIKE_S
            and min(dim[i:j]) < LIKE_DARK
            and LIKE_DIM[0] <= float(part(dim, a + 2, b - 1.5).mean()) <= LIKE_DIM[1]
            and float(part(mo, a + 2, b - 1.5).mean()) <= LIKE_CALM
            and bible.energy(b, b + 3.0) < LIKE_WAKE
            and bible.energy(a - 12.0, a - 2.0) >= LIKE_FURY
            and float(part(cuts, a - 4.0, a - 0.5).mean()) <= LIKE_CUT
            and float(part(dim, a - 6.0, a - 1.0).std()) <= LIKE_FLICKER
        ):
            out.append(a - LIE_S)
        i = j + 1
    return out


def _phase(huds: list[Any], t: float, loads: list[float]) -> bool:
    """The boss's HUD came straight back and nothing loaded: the fight went on."""
    if any(abs(t - x) < DEATH_DEDUP_S for x in loads):
        return False
    f = next((f for f in reversed(huds) if f.end_s <= t + 3.0 and t - f.end_s < FIGHT_TAIL_S), None)
    return f is not None and any(0 < g.start_s - f.end_s < PHASE_S for g in huds)


def _falls(bible: Bible, dim: Any, banners: list[tuple[float, float]]) -> list[float]:
    """When each lost attempt ended. The boss's HUD goes without a victory banner, the player
    lies there for some seconds, then the respawn loads on a dark screen. A phase change
    brings the HUD straight back, and walking off never loads."""
    if dim is None:
        return []
    out: list[float] = []
    for i, f in enumerate(bible.fights):
        if f.end_s - f.start_s < FALL_FIGHT_S or _banner_at(banners, f.end_s) is not None:
            continue
        after = bible.fights[i + 1].start_s - f.end_s if i + 1 < len(bible.fights) else 1e9
        if after < FALL_RESUME_S:
            continue
        i0, i1 = int(f.end_s / bible.hop_s), int((f.end_s + FALL_WINDOW_S[1]) / bible.hop_s)
        dark = [k * bible.hop_s for k, v in enumerate(dim[i0:i1]) if v < FALL_DARK]
        if dark and dark[0] >= FALL_WINDOW_S[0]:
            out.append(f.end_s)
    return out


def _boss_name(names: list[Any], game: str) -> str:
    """The first name that isn't the game's own title (the judge reads that off the overlay)."""
    title = set(re.findall(r"[a-z0-9]+", game.lower()))
    for n in names:
        words = re.findall(r"[a-z0-9]+", str(n).lower())
        if {"incense", "shrine", "confirm", "press"} & set(words):
            continue  # a prompt on the screen, not a name
        if words and not all(any(t.startswith(w) for t in title) for w in words):
            return str(n)
    return ""


def _banner_at(banners: list[tuple[float, float]], t: float) -> float | None:
    return next((a for a, _ in banners if t - BANNER_NEAR_S[0] <= a <= t + BANNER_NEAR_S[1]), None)


def _banner_wins(
    bible: Bible, names: list[tuple[float, float, str]], banners: list[tuple[float, float]]
) -> list[Beat]:
    """The bosses that fell on screen: one per banner, from the start of the winning attempt
    (a phase change hides the HUD for a moment) to the banner."""
    out: dict[float, Beat] = {}
    begin = last = attempt = float("-inf")
    for f in bible.fights:
        if f.start_s - last >= FALL_RESUME_S:
            begin = f.start_s
        if f.start_s - last >= PHASE_GAP_S:
            attempt = f.start_s
        last = f.end_s
        t = _banner_at(banners, f.end_s)
        if t is not None and t not in out:
            # A long winning attempt may have shown the name only early on
            told = Counter(n for a, b, n in names if b >= attempt and a <= t).most_common(1)
            name = _name_at(names, t) or (told[0][0] if told else "")
            out[t] = Beat("kill", t, begin, t, name, 0.9)
    return list(out.values())


def _corroborated(bible: Bible, m: dict[str, Any]) -> bool:
    """A judged combat moment is real when a fight, a parry chain or a death is in it."""
    a, b = float(m["a"]), float(m["b"])
    if any(f.start_s - 2.0 <= float(m["peak"]) <= f.end_s + 6.0 for f in bible.fights):
        return False  # the fight beat already stands for it
    return any(a <= t <= b for t in bible.parry_times)


def _fight_beats(
    bible: Bible,
    deaths: list[Beat],
    names: list[tuple[float, float, str]],
    banners: list[tuple[float, float]],
) -> list[Beat]:
    """One beat per fight: where it starts, ends and pays off (the banner, else the HUD
    going), and whether the player won."""
    out: list[Beat] = []
    for f in bible.fights:
        lost = any(f.end_s - LIE_S - 1.0 <= d.t_s <= f.end_s + FIGHT_TAIL_S for d in deaths)
        banner = _banner_at(banners, f.end_s)
        payoff = banner if banner is not None else f.end_s
        hits = sum(1 for t in bible.parry_times if f.start_s <= t <= f.end_s)
        w = 0.45 + min(hits, 20) / 40 + (0.1 if banner is not None else 0.0)
        w = min(w, 1.0) * (0.7 if lost else 1.0)
        if hits == 0 and banner is None:
            w = min(w, 0.3)  # HUD alone proves a fight, not a highlight
        outcome = "lost" if lost else ("won" if banner is not None else "ended")
        tail = 4.0 if banner is not None else 0.5
        out.append(Beat("fight", payoff, f.start_s, min(bible.duration_s, f.end_s + tail),
                        _name_at(names, (f.start_s + f.end_s) / 2), w,
                        f"{hits} parries, {outcome}"))  # fmt: skip
    return out


_DIED = re.compile(r"player dies|\bdied\b|\bdies\b|\bdeath\b|killed by|defeats? the player", re.I)


def _died(d: Any, moments: list[dict[str, Any]]) -> bool:
    """A red-then-black death screen is certain. A dim-and-back flicker also fires on menus
    and cutscene fades, so it counts only where the judge saw the player die."""
    if getattr(d, "source", "screen") == "screen":
        return True
    return any(
        m["a"] - 10.0 <= d.start_s <= m["b"] + 10.0
        and (_DIED.search(str(m.get("what") or "")) or "player dies" in (m.get("tags") or ()))
        for m in moments
    )


def _name_at(names: list[tuple[float, float, str]], t: float) -> str:
    near = [n for a, b, n in names if a - 120.0 <= t <= b + 30.0]
    return Counter(near).most_common(1)[0][0] if near else ""


def _arcs(deaths: list[Beat], kills: list[Beat]) -> list[Arc]:
    arcs: list[Arc] = []
    group: list[Beat] = []
    for d in [*deaths, None]:
        if d is not None and (not group or _same_fight(group, d)):
            group.append(d)
            continue
        if group:
            last = group[-1].t_s
            end = next((k for k in kills if last < k.t_s <= last + ARC_END_S), None)
            told = Counter(b.label for b in group if b.label).most_common(1)
            boss = told[0][0] if told else (end.label if end else "")
            arcs.append(Arc(tuple(group), end, boss or "the boss"))
        group = [d] if d is not None else []
    return arcs


def _settle(dead: list[Beat]) -> list[Beat]:
    """The judge reads a boss's name off the screen and sometimes misreads it. A rare name
    between attempts at the same well-attested boss is that boss."""
    seen = Counter(d.label for d in dead if d.label)
    sure = {n for n, c in seen.items() if c >= 3}
    out = list(dead)
    for i, d in enumerate(dead):
        if d.label in sure:
            continue
        near = [
            next((x.label for x in side if x.label in sure), "")
            for side in (reversed(dead[:i]), dead[i + 1 :])
        ]
        if near[0] and near[0] == near[1]:
            out[i] = replace(d, label=near[0])
    return out


def _same_fight(group: list[Beat], d: Beat) -> bool:
    gap = d.t_s - group[-1].t_s
    known = next((b.label for b in reversed(group) if b.label), "")
    if known and d.label and known != d.label:
        return False
    return gap <= (SAME_BOSS_GAP_S if known and known == d.label else ARC_GAP_S)


def _parry_chains(parries: list[Any]) -> list[Beat]:
    out: list[Beat] = []
    run: list[float] = []
    for t in [*sorted(p.t_s for p in parries), None]:
        if t is not None and (not run or t - run[-1] <= PARRY_GAP_S):
            run.append(t)
            continue
        if len(run) >= PARRY_MIN:
            out.append(
                Beat(
                    "parries",
                    run[len(run) // 2],
                    run[0] - 2.0,
                    run[-1] + 2.0,
                    "",
                    min(len(run) / 10, 1.0),
                    f"{len(run)} parries in a row",
                )
            )
        run = [t] if t is not None else []
    return out
