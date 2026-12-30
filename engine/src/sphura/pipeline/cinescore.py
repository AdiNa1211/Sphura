"""A score written for one edit: it knows where the hits, the silences and the last line are.

Every beat of the story has its own musical job (a near miss gets a heartbeat that is cut off,
the climb gets the full rhythm, the last line gets the opening motif back in major). All of it
is synthesised here, so it is original music with nothing to license. Numpy only."""

from __future__ import annotations

import random
import re
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from sphura.pipeline import score

RATE = 48000
F = npt.NDArray[np.float64]


@dataclass(slots=True)
class Cue:
    """One shot, as the score sees it. Times are seconds of the finished video."""

    role: str
    t0: float
    t1: float
    hit: float | None = None  # a blow lands here
    line: float | None = None  # an on-screen line appears here
    up: bool = False


@dataclass(frozen=True, slots=True)
class Palette:
    bpm: tuple[int, ...]
    chords: tuple[tuple[int, tuple[int, int, int]], ...]  # bass note, triad (from the key)
    last: tuple[tuple[int, tuple[int, int, int]], ...]  # the final exchange
    drums: float
    brass: float
    pluck: float
    kick: tuple[int, ...] = (0, 6, 8, 14)
    tom: tuple[int, ...] = (3, 4, 11, 12, 13, 15)
    light: bool = False


# Semitones from the key's root, two octaves under middle C
_I, _VI, _III, _VII = (
    (-12, (12, 15, 19)),
    (-16, (8, 12, 15)),
    (-9, (10, 15, 19)),
    (-14, (10, 14, 17)),
)
_IV, _V = (-7, (12, 17, 20)), (-5, (11, 14, 19))
PALETTES: dict[str, Palette] = {
    "cinematic": Palette((118, 120, 122), (_I, _VI, _III, _VII), (_VI, _VII, _V), 1.0, 1.0, 1.0),
    "epic": Palette(
        (126, 128, 132),
        (_I, _III, _VII, _IV),
        (_VI, _VII, _V),
        1.1,
        1.3,
        0.8,
        (0, 3, 6, 8, 11, 14),
        (2, 4, 10, 12, 13, 15),
    ),
    "dark": Palette(
        (96, 100), (_I, _I, _VI, _V), (_VI, _IV, _V), 0.95, 1.1, 0.7, (0, 8), (6, 14, 15)
    ),
    "playful": Palette(
        (108, 112, 116),
        (_I, _IV, _I, _V),
        (_IV, _V, _V),
        0.45,
        0.25,
        1.2,
        (0, 8),
        (4, 12),
        light=True,
    ),
}


ORCHESTRA = "orchestra"
# The bands that suit each palette: its own orchestra, or one of the styles in `score`
BANDS: dict[str, tuple[str, ...]] = {
    "cinematic": (ORCHESTRA, "dark", "trap", "epic", "tension"),
    "epic": (ORCHESTRA, "phonk", "drill", "epic", "drift", "trap", "rage"),
    "dark": (ORCHESTRA, "tension", "dark", "drill"),
    "playful": (ORCHESTRA, "funk", "bounce"),
}
ASKED = (
    ("drift", r"\bdrift"),
    ("phonk", r"\bphonk"),
    ("drill", r"\bdrill\b"),
    ("trap", r"\btrap (?:music|beat|track|song)"),
    ("rage", r"\bsynth"),
    ("epic", r"\btaiko|war drums"),
    ("funk", r"\bfunky?\b"),
    (ORCHESTRA, r"\borchestra"),
)


