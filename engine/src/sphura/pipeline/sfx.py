"""Sound design, synthesised from scratch (no sample packs, nothing to license).

whoosh: swept noise for transitions; riser: tension build into a big moment;
hit: sub-bass thump that accents impacts without masking the game's own sound;
boom: long bass drop under the key moment.
"""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import numpy.typing as npt

RATE = 48000
Audio = npt.NDArray[np.float32]


def _t(dur: float) -> npt.NDArray[np.float64]:
    return np.arange(int(dur * RATE)) / RATE


def _lowpass(x: npt.NDArray[np.float64], cutoff: npt.NDArray[np.float64]) -> Audio:
    """One-pole low-pass with a per-sample cutoff (for sweeps)."""
    a = 1 - np.exp(-2 * np.pi * np.clip(cutoff, 20, RATE / 2.5) / RATE)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc += a[i] * (x[i] - acc)
        y[i] = acc
    return y.astype(np.float32)


def _norm(x: Audio, peak: float = 0.7) -> Audio:
    m = float(np.max(np.abs(x))) or 1.0
    return (x / m * peak).astype(np.float32)


def whoosh(dur: float = 0.45, rng: np.random.Generator | None = None) -> Audio:
    rng = rng or np.random.default_rng(1)
    t = _t(dur)
    u = t / dur
    env = np.sin(np.pi * u) ** 1.5
    cutoff = 400 + 7000 * np.sin(np.pi * u) ** 2
    bright = _lowpass(rng.standard_normal(len(t)), cutoff)
    dull = _lowpass(rng.standard_normal(len(t)), cutoff * 0.25)
    return _norm(((bright - 0.6 * dull) * env).astype(np.float32), 0.5)


def riser(dur: float = 1.4, rng: np.random.Generator | None = None) -> Audio:
    rng = rng or np.random.default_rng(2)
    t = _t(dur)
    u = t / dur
    noise = _lowpass(rng.standard_normal(len(t)), 300 + 9000 * u**2)
    freq = 180 + 900 * u**2
    tone = np.sin(2 * np.pi * np.cumsum(freq) / RATE)
    x = (0.7 * noise + 0.3 * tone) * u**2.2
    x[-int(0.01 * RATE) :] *= np.linspace(1, 0, int(0.01 * RATE))  # cut off sharply, no click
    return _norm(x.astype(np.float32), 0.45)


def hit(dur: float = 0.35) -> Audio:
    t = _t(dur)
    freq = 45 + 70 * np.exp(-t * 30)
    body = np.sin(2 * np.pi * np.cumsum(freq) / RATE) * np.exp(-t * 11)
    click = np.random.default_rng(3).standard_normal(len(t)) * np.exp(-t * 400) * 0.25
    return _norm(np.tanh(1.8 * (body + click)).astype(np.float32), 0.6)


def boom(dur: float = 1.6) -> Audio:
    t = _t(dur)
    freq = 30 + 55 * np.exp(-t * 4)
    x = np.sin(2 * np.pi * np.cumsum(freq) / RATE) * np.exp(-t * 2.2)
    x += 0.3 * np.random.default_rng(4).standard_normal(len(t)) * np.exp(-t * 60)
    return _norm(np.tanh(2.2 * x).astype(np.float32), 0.75)


# --- Death and kill sounds -------------------------------------------------------------------


def _saw(
    freq: npt.NDArray[np.float64], bright: float | npt.NDArray[np.float64] = 1.0
) -> npt.NDArray[np.float64]:
    """A band-limited sawtooth that follows `freq` (Hz per sample). `bright` 0..1 tilts the
    spectrum: low is a dull wah, high is a brassy blare."""
    ph = 2 * np.pi * np.cumsum(freq) / RATE
    out = np.zeros(len(freq))
    top = int(min(16, RATE / 2.2 / max(float(np.max(freq)), 1.0)))
    for k in range(1, top + 1):
        out += np.sin(k * ph) / k ** (1.0 + 2.2 * (1.0 - np.asarray(bright)))
    return out


def _env(n: int, attack: float, release: float, hold: float = 0.0) -> npt.NDArray[np.float64]:
    e = np.ones(n)
    a, r = max(1, int(attack * RATE)), max(1, int(release * RATE))
    e[:a] = np.linspace(0, 1, min(a, n))
    e[max(0, n - r) :] *= np.linspace(1, 0, min(r, n))
    return e


def _echo(x: Audio, delay: float = 0.11, decay: float = 0.35, taps: int = 5) -> Audio:
    """A short tail so a dry synth sits like a hit in a room."""
    out = np.concatenate([x, np.zeros(int(delay * taps * RATE) + 1, np.float32)])
    for i in range(1, taps + 1):
        d = int(delay * i * RATE)
        out[d : d + len(x)] += x * (decay**i)
    return out


