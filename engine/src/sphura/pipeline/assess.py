"""Editorial readiness of a finished Short: deterministic measures of the rendered file,
each with a plain pass/watch/fix verdict. It says whether the edit is clean and finished.
It is NOT a prediction of views, likes or retention."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

NOTE = "Editorial readiness, not a view prediction."
GRID_S = 0.25  # measurement step on the Short's timeline
QUIET_DB = -45.0  # below this a step is silent
STILL_LEVELS = 1.0  # mean gray-level change between steps under which the picture is still
ACCENT_JUMP_DB = 6.0  # a step this much louder than what came just before is an accent
FIRST_ACCENT_OK_S, FIRST_ACCENT_WATCH_S = 2.0, 3.5
DEAD_OK, DEAD_WATCH = 0.08, 0.20  # share of the Short that is silent and still
DEAD_RUN_OK_S = 1.5
LUFS_RANGE = (-16.0, -10.0)
PEAK_MAX_DB = -1.0
BLUR_OK, BLUR_WATCH = 150.0, 80.0  # median sharpness of frames (see pipeline.cover)
LENGTH_OK_S = (8.0, 60.0)
PICTURE_OK, PICTURE_WATCH = 0.03, 0.10  # share of the game picture that is black or frozen


def levels_db(pcm: npt.NDArray[np.float32], sr: int) -> npt.NDArray[np.float32]:
    """Loudness (dBFS, RMS) of every GRID_S step."""
    step = int(sr * GRID_S)
    n = len(pcm) // step
    if n == 0:
        return np.zeros(0, np.float32)
    rms = np.sqrt((pcm[: n * step].reshape(n, step) ** 2).mean(axis=1))
    return np.asarray(20 * np.log10(np.maximum(rms, 1e-6)), np.float32)


def first_audio_accent(db: npt.NDArray[np.float32]) -> float | None:
    """Time of the first step that is clearly louder than just before it, or 0 when the
    Short opens on a loud step."""
    audible = db[db > QUIET_DB]
    if audible.size == 0:
        return None
    if db[0] >= float(np.median(audible)) + 3.0 and db[0] > -35.0:
        return 0.0
    for i in range(1, len(db)):
        before = float(db[max(0, i - 2) : i].mean())
        if db[i] - before >= ACCENT_JUMP_DB and db[i] > -35.0:
            return round(i * GRID_S, 2)
    return None


def dead_air(db: npt.NDArray[np.float32], motion: npt.NDArray[np.float32]) -> tuple[float, float]:
    """(share of the Short, longest run in seconds) that is silent and still. `motion`
    is the mean gray-level change per step; both arrays are on the GRID_S grid."""
    n = min(len(db), len(motion))
    if n == 0:
        return 0.0, 0.0
    dead = (db[:n] < QUIET_DB) & (motion[:n] < STILL_LEVELS)
    longest = run = 0
    for d in dead:
        run = run + 1 if d else 0
        longest = max(longest, run)
    return float(dead.mean()), longest * GRID_S


def text_share(spans: list[tuple[float, float]], duration_s: float) -> float:
    """Share of the Short that has text on screen (spans may overlap)."""
    if duration_s <= 0 or not spans:
        return 0.0
    edges = sorted((max(0.0, a), min(duration_s, b)) for a, b in spans if b > a)
    covered, end = 0.0, 0.0
    for a, b in edges:
        a = max(a, end)
        if b > a:
            covered += b - a
            end = b
    return covered / duration_s


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    value: str
    status: str  # ok | watch | fix | info
    note: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "value": self.value, "status": self.status, "note": self.note}


def checks(m: dict[str, Any]) -> list[Check]:
    """Verdicts for the measures in `m` (any may be None when it couldn't be measured)."""
    out: list[Check] = []
    fa = m.get("first_accent_s")
    if fa is None:
        out.append(Check("First accent", "none found", "fix", "No hit, sound jump or cut opens it"))
    else:
        s = "ok" if fa <= FIRST_ACCENT_OK_S else "watch" if fa <= FIRST_ACCENT_WATCH_S else "fix"
        out.append(Check("First accent", f"{fa:.1f} s", s, "Something should land within 2 s"))
    share, run = m.get("dead_air_share"), m.get("longest_dead_s")
    if share is not None and run is not None:
        s = "ok" if share <= DEAD_OK and run <= DEAD_RUN_OK_S else (
            "watch" if share <= DEAD_WATCH else "fix")  # fmt: skip
        out.append(Check("Dead air", f"{share:.0%} (longest {run:.1f} s)", s,
                         "Silent and still stretches"))  # fmt: skip
    lufs, peak = m.get("loudness_lufs"), m.get("peak_db")
    if lufs is not None:
        s = "ok" if LUFS_RANGE[0] <= lufs <= LUFS_RANGE[1] else "watch"
        out.append(Check("Loudness", f"{lufs:.1f} LUFS", s, "Shorts sit around -14 LUFS"))
    if peak is not None:
        out.append(Check("Peak", f"{peak:.1f} dBFS", "ok" if peak <= PEAK_MAX_DB else "watch",
                         "Above -1 dBFS can clip after upload"))  # fmt: skip
    blur = m.get("sharpness")
    if blur is not None:
        s = "ok" if blur >= BLUR_OK else "watch" if blur >= BLUR_WATCH else "fix"
        out.append(Check("Sharpness", f"{blur:.0f}", s, "Soft or smeared picture scores low"))
    dead, run = m.get("unusable_share"), m.get("unusable_run_s")
    if dead is not None and run is not None:
        s = "ok" if dead <= PICTURE_OK else "watch" if dead <= PICTURE_WATCH else "fix"
        hint = "Black or frozen game picture: menus, loading, empty screens"
        out.append(Check("Dead picture", f"{dead:.0%} (longest {run:.1f} s)", s, hint))
    dur = m.get("duration_s")
    if dur is not None:
        s = "ok" if LENGTH_OK_S[0] <= dur <= LENGTH_OK_S[1] else "watch"
        out.append(Check("Length", f"{dur:.0f} s", s, "8 to 60 s keeps it a Short"))
    if m.get("text_share") is not None:
        out.append(Check("Text on screen", f"{m['text_share']:.0%} of the time", "info",
                         "Captions, hook and narration lines"))  # fmt: skip
    return out


def readiness(cs: list[Check]) -> str:
    fixes = sum(c.status == "fix" for c in cs)
    watch = sum(c.status == "watch" for c in cs)
    if fixes:
        return "needs work"
    return "ready" if watch <= 1 else "review"
