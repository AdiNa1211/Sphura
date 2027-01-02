"""The sound of a boss ranking video: every shot's own sound, music written for each part and a
few effects, mixed so the player's voice stays on top."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
import numpy.typing as npt

from sphura.pipeline import score

RATE = 48_000
F = npt.NDArray[np.float32]
VOICE, FACE, GAME, UNDER = 0.125, 0.075, 0.058, 0.03  # loudness (rms) of a line, a face, a fight
MUSIC = 0.085
BUSY = {"loud": 0.30, "face": 0.62, "bright": 0.80}  # the music's level under those shots


def _rms(x: F) -> float:
    return float(np.sqrt((x * x).mean()) + 1e-6)


def _t(d: float) -> npt.NDArray[np.float64]:
    return np.arange(int(d * RATE)) / RATE


def _dark(x: npt.NDArray[np.float64], cut: float) -> npt.NDArray[np.float64]:
    q = np.fft.rfftfreq(len(x), 1 / RATE)
    low = np.fft.irfft(np.fft.rfft(x) / np.sqrt(1 + (q / cut) ** 4), len(x))
    return np.asarray(low, np.float64)


def effects() -> dict[str, F]:
    """The sounds, made here: nothing is borrowed, so nothing can be claimed."""
    rng = np.random.default_rng(3)

    def noise(d: float) -> npt.NDArray[np.float64]:
        return rng.standard_normal(int(d * RATE))

    def fall(t: Any, f0: float, f1: float, speed: float) -> Any:
        return np.sin(2 * np.pi * np.cumsum(f0 + f1 * np.exp(-t * speed)) / RATE)

    out: dict[str, Any] = {}
    t = _t(1.4)
    boom = np.tanh(2 * fall(t, 34, 70, 9) * np.exp(-t * 3.2))
    boom += 0.35 * _dark(noise(1.4), 900) * np.exp(-t * 14)
    out["boom"] = boom
    t = _t(0.35)
    out["hit"] = np.tanh(2.2 * fall(t, 60, 150, 40) * np.exp(-t * 11))
    out["hit"] += 0.5 * _dark(noise(0.35), 4200) * np.exp(-t * 38)
    t = _t(0.12)
    out["tick"] = np.tanh(1.6 * fall(t, 90, 160, 60) * np.exp(-t * 30))
    out["tick"] += 0.35 * noise(0.12) * np.exp(-t * 90)
    t = _t(0.45)
    out["whoosh"] = _dark(noise(0.45), 3000) * np.sin(np.pi * t / 0.45) ** 2 * 1.6
    t = _t(0.34)
    wave = np.maximum(900 + 700 * np.sin(2 * np.pi * 9 * t) - 1500 * t, 90)
    out["scratch"] = np.sin(2 * np.pi * np.cumsum(wave) / RATE) * 0.35 * np.exp(-t * 5)
    rub = _dark(noise(0.34), 2600) * np.abs(np.sin(2 * np.pi * 9 * t))
    out["scratch"] += rub * 0.8 * np.exp(-t * 4)
    t = _t(1.1)
    out["stamp"] = np.tanh(2.4 * fall(t, 42, 110, 22) * np.exp(-t * 5))
    out["stamp"] += 0.7 * _dark(noise(1.1), 5200) * np.exp(-t * 30)
    t = _t(1.0)
    out["riser"] = _dark(noise(1.0), 5000) * t**2.4 * 0.9
    t = _t(1.5)
    beat = np.zeros_like(t)
    for at, gain in ((0.0, 1.0), (0.22, 0.7), (0.85, 1.0), (1.07, 0.7)):
        u = np.maximum(t - at, 0)
        beat += gain * (t >= at) * fall(u, 48, 30, 30) * np.exp(-u * 14)
    out["heart"] = beat * 1.3
    t = _t(2.0)
    ring = sum(
        np.sin(2 * np.pi * f * t) * np.exp(-t * (1.6 + 0.3 * i)) * np.minimum(t / 0.01, 1) * 0.28
        for i, f in enumerate((293.7, 440.0, 587.3, 740.0))
    )
    out["win"] = ring + 0.6 * np.concatenate([boom, np.zeros(len(t) - len(boom))])
    return {k: np.asarray(x / np.abs(x).max(), np.float32) for k, x in out.items()}


def _fade(n: int, a: float = 0.008, b: float = 0.03) -> F:
    e = np.ones(n, np.float32)
    i, j = min(int(a * RATE), n // 2), min(int(b * RATE), n // 2)
    if i:
        e[:i] = np.linspace(0, 1, i)
    if j:
        e[-j:] *= np.linspace(1, 0, j)
    return e[:, None]


def _music(e: dict[str, Any], n: int, step: Callable[[float], None]) -> F:
    out = np.zeros(n, np.float32)
    parts = e["music"]
    for k, m in enumerate(parts):
        end = parts[k + 1]["at"] if k + 1 < len(parts) else e["at"]
        d = end - m["at"]
        if d < 0.5:
            continue
        bar = 240 / m["bpm"]
        calm = m["mood"] in ("funk", "bounce")  # these start with the beat at once
        drop = 0.0 if calm else min(4 * bar, d / 3)
        x = score.compose(score.ScorePlan(d + 0.4, m["bpm"], 0.0, drop, m["mood"], m["seed"]))
        x = np.interp(np.arange(int(len(x) * RATE / score.RATE)) * score.RATE / RATE,
                      np.arange(len(x)), x).astype(np.float32)  # fmt: skip
        x *= MUSIC * 10 ** (m["gain"] / 20) / _rms(np.asarray(x, np.float32))
        i = int(m["at"] * RATE)
        x = x[: n - i]
        tail = min(int(0.35 * RATE), len(x))
        x[len(x) - tail :] *= np.linspace(1, 0, tail, dtype=np.float32)
        out[i : i + len(x)] += x
        step((k + 1) / len(parts))
    return out


def mix(e: dict[str, Any], sounds: list[F], step: Callable[[float], None]) -> F:
    """The whole track (n, 2). `sounds`: each shot's own sound, stereo, 48 kHz."""
    n = int((e["at"] + 0.3) * RATE)
    voice = np.zeros((n, 2), np.float32)
    level = np.ones(n, np.float32)
    for s, x in zip(e["shots"], sounds, strict=True):
        i = int(s["at"] * RATE)
        x = x[: max(n - i, 0)]
        if not len(x) or s["mode"] == "black":
            continue
        loud, mode = s.get("loud"), s["mode"]
        want = VOICE if loud else FACE if mode == "face" else GAME
        if mode in ("hide", "blur", "list"):
            want = UNDER
        gain = min(want / _rms(x), 9.0 if loud else 5.0)
        voice[i : i + len(x)] += np.tanh(x * gain * 1.1) * _fade(len(x))
        key = "loud" if loud else "face" if mode == "face" else "bright" if s.get("bright") else ""
        if key:
            level[i : i + int(s["d"] * RATE)] = BUSY[key]
    k = int(0.16 * RATE)  # the music moves out of the way, it doesn't jump
    c = np.cumsum(np.pad(level, (k, k), mode="edge"), dtype=np.float64)
    level = np.asarray((c[k:] - c[:-k])[:n] / k, np.float32)
    band = _music(e, n, step) * level
    made = effects()
    for name, at, gain in e["fx"]:
        i = max(int(at * RATE), 0)
        x = made[name][: max(n - i, 0)] * gain * 0.42
        band[i : i + len(x)] += x
    return np.asarray(np.tanh((voice + band[:, None]) * 1.15) * 0.93, np.float32)