def sad_trombone() -> Audio:
    """Wah, wah, wah, waaah: four falling brass notes, the last one sags."""
    notes = [(233.1, 0.0, 0.42), (220.0, 0.46, 0.42), (207.7, 0.92, 0.42), (196.0, 1.38, 1.5)]
    out = np.zeros(int(3.1 * RATE))
    for k, (f, t0, dur) in enumerate(notes):
        n = int(dur * RATE)
        t = np.arange(n) / RATE
        last = k == len(notes) - 1
        sag = (1 - 0.07 * np.clip((t - 0.35) / 1.1, 0, 1)) if last else 1.0
        vib = 1 + (
            0.012 * np.clip((t - 0.25) / 0.4, 0, 1) * np.sin(2 * np.pi * 5.6 * t) if last else 0.0
        )
        wah = 0.35 + 0.65 * np.sin(np.pi * np.clip(t / (0.3 if not last else 0.5), 0, 1)) ** 1.2
        x = _saw(f * sag * vib * np.ones(n), wah) * _env(n, 0.03, 0.12 if not last else 0.45)
        i = int(t0 * RATE)
        out[i : i + n] += x[: len(out) - i]
    return _norm(np.tanh(1.4 * _echo(out.astype(np.float32), 0.09, 0.25, 3)), 0.8)


def bonk() -> Audio:
    """A cartoon bonk, then a slide-whistle fall."""
    n = int(1.5 * RATE)
    t = np.arange(n) / RATE
    thunk = np.sin(2 * np.pi * np.cumsum(260 * np.exp(-t * 18) + 90) / RATE) * np.exp(-t * 14)
    click = np.random.default_rng(5).standard_normal(n) * np.exp(-t * 300) * 0.5
    u = np.clip((t - 0.28) / 0.9, 0, 1)
    whistle_f = 1900 * (1 - u) ** 1.4 + 260 + 14 * np.sin(2 * np.pi * 9 * t)
    whistle = (
        np.sin(2 * np.pi * np.cumsum(whistle_f) / RATE) * _env(n, 0.01, 0.2) * (t > 0.28) * 0.45
    )
    return _norm(np.tanh(1.6 * (thunk + click + whistle)).astype(np.float32), 0.8)


def game_over() -> Audio:
    """A falling 8-bit jingle that ends on a long dying note."""
    freqs = [659, 622, 587, 554, 523, 494, 466, 440]
    n = int(2.2 * RATE)
    out = np.zeros(n)
    t0 = 0.0
    for f in freqs:
        m = int(0.1 * RATE)
        ph = np.cumsum(np.full(m, float(f))) / RATE
        sq = np.where((ph % 1.0) < 0.25, 1.0, -1.0) * _env(m, 0.004, 0.02)
        i = int(t0 * RATE)
        out[i : i + m] += sq * 0.5
        t0 += 0.1
    m = int(1.1 * RATE)
    tt = np.arange(m) / RATE
    fq = 392 * (1 - 0.55 * (tt / 1.1) ** 1.5)
    ph = np.cumsum(fq) / RATE
    low = (
        np.where((ph % 1.0) < 0.5, 1.0, -1.0)
        * _env(m, 0.004, 0.4)
        * (0.8 + 0.2 * np.sin(2 * np.pi * 12 * tt))
    )
    i = int(0.82 * RATE)
    out[i : i + m] += low[: n - i] * 0.55
    return _norm(out.astype(np.float32), 0.7)


def _crash(dur: float, seed: int) -> Audio:
    t = _t(dur)
    noise = np.random.default_rng(seed).standard_normal(len(t))
    hp = noise - _lowpass(noise, np.full(len(t), 3500.0))  # a high-passed hiss
    return (hp * np.exp(-t * 2.6)).astype(np.float32)


def _stab(freqs: list[float], dur: float, bright: float = 0.9) -> Audio:
    n = int(dur * RATE)
    out = sum(_saw(np.full(n, f), bright) for f in freqs) * _env(n, 0.012, dur * 0.5)
    return np.asarray(out, np.float32)


def victory_hit() -> Audio:
    """A boss falls: a sub-bass drop and a brass power chord on one hit, a cymbal tail after."""
    n = int(3.0 * RATE)
    out = np.zeros(n, np.float32)
    out[: len(boom(2.2))] += boom(2.2) * 0.95
    chord = _stab([98.0, 147.0, 196.0, 294.0], 1.6)
    out[: len(chord)] += _norm(chord, 0.55)
    snap = np.random.default_rng(6).standard_normal(int(0.25 * RATE)) * np.exp(
        -np.arange(int(0.25 * RATE)) / RATE * 28
    )
    out[: len(snap)] += snap.astype(np.float32) * 0.5
    cr = _crash(2.8, 7)
    out[: len(cr)] += _norm(cr, 0.4)
    return _norm(np.tanh(1.3 * out), 0.85)