def pick_band(palette: str, words: str, used: list[str], rng: random.Random) -> str:
    """The band for a new video: the one asked for, else one not heard lately (`used` has the
    newest first)."""
    for name, said in ASKED:
        if re.search(said, words.lower()):
            return name
    pool = BANDS.get(palette, BANDS["cinematic"])
    ago = {b: used.index(b) if b in used else len(used) + 1 for b in pool}
    fresh = sorted(pool, key=lambda b: -ago[b])[: max(len(pool) // 2, 1)]
    return rng.choice(fresh)


def tempo(palette: str, seed: int, band: str = ORCHESTRA) -> int:
    if band in score.MOODS:
        return round(score.base_bpm(band, seed))
    p = PALETTES.get(palette, PALETTES["cinematic"])
    return random.Random(f"{seed}:bpm").choice(p.bpm)


def hz(midi: float) -> float:
    return float(440.0 * 2 ** ((midi - 69) / 12))


def _t(d: float) -> F:
    return np.arange(max(int(d * RATE), 1)) / RATE


def _filter(x: F, fc: float, high: bool = False, steep: int = 4) -> F:
    n = len(x) + 2048
    size = 1 << (n - 1).bit_length()
    f = np.fft.rfftfreq(size, 1 / RATE)
    r = np.maximum(f, 1e-3) / fc
    gain = 1 / np.sqrt(1 + (1 / r if high else r) ** steep)
    if x.ndim == 2:
        gain = gain[:, None]
    return np.asarray(np.fft.irfft(np.fft.rfft(x, size, axis=0) * gain, size, axis=0)[: len(x)])


class _Band:
    """The instruments, each note made once."""

    def __init__(self, seed: int) -> None:
        self.rng = np.random.default_rng(seed)
        self._made: dict[tuple[Any, ...], F] = {}

    def once(self, key: tuple[Any, ...], make: Callable[[], F]) -> F:
        if key not in self._made:
            self._made[key] = make()
        return self._made[key]

    def noise(self, n: int) -> F:
        return np.asarray(self.rng.standard_normal(n))

    def pluck(self, m: float, d: float = 2.2) -> F:
        """A plucked string (Karplus-Strong), one period at a time."""

        def make() -> F:
            p = RATE / hz(m)
            n, fr = int(p), p - int(p)
            b = _filter(self.noise(n * 4), 6500)[:n]
            b = b - 0.8 * np.roll(b, n // 7)
            h = np.convolve([1 - fr, fr], [0.12, 0.76, 0.12]) * 0.9965
            total = int(d * RATE)
            y = np.zeros(total + n + 4)
            y[4 : 4 + n] = b
            i, block = 4 + n, n - 2
            while i < len(y):
                j = min(i + block, len(y))
                y[i:j] = sum(h[k] * y[i - (n - 1) - k : j - (n - 1) - k] for k in range(4))
                i = j
            out = y[4 : 4 + total] * np.exp(-_t(d)[:total] * 1.1)
            return out / max(float(np.abs(out).max()), 1e-6)

        return self.once(("pluck", m, d), make)

    def drum(self, big: bool) -> F:
        def make() -> F:
            t = _t(1.6 if big else 0.6)
            f = (52 if big else 88) + (75 if big else 90) * np.exp(-t * 28)
            body = np.sin(2 * np.pi * np.cumsum(f) / RATE) * np.exp(-t * (3.6 if big else 9))
            skin = np.sin(2 * np.pi * np.cumsum(f * 1.59) / RATE) * np.exp(-t * 14) * 0.3
            slap = _filter(self.noise(len(t)), 2600) * np.exp(-t * 45) * 0.55
            return np.tanh(1.7 * (body + slap + skin))

        return self.once(("drum", big), make)

    def click(self) -> F:
        def make() -> F:
            t = _t(0.12)
            n = _filter(self.noise(len(t)), 1800, high=True) * np.exp(-t * 60)
            return 0.5 * n + 0.5 * np.sin(2 * np.pi * 820 * t) * np.exp(-t * 70)

        return self.once(("click",), make)

    def sub(self, d: float) -> F:
        def make() -> F:
            t = _t(d)
            f = 34 + 46 * np.exp(-t * 3.5)
            return np.tanh(1.6 * np.sin(2 * np.pi * np.cumsum(f) / RATE) * np.exp(-t * 4.2 / d))

        return self.once(("sub", d), make)

    def strings(self, m: float, d: float, cut: float, attack: float, release: float) -> F:
        """A section: six detuned players with slow vibrato, spread across the room."""

        def make() -> F:
            t = _t(d + release)
            out = np.zeros((len(t), 2))
            for _ in range(6):
                detune = 2 ** (self.rng.normal(0, 7) / 1200)
                rate, phase = 4.6 + self.rng.random(), self.rng.random() * 6
                bend = 1 + 0.0035 * np.sin(2 * np.pi * rate * t + phase) * np.minimum(1, t / 0.7)
                saw = 2 * ((np.cumsum(hz(m) * detune * bend) / RATE + self.rng.random()) % 1) - 1
                angle = (self.rng.uniform(-0.8, 0.8) + 1) * np.pi / 4
                out[:, 0] += saw * np.cos(angle)
                out[:, 1] += saw * np.sin(angle)
            env = np.minimum(1, t / attack) * np.clip((d + release - t) / release, 0, 1)
            return _filter(out, cut) / 6**0.5 * env[:, None]

        return self.once(("strings", m, round(d, 3), cut, attack, release), make)

    def short(self, m: float) -> F:
        def make() -> F:
            t = _t(0.26)
            s = sum(
                2 * ((hz(m) * d * t + q) % 1) - 1
                for d, q in ((0.996, 0.1), (1, 0.4), (1.004, 0.7), (2.001, 0.2))
            )
            return _filter(np.asarray(s) / 4, 2900) * np.minimum(1, t / 0.008) * np.exp(-t * 12)

        return self.once(("short", m), make)

    def brass(self, m: float, d: float) -> F:
        def make() -> F:
            t = _t(d + 0.5)
            s = np.asarray(
                sum(
                    2 * ((hz(m) * q * t + z) % 1) - 1
                    for q, z in ((0.997, 0.2), (1.003, 0.6), (0.5, 0.1))
                )
            )
            w = np.exp(-t * 1.6)
            env = np.minimum(1, t / 0.05) * np.clip((d + 0.5 - t) / 0.5, 0, 1)
            x = _filter(s, 420) * (1 - w) + _filter(s, 1900) * w
            return np.asarray(np.tanh(1.3 * x) * env * 0.6)

        return self.once(("brass", m, round(d, 3)), make)

    def riser(self, d: float) -> F:
        t = _t(d)
        u = t / d
        n = self.noise(len(t))
        bright = _filter(_filter(n, 7000), 900, high=True)
        return (_filter(n, 900) * (1 - u) + bright * u) * u**2.4


@dataclass(slots=True)
class _Mix:
    n: int
    dry: F = field(init=False)
    wet: F = field(init=False)

    def __post_init__(self) -> None:
        self.dry, self.wet = np.zeros((self.n, 2)), np.zeros((self.n, 2))

    def put(self, x: F, t: float, gain: float, pan: float = 0.0, send: float = 0.3) -> None:
        i = int(t * RATE)
        if not 0 <= i < self.n or gain <= 0:
            return
        x = x[: self.n - i]
        if x.ndim == 1:
            a = (pan + 1) * np.pi / 4
            x = np.stack([x * np.cos(a), x * np.sin(a)], 1) * 1.2
        self.dry[i : i + len(x)] += x * gain
        self.wet[i : i + len(x)] += x * gain * send

    def stop(self, t: float, fade: float = 0.03) -> None:
        """Everything that is sounding ends here."""
        i, k = int(t * RATE), max(int(fade * RATE), 1)
        if not 0 < i < self.n:
            return
        k = min(k, self.n - i)
        for bus in (self.dry, self.wet):
            bus[i : i + k] *= np.linspace(1, 0, k)[:, None]
            bus[i + k :] = 0


class _Writer:
    def __init__(self, cues: list[Cue], total: float, palette: str, seed: int, band: str) -> None:
        self.p = PALETTES.get(palette, PALETTES["cinematic"])
        r = random.Random(f"{seed}:score")
        self.cues, self.total = cues, total
        self.beat = 60.0 / tempo(palette, seed, band)
        self.mood = score.MOODS.get(band)
        self.bars = 0  # of the band's rhythm so far
        scale = score.MINOR_PENTA if self.mood is None or self.mood.minor else score.MAJOR_PENTA
        self.riff = [r.choice(scale) for _ in range(16)]
        self.key = 38 + r.choice((-2, 0, 0, 1, 3))  # D2 and around
        steps = r.choice(((12, 10, 7), (12, 14, 10), (15, 14, 12), (7, 10, 5), (12, 7, 8)))
        self.motif = [self.key + 24 + s for s in steps]
        major = r.choice(
            (
                (12, 14, 16, 19, 24, 19, 16, 12),
                (12, 16, 19, 24, 21, 19, 16, 12),
                (7, 12, 16, 19, 24, 16, 14, 12),
            )
        )
        self.answer = [self.key + 24 + s for s in major]
        self.b = _Band(seed)
        self.m = _Mix(int((total + 0.3) * RATE))
        self.count = 0  # which note of the motif the flurry is on

    # ---- phrases

    def hit(self, t: float, g: float = 1.0, long: float = 1.8, brass: bool = True) -> None:
        g *= 0.55 if self.p.light else 1.0
        self.m.put(self.b.drum(True), t, 1.05 * g)
        self.m.put(self.b.sub(long), t, 0.95 * g, 0, 0.1)
        if brass and self.p.brass > 0.5:
            self.m.put(self.b.brass(self.key, 0.8), t, 0.42 * g * self.p.brass, -0.2, 0.4)
            self.m.put(self.b.brass(self.key + 7, 0.8), t, 0.28 * g * self.p.brass, 0.2, 0.4)

    def say_motif(self, t: float, g: float = 0.55, gap: float = 0.3) -> None:
        for i, n in enumerate(self.motif):
            self.m.put(
                self.b.pluck(n),
                t + i * gap,
                g * (1.1 - 0.12 * i) * self.p.pluck,
                (-0.25, 0.2, 0.0)[i % 3],
                0.6,
            )

    def pad(
        self,
        notes: list[int],
        t: float,
        d: float,
        g: float,
        cut: float = 1200,
        attack: float = 0.3,
        release: float = 0.3,
    ) -> None:
        d = min(d, self.total - t)
        if d <= 0.05:
            return
        for n in notes:
            self.m.put(
                self.b.strings(self.key + n, d, cut, min(attack, d / 2), release), t, g, 0, 0.5
            )

    def rise(self, t0: float, t1: float, g: float = 0.2) -> None:
        if t1 - t0 > 0.25:
            self.m.put(self.b.riser(t1 - t0), t0, g, 0, 0.4)

    def heart(self, t0: float, t1: float, g: float = 0.8) -> None:
        d = self.b.drum(True)
        near = 0.44
        k = 0
        while t0 + k * near < t1 - 0.12:
            for off, a in ((0.0, 0.7), (0.2, 0.5)):
                n = int(0.3 * RATE)
                self.m.put(
                    d[:n] * np.linspace(1, 0, n),
                    t0 + k * near + off,
                    g * a * min(1.0, 0.75 + 0.1 * k),
                    0,
                    0.1,
                )
            k += 1

    def roll(self, t0: float, t1: float, g0: float = 0.14, g1: float = 0.62) -> None:
        step = self.beat / 4
        n = max(int((t1 - t0) / step), 1)
        for i in range(n):
            self.m.put(
                self.b.drum(False),
                t1 - (n - i) * step,
                (g0 + (g1 - g0) * (i / n) ** 1.5) * self.p.drums,
                0.3 * (-1) ** i,
                0.25,
            )

    def drive(self, t0: float, t1: float, g: float = 1.0, last: bool = False) -> None:
        """The full rhythm from t0 to t1, on the beat the climb was cut to."""
        if self.mood is not None:
            self.m.put(self._band_plays(self.mood, t1 - t0, last), t0, 0.95 * g, 0, 0.12)
            return
        p, b, m, step = self.p, self.b, self.m, self.beat / 4
        prog = p.last if last else p.chords
        bar = 4 * self.beat
        k = 0
        while t0 + k * step < t1 - 0.02:
            t = t0 + k * step
            s, n_bar = k % 16, k // 16
            root, tri = prog[n_bar % len(prog)]
            if s == 0:
                left = min(bar, t1 - t)
                if p.brass > 0.5:
                    m.put(
                        b.brass(self.key + root + 12, left * 0.85), t, 0.3 * g * p.brass, -0.2, 0.35
                    )
                    m.put(
                        b.brass(self.key + root + 19, left * 0.85), t, 0.16 * g * p.brass, 0.2, 0.35
                    )
                self.pad([x + 12 for x in tri], t, left, 0.045 * g, 2400, 0.12, 0.15)
                m.put(b.sub(0.9), t, 0.5 * g * p.drums)
                if not p.light:
                    lead = self.key + 24 + tri[(n_bar * 2 + 2) % 3] + (12 if last else 0)
                    m.put(
                        b.strings(lead, left * 0.92, 3400, 0.06, 0.2),
                        t,
                        (0.14 if last else 0.115) * g,
                        0,
                        0.55,
                    )
            note = self.key + 12 + tri[(0, 0, 2, 0, 1, 0, 2, 1)[k % 8]]
            if p.light:  # bouncing plucks instead of a string engine
                if s % 4 in (0, 2, 3):
                    m.put(
                        b.pluck(note + (0 if s % 4 else -12), 0.5),
                        t,
                        0.34 * g,
                        -0.3 if k % 2 else 0.3,
                        0.2,
                    )
                if s % 8 == 4:
                    m.put(b.click(), t, 0.4 * g, 0.2, 0.2)
            else:
                m.put(
                    b.short(note),
                    t,
                    (0.3 if k % 4 == 0 else 0.2) * g,
                    -0.35 if k % 2 else 0.35,
                    0.25,
                )
            if s in p.kick:
                m.put(b.drum(True), t, (0.95 if s in (0, 8) else 0.6) * g * p.drums, 0, 0.2)
            if s in p.tom:
                m.put(b.drum(False), t, 0.42 * g * p.drums, 0.35 * (-1) ** k, 0.25)
            k += 1

    def _band_plays(self, mood: score.Mood, d: float, last: bool) -> F:
        """The same stretch played by one of the bands of `score`, in this score's key."""
        out = np.zeros(int((d + 0.05) * score.RATE))

        def add(sig: F, at: float, gain: float = 1.0) -> None:
            i = int(at * score.RATE)
            if 0 <= i < len(out):
                sig = sig[: len(out) - i]
                out[i : i + len(sig)] += sig * gain

        step, rng = self.beat / 4, np.random.default_rng(len(self.cues))
        triad = (0, 3, 7) if mood.minor else (0, 4, 7)
        for k in range(int(np.ceil((d - 0.02) / step))):
            s, bar = k % 16, self.bars + k // 16
            root = self.key + mood.prog[bar % len(mood.prog)]
            if s == 0:
                notes = [score._hz(root + 24 + n) for n in triad]
                add(
                    score._pad(notes, 4 * self.beat),
                    k * step,
                    mood.pad_gain * (1.2 if last else 0.8),
                )
            if bar % 4 == 3 and s >= 12:  # a fill leads into the next four bars
                hit = score._taiko(False) if mood.taiko else score._snare()
                add(hit, k * step, 0.2 + 0.08 * (s - 12))
            riff = self.riff if bar % 4 < 2 else self.riff[8:] + self.riff[:8]
            score._drop_step(add, mood, s, k * step, root, self.key, riff, rng, self.beat)
        self.bars += int(np.ceil(d / (4 * self.beat)))
        out = np.tanh(1.3 * out)
        at = np.arange(int(d * RATE)) * (score.RATE / RATE)
        return np.asarray(np.interp(at, np.arange(len(out)), out))

    # ---- the story

    def play(self) -> F:
        cs = self.cues
        groups: list[list[Cue]] = []
        for c in cs:
            if groups and groups[-1][0].role == c.role:
                groups[-1].append(c)
            else:
                groups.append([c])
        for i, g in enumerate(groups):
            before = groups[i - 1][0].role if i else ""
            after = groups[i + 1] if i + 1 < len(groups) else None
            getattr(self, f"on_{g[0].role}", self.on_other)(g, before, after)
        return self._master()

    def bed(self, t0: float, t1: float, g: float = 1.0) -> None:
        self.pad([-12, 0], t0, t1 - t0, 0.14 * g, 600, 0.05, 0.12)
        self.pad([12, 19], t0, t1 - t0, 0.05 * g, 1100, 0.2, 0.12)

    def on_hook(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        a, z = g[0].t0, g[-1].t1
        self.hit(a, 1.05, 1.5)
        if self.p.light or self.mood is not None:
            self.drive(a + 0.02, z, 0.7)
        else:
            self.bed(a, z)

    def on_line(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        for c in g:
            self.hit(c.t0, 0.85, 1.0, False)
            self.say_motif((c.line if c.line is not None else c.t0) + 0.15)
            self.bed(c.t0, c.t1)

    def on_flurry(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        for c in g:
            n = self.motif[self.count % len(self.motif)]
            self.count += 1
            self.m.put(self.b.drum(True), c.t0, (0.9 + 0.04 * self.count) * self.p.drums)
            self.m.put(self.b.click(), c.t0, 0.35)
            self.m.put(self.b.pluck(n), c.t0, 0.72, 0, 0.7)
            if not self.p.light:
                self.m.put(self.b.brass(n - 24, 0.3), c.t0, 0.38, 0, 0.35)
        self.roll(g[0].t0, g[-1].t1, 0.12, 0.4)
        self.bed(g[0].t0, g[-1].t1)

    def on_face(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        """Everything stops for a face."""
        self.m.stop(g[0].t0 + 0.02)
        if before in ("flurry", "hook", "line", "punch"):
            self.hit(g[0].t0, 0.9, 1.8, False)
        for c in g:
            self.pad([0, 12, 19], c.t0, c.t1 - c.t0, 0.05, 700, 0.3, 0.1)
            self.m.put(self.b.pluck(self.key + 27), c.t0 + 0.3, 0.24, 0, 0.95)
            if c.t1 - c.t0 > 1.1:
                self.m.put(self.b.pluck(self.key + 26), c.t0 + 0.9, 0.22, 0, 0.95)

    def on_almost(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        for c in g:
            h = c.hit if c.hit is not None else (c.t0 + c.t1) / 2
            self.m.stop(c.t0 + 0.02)
            self.heart(c.t0, h)
            self.pad([24, 25], c.t0, h - c.t0, 0.065, 2800, 0.5, 0.03)
            self.rise(c.t0, h)
            self.hit(h, 1.0, 1.6)
            if c.line is not None:
                self.say_motif(max(c.line, h + 0.3))

    def on_number(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        for c in g:
            self.m.stop(c.t0)
            self.hit(c.t0, 1.05, 1.1, False)

    def on_return(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        a, z = g[0].t0, g[-1].t1
        for i, s in enumerate((12, 19, 17, 24, 22, 19)):
            if a + i * 0.4 < z + 0.2:
                self.m.put(
                    self.b.pluck(self.key + 12 + s), a + i * 0.4, 0.42 * self.p.pluck, 0, 0.8
                )
        self.pad([0, 12, 19, 24], a, z - a, 0.08, 1100, 0.2, 0.1)
        self.rise(a, z, 0.12)

    def on_turn(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        a, z = g[0].t0, g[-1].t1
        mid = (a + z) / 2 if z - a > 1.6 else z
        self.hit(a, 0.75, 1.0, False)
        self.pad([-4, 8, 15, 20, 24], a, mid - a, 0.075, 1500, 0.15, 0.1)
        self.pad([-2, 10, 17, 22, 26], mid, z - mid, 0.085, 2100, 0.08, 0.03)
        if after and after[0].role in ("climb", "climax"):
            self.rise(a, z, 0.28)
            self.roll(a, z)

    def on_climb(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        self.drive(g[0].t0, g[-1].t1, 0.8 if self.p.light else 1.0)
        self.m.stop(g[-1].t1, 0.12)

    def on_test(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        c = g[0]
        h = c.hit if c.hit is not None else c.t0 + 0.6
        z = g[-1].t1
        self.pad([24, 25], c.t0, z - c.t0, 0.07, 3000, 0.6, 0.03)
        self.hit(h, 1.0, 1.8, False)
        self.heart(h + 0.45, z)
        self.rise(max(c.t0, z - 1.6), z, 0.27)
        self.roll(max(c.t0, z - 2 * self.beat), z, 0.25, 0.68)

    def on_climax(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        a, z = g[0].t0, g[-1].t1
        h = g[-1].hit
        if h is None or h < a + 0.8:
            self.drive(a, z, 1.05, True)
            self.m.stop(z, 0.1)
            return
        self.drive(a, h, 1.08, True)
        self.m.stop(h, 0.01)  # the world holds its breath on the last blow
        self.hit(h, 1.1, 2.6, False)

    def on_release(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        a, z = g[0].t0, g[-1].t1
        if not any(c.up for c in g) and self.p.light:
            self.say_motif(a + 0.1)
            return
        self.hit(a, 0.95, 2.0, False)
        d = max(z - a - 0.2, 0.3)
        self.pad([-12, 0, 7, 12], a, d, 0.2, 1500, 0.08, 1.2)
        self.pad([19, 24, 28, 31], a, d, 0.19, 2900, 0.15, 1.2)
        gap = max(min((z - a) / 8.5, 0.6), 0.32)
        for i, n in enumerate(self.answer):
            if a + 0.05 + i * gap < z - 0.1:
                self.m.put(self.b.pluck(n, 3.0), a + 0.05 + i * gap, 0.6, 0.25 * (-1) ** i, 0.8)
        for c in g:
            if c.line is not None:
                self.hit(c.line, 0.8, 1.6, False)
                self.m.put(
                    self.b.strings(self.key + 43, min(1.8, z - c.line), 3400, 0.3, 0.8),
                    c.line,
                    0.22,
                    0,
                    0.6,
                )

    def on_button(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        self.m.stop(g[0].t0, 0.06)
        self.hit(g[0].t0, 0.8, 1.6, False)
        self.say_motif(g[0].t0 + 0.2, 0.5)
        self.bed(g[0].t0, g[-1].t1)

    def on_setup(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        a, z = g[0].t0, g[-1].t1
        if self.p.light:
            self.drive(a, z, 0.75)
            self.m.stop(z - 0.02, 0.02)  # the hard stop is the joke's timing
        else:
            self.bed(a, z)
            self.rise(a, z, 0.12)

    def on_punch(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        for c in g:
            self.m.stop(c.t0)
            self.hit(c.hit if c.hit is not None else c.t0, 1.0, 1.2, False)
            if self.p.light:
                for i, n in enumerate((3, 2, 1, 0)):
                    self.m.put(
                        self.b.pluck(self.key + 12 + n, 0.7), c.t1 - 0.75 + i * 0.17, 0.4, 0, 0.3
                    )

    def on_other(self, g: list[Cue], before: str, after: list[Cue] | None) -> None:
        self.bed(g[0].t0, g[-1].t1)

    def _master(self) -> F:
        t = _t(2.4)
        room = np.stack(
            [
                _filter(_filter(self.b.noise(len(t)), 5200), 180, high=True) * np.exp(-t * 2.3)
                for _ in "ab"
            ],
            1,
        )
        room[: int(0.012 * RATE)] = 0
        room /= np.sqrt((room**2).sum(axis=0))
        size = 1 << (self.m.n + len(t) - 1).bit_length()
        wet = np.fft.irfft(
            np.fft.rfft(self.m.wet, size, axis=0) * np.fft.rfft(room, size, axis=0), size, axis=0
        )[: self.m.n]
        x = np.tanh((self.m.dry + 0.8 * wet) * 0.75)
        k = int(0.25 * RATE)
        x = x[: int(self.total * RATE)]
        x[-k:] *= np.linspace(1, 0, k)[:, None]
        return np.asarray(x * (0.89 / max(float(np.abs(x).max()), 1e-6)))


def compose(cues: list[Cue], total: float, palette: str, seed: int, band: str = ORCHESTRA) -> F:
    """The score for a finished cut, (samples, 2)."""
    return _Writer(cues, total, palette, seed, band).play()


def write_wav(path: Path, x: F) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    tmp.replace(path)