def fanfare() -> Audio:
    """Short rising brass: three steps up and a held top note."""
    steps = [(196.0, 0.0, 0.22), (261.6, 0.24, 0.22), (329.6, 0.48, 0.22), (392.0, 0.72, 1.4)]
    out = np.zeros(int(2.6 * RATE), np.float32)
    for f, t0, d in steps:
        x = _stab([f, f * 1.5, f * 2.0], d, 0.95)
        i = int(t0 * RATE)
        out[i : i + len(x)] += x[: len(out) - i]
    cr = _norm(_crash(2.4, 8), 0.2)
    k = int(0.72 * RATE)
    n = min(len(cr), len(out) - k)
    out[k : k + n] += cr[:n]
    return _norm(np.tanh(1.2 * _echo(out, 0.08, 0.3, 3))[: int(2.8 * RATE)], 0.8)


def epic_drop() -> Audio:
    """A reversed-cymbal swell that lands on a huge hit at 0.9 s."""
    lead = int(0.9 * RATE)
    n = lead + int(2.6 * RATE)
    out = np.zeros(n, np.float32)
    swell = _crash(0.9, 9)[::-1] * np.linspace(0.1, 1, lead)
    out[:lead] += _norm(swell.astype(np.float32), 0.45)
    impact = victory_hit()[: n - lead]
    out[lead : lead + len(impact)] += impact
    return _norm(out, 0.85)


SOUNDS = {
    "whoosh": whoosh, "riser": riser, "hit": hit, "boom": boom,
    "sad_trombone": sad_trombone, "bonk": bonk, "game_over": game_over,
    "victory_hit": victory_hit, "fanfare": fanfare, "epic_drop": epic_drop,
}  # fmt: skip

# What the editor offers for the death and kill tracks: id -> (label, seconds before the sound's
# main moment that it starts). A sound is placed so that main moment lands on the event.
DEATH_SOUNDS = {
    "sad_trombone": "Sad trombone",
    "bonk": "Bonk and slide whistle",
    "game_over": "Game over jingle",
}
KILL_SOUNDS = {"victory_hit": "Victory hit", "fanfare": "Brass fanfare", "epic_drop": "Epic drop"}
ONSET_S = {"epic_drop": 0.9}  # a lead-in before the hit; the others start on the moment
_CACHE: dict[str, Audio] = {}


def sound(kind: str) -> Audio:
    if kind not in _CACHE:
        _CACHE[kind] = SOUNDS[kind]().astype(np.float32)
    return _CACHE[kind]


def length_s(kind: str) -> float:
    return len(sound(kind)) / RATE


def mix_track(events: list[dict[str, Any]], duration_s: float) -> Audio:
    """events: {"kind", "out_s" (when it peaks/starts on the output timeline), "gain_db"} and,
    for editable sounds, "trim_s" (skip this much of the start) and "dur_s" (play this long).
    Risers end at out_s and whooshes are centred on it; others start there."""
    track = np.zeros(int(duration_s * RATE) + 1, np.float32)
    for ev in events:
        full = sound(ev["kind"])
        a0 = int(max(0.0, ev.get("trim_s", 0.0)) * RATE)
        b0 = len(full) if ev.get("dur_s") is None else min(len(full), a0 + int(ev["dur_s"] * RATE))
        snd = full[a0:b0].copy()
        if len(snd) < 8:
            continue
        fade = min(len(snd), int(0.03 * RATE))
        snd[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
        lead = min(len(snd), int(0.004 * RATE))
        if ev.get("trim_s", 0.0) > 0 and lead:
            snd[:lead] *= np.linspace(0, 1, lead, dtype=np.float32)  # a split edge: no click
        gain = 10 ** (ev.get("gain_db", 0.0) / 20)
        at = ev["out_s"]
        if ev["kind"] == "riser":
            at -= len(snd) / RATE
        elif ev["kind"] == "whoosh":
            at -= len(snd) / RATE / 2
        i = int(at * RATE)
        a, b = max(0, i), min(len(track), i + len(snd))
        if b > a:
            track[a:b] += snd[a - i : b - i] * gain
    return track


def duck_expression(
    spans: list[tuple[float, float, float]], attack: float = 0.04, release: float = 0.3
) -> str:
    """An ffmpeg volume expression that dips the game audio under each (start, end, depth_db)
    span: down over `attack`, held, back up over `release`."""
    terms = [
        f"(1-{1 - 10 ** (-d / 20):.3f}*clip((t-{a - attack:.3f})/{attack},0,1)"
        f"*clip(({b + release:.3f}-t)/{release},0,1))"
        for a, b, d in spans
    ]
    return "*".join(terms) or "1"


def write_wav(path: Path | BinaryIO, mono: Audio) -> None:
    pcm = (np.clip(mono, -1, 1) * 32767).astype("<i2")
    stereo = np.repeat(pcm[:, None], 2, axis=1)
    with wave.open(path if not isinstance(path, Path) else str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(stereo.tobytes())
