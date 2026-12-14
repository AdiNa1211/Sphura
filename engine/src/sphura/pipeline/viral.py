"""Viral Shorts Intelligence: what the best Shorts of a game do, measured from the videos.

A reference Short goes through the same analysis as any recording (audio extraction, speech,
audio+visual signals). On top of that this module reads its editing: cut timing, hook,
pacing, punch-ins, transitions, hit sounds, beat sync, speech and the ending. The numbers
of many references of one game become `ViralTargets`, which the highlight ranking, the
cut and the effect plan use. It learns techniques as numbers; it never copies footage.

Resolution is stated where it matters: cuts and zooms come from a 12 fps decode (about
80 ms), hits from a 10 ms onset curve. On-screen caption text is not measured (no OCR);
captions are judged by speech.
"""

from __future__ import annotations

import contextlib
import itertools
import math
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from sphura.domain.transcript import Transcript
from sphura.pipeline.signals import FRAME_H, FRAME_W, _VisualState, frame_features
from sphura.pipeline.timeline import SignalTimeline
from sphura.pipeline.wav import WavFile
from sphura.ports.media import MediaDecoder

PROFILE_VERSION = 2
FINE_FPS = 12.0
MAX_ANALYSED_S = 90.0  # Shorts are under 3 minutes; the first minute and a half tells the style
SYNC_TOL_S = 0.12
CUT_FLOOR = 0.03  # histogram distance of a cut in game footage; film cuts read far higher
CUT_PEAK_RATIO = 3.0  # a cut stands this far above the frames around it
PUNCH_MIN_GAIN = 0.035  # a quick 3.5 % scale-up is a punch-in, not camera drift
ZOOM_LAG = 6  # frames (0.5 s): one step is under a pixel, half a second is measurable

Arr = npt.NDArray[np.float32]


# ------------------------------------------------------------------ visual pass


@dataclass(slots=True)
class FineVisual:
    t: Arr
    motion: Arr
    cut: Arr
    brightness: Arr
    saturation: Arr
    log_zoom: Arr  # log zoom over the last ZOOM_LAG frames; 0 when a cut is inside the window


_SCALES = np.exp(np.linspace(-0.1, 0.25, 36))
_MAPS: dict[float, tuple[npt.NDArray[np.intp], npt.NDArray[np.intp]]] = {}


def _map(s: float, h: int, w: int) -> tuple[npt.NDArray[np.intp], npt.NDArray[np.intp]]:
    key = round(s, 4)
    if key not in _MAPS:
        yy, xx = np.mgrid[0:h, 0:w]
        yi = np.clip(np.round((h - 1) / 2 + (yy - (h - 1) / 2) / s).astype(np.intp), 0, h - 1)
        xi = np.clip(np.round((w - 1) / 2 + (xx - (w - 1) / 2) / s).astype(np.intp), 0, w - 1)
        _MAPS[key] = (yi, xi)
    return _MAPS[key]


def _soften(g: Arr) -> Arr:
    """3x3 box blur: nearest-pixel matching of a zoom needs smooth edges."""
    p = np.pad(g, 1, mode="edge")
    h, w = g.shape
    acc = np.zeros_like(g)
    for i in range(3):
        for j in range(3):
            acc += p[i : i + h, j : j + w]
    return acc / np.float32(9)


def scale_between(prev: Arr, cur: Arr) -> float:
    """Log of the zoom between two grey frames (>0: the picture grew), 0 when unsure."""
    h, w = cur.shape
    m = (slice(int(h * 0.12), int(h * 0.88)), slice(int(w * 0.12), int(w * 0.88)))
    base = float(np.abs(prev[m] - cur[m]).mean())
    if base < 1.0:  # a still picture
        return 0.0
    best, best_err = 1.0, base
    for s in _SCALES:
        yi, xi = _map(float(s), h, w)
        err = float(np.abs(prev[yi, xi][m] - cur[m]).mean())
        if err < best_err:
            best, best_err = float(s), err
    return math.log(best) if best_err < base * 0.9 else 0.0


def fine_visual(decoder: MediaDecoder, uri: str, duration_s: float) -> FineVisual:
    """The signals stage's per-frame features, at a finer step, plus the zoom between frames."""
    state = _VisualState()
    rows: list[tuple[float, float, float, float, float, float]] = []
    greys: list[Arr] = []
    since_cut = 99
    length = min(duration_s, MAX_ANALYSED_S)
    w = np.array([0.299, 0.587, 0.114], np.float32)
    batches = decoder.iter_proxy_frames(uri, 0.0, length, FINE_FPS, FRAME_W, FRAME_H, 16)
    with contextlib.closing(batches):  # type: ignore[type-var]
        for batch in batches:
            frames = np.frombuffer(batch.rgb, np.uint8).reshape(-1, FRAME_H, FRAME_W, 3)
            for t, fr in zip(batch.timestamps_s, frames, strict=True):
                motion, _nov, cut, bright, sat = frame_features(fr, state)
                grey = _soften(fr.astype(np.float32) @ w)
                since_cut = 0 if cut >= 0.3 else since_cut + 1
                greys = [*greys[-ZOOM_LAG:], grey]
                zoom = 0.0
                if len(greys) > ZOOM_LAG and since_cut >= ZOOM_LAG:
                    zoom = scale_between(greys[0], grey)
                rows.append((t, motion, cut, bright, sat, zoom))
    a = np.array(rows, np.float32).reshape(-1, 6)
    return FineVisual(a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5])


def _robust(x: Arr) -> tuple[float, float]:
    med = float(np.median(x)) if x.size else 0.0
    mad = float(np.median(np.abs(x - med))) * 1.4826 if x.size else 0.0
    return med, mad or 0.01


def cuts_and_transitions(v: FineVisual) -> tuple[list[float], list[str]]:
    """Cut times and how each one is made: hard cut, flash, dip to dark, or dissolve.

    Game footage barely changes its colour histogram across a cut (0.05 to 0.1 where a
    film cut reads 0.5), so a cut is a sharp peak against its own surroundings, not a
    fixed level."""
    if v.t.size < 4:
        return [], []
    cut = v.cut
    med, mad = _robust(cut)
    floor = max(CUT_FLOOR, med + 8 * mad)
    n = cut.size
    times: list[float] = []
    kinds: list[str] = []
    gap = int(0.25 * FINE_FPS)  # one cut per quarter second
    last = -10 * gap
    b = v.brightness
    hard_idx: list[int] = []
    for i in range(n):
        if cut[i] < floor or i - last < gap:
            continue
        near = np.concatenate([cut[max(0, i - 4) : i], cut[i + 1 : i + 5]])
        if near.size and cut[i] < CUT_PEAK_RATIO * max(float(near.mean()), 0.004):
            continue  # sustained change (fast motion), not a single jump
        last = i
        hard_idx.append(i)
        before = float(np.mean(b[max(0, i - 3) : i])) if i > 0 else float(b[i])
        after = b[i : i + 3]
        around = b[max(0, i - 2) : i + 3]
        if after.size and float(after.max()) - before > 0.22:
            kind = "flash"
        elif around.size and float(around.min()) < 0.08 < before:
            kind = "dip"
        else:
            kind = "hard"
        times.append(float(v.t[i]))
        kinds.append(kind)
    # Dissolves: a steady run of small changes, calm motion, no single jump inside it
    soft_thr = max(0.012, med + 4 * mad)
    soft = (cut > soft_thr) & (cut < floor)
    mot_med = float(np.median(v.motion))
    i = 0
    while i < n:
        if not soft[i]:
            i += 1
            continue
        j = i
        while j < n and soft[j]:
            j += 1
        near_hard = any(i - 2 <= h <= j + 2 for h in hard_idx)
        calm = float(np.median(v.motion[i:j])) <= 1.5 * mot_med + 0.003
        if 4 <= j - i <= 12 and not near_hard and calm and float(cut[i:j].sum()) > 0.15:
            times.append(float(v.t[(i + j) // 2]))
            kinds.append("dissolve")
        i = j
    order = np.argsort(times)
    return [times[k] for k in order], [kinds[k] for k in order]


def punch_ins(v: FineVisual, cut_times: list[float]) -> list[dict[str, float]]:
    """Fast scale-ups (zoom punches) away from cuts. Slow drift is not counted."""
    z = v.log_zoom.astype(np.float64)
    thr = math.log(1 + PUNCH_MIN_GAIN)
    out: list[dict[str, float]] = []
    i, n = 0, z.size
    while i < n:
        if z[i] < thr:
            i += 1
            continue
        j = i
        while j < n and z[j] >= thr:
            j += 1
        k = i + int(z[i:j].argmax())
        t = float(v.t[k]) - ZOOM_LAG / FINE_FPS / 2  # centre of the window that measured it
        if all(abs(t - c) > 0.15 for c in cut_times):
            out.append({"t": round(t, 2), "gain": round(math.exp(float(z[k])) - 1, 3)})
        i = j + int(0.5 * FINE_FPS)
    return out


# ------------------------------------------------------------------ audio pass

ONSET_HOP_S = 0.01


def onset_curve(wav: WavFile, limit_s: float = MAX_ANALYSED_S) -> Arr:
    """Spectral flux on a 10 ms grid (the signals stage uses 0.5 s: too coarse for cuts)."""
    sr = wav.sample_rate
    n_fft, hop = 512, int(ONSET_HOP_S * sr)
    window = np.hanning(n_fft).astype(np.float32)
    end = min(limit_s, wav.duration_s)
    out: list[Arr] = []
    prev: Arr | None = None
    for b0 in np.arange(0.0, end, 20.0):
        x = wav.read(float(b0), float(min(end, b0 + 20.0)))
        if x.size < n_fft:
            break
        n = 1 + (x.size - n_fft) // hop
        idx = np.arange(n_fft)[None, :] + hop * np.arange(n)[:, None]
        mag = np.log1p(10 * np.abs(np.fft.rfft(x[idx] * window, axis=1))).astype(np.float32)
        diff = np.diff(mag, axis=0, prepend=mag[:1] if prev is None else prev)
        prev = mag[-1:]
        out.append(np.maximum(diff, 0).mean(axis=1).astype(np.float32))
    return np.concatenate(out) if out else np.zeros(0, np.float32)


def onsets(env: Arr, k: float = 5.0, gap_s: float = 0.08) -> list[tuple[float, float]]:
    """(time, strength in robust sigmas) of the sharp hits: impacts, whooshes, drops."""
    if env.size < 5:
        return []
    med, mad = _robust(env)
    z = (env - med) / mad
    out: list[tuple[float, float]] = []
    last = -1e9
    for i in range(1, env.size - 1):
        if z[i] >= k and env[i] >= env[i - 1] and env[i] >= env[i + 1]:
            t = i * ONSET_HOP_S
            if t - last >= gap_s:
                out.append((t, float(z[i])))
                last = t
            elif z[i] > out[-1][1]:
                out[-1] = (t, float(z[i]))
                last = t
    return out


def tempo(env: Arr) -> tuple[float, float, float]:
    """(bpm, steadiness 0..1, beat phase s) of the strongest 60-200 BPM pulse; steadiness
    near 0 means no regular beat (no music, or only effects)."""
    if env.size < int(4 / ONSET_HOP_S):
        return 0.0, 0.0, 0.0
    x = env - env.mean()
    ac = np.correlate(x, x, mode="full")[x.size - 1 :]
    if ac[0] <= 0:
        return 0.0, 0.0, 0.0
    lo, hi = int(0.3 / ONSET_HOP_S), int(1.0 / ONSET_HOP_S)
    seg = ac[lo:hi] / ac[0]
    lag = lo + int(seg.argmax())
    strength = float(seg.max())
    phase = max(range(lag), key=lambda p: float(env[p::lag].sum()))
    return 60.0 / (lag * ONSET_HOP_S), strength, phase * ONSET_HOP_S


def sync_lift(times: list[float], marks: list[float], duration_s: float) -> tuple[float, float]:
    """(share of `times` within tolerance of a mark, lift over what chance would give)."""
    if not times or not marks or duration_s <= 0:
        return 0.0, 0.0
    m = np.array(sorted(marks))
    near = sum(1 for t in times if float(np.abs(m - t).min()) <= SYNC_TOL_S)
    share = near / len(times)
    chance = min(0.95, 2 * SYNC_TOL_S * len(marks) / duration_s)
    return share, share / max(chance, 0.02)


def beat_marks(bpm: float, phase_s: float, duration_s: float) -> list[float]:
    if bpm <= 0:
        return []
    period = 60.0 / bpm
    return [phase_s + k * period for k in range(int((duration_s - phase_s) / period) + 1)]


# ------------------------------------------------------------------ profile


def speech_stats(tr: Transcript | None, duration_s: float) -> dict[str, Any]:
    if tr is None or not tr.segments:
        return {"share": 0.0, "wps": 0.0, "words_first_3s": 0}
    spans = sorted(
        (s.start_s, min(s.end_s, duration_s)) for s in tr.segments if s.start_s < duration_s
    )
    covered, cur_a, cur_b = 0.0, None, None
    for a, b in spans:
        if cur_b is None or a > cur_b:
            if cur_b is not None and cur_a is not None:
                covered += cur_b - cur_a
            cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    if cur_b is not None and cur_a is not None:
        covered += cur_b - cur_a
    words = [w for s in tr.segments for w in s.words]
    return {
        "share": round(covered / duration_s, 3),
        "wps": round(len(words) / max(covered, 1.0), 2),
        "words_first_3s": sum(1 for w in words if w.start_s < 3.0),
    }


def ending_of(duration_s: float, cut_times: list[float], loud: Arr, hop_s: float) -> dict[str, Any]:
    """How the Short stops: on an impact, a fade, or a held beat."""
    if loud.size < 8:
        return {"kind": "unknown", "last_cut_to_end_s": 0.0}
    tail = loud[-int(1.5 / hop_s) :]
    body = loud[: -int(1.5 / hop_s)] if loud.size > int(3 / hop_s) else loud
    drop = float(np.median(body) - np.median(tail))
    last_cut = max(cut_times) if cut_times else 0.0
    if drop > 12:
        kind = "fade"
    elif float(np.max(loud[-int(1.0 / hop_s) :])) >= float(np.percentile(loud, 85)):
        kind = "impact"
    else:
        kind = "hold"
    return {
        "kind": kind,
        "last_cut_to_end_s": round(duration_s - last_cut, 2),
        "tail_drop_db": round(drop, 1),
    }


def analyse_reference(
    duration_s: float,
    fv: FineVisual,
    wav: WavFile | None,
    tl: SignalTimeline,
    transcript: Transcript | None,
) -> dict[str, Any]:
    """Everything one reference Short teaches, as plain numbers."""
    dur = min(duration_s, MAX_ANALYSED_S)
    cuts, kinds = cuts_and_transitions(fv)
    bounds = [0.0, *cuts, dur]
    shots = [b - a for a, b in itertools.pairwise(bounds) if b - a > 0.05]
    kc = Counter(kinds)
    punches = punch_ins(fv, cuts)

    interest = np.nan_to_num(tl.features.get("interest", np.zeros(tl.length, np.float32)))
    upto = int(dur / tl.hop_s) or 1
    peak_t = float(np.argmax(interest[:upto]) * tl.hop_s) if interest.size else 0.0
    loud = np.nan_to_num(tl.features.get("loudness_db", np.zeros(tl.length, np.float32)), nan=-90.0)
    loud = loud[: int(dur / tl.hop_s) or 1]

    hits: list[tuple[float, float]] = []
    bpm, steady, phase = 0.0, 0.0, 0.0
    if wav is not None:
        env = onset_curve(wav)
        hits = onsets(env)
        bpm, steady, phase = tempo(env)
    hit_times = [t for t, _ in hits]
    share_hit, lift_hit = sync_lift(cuts, hit_times, dur)
    beats = beat_marks(bpm, phase, dur) if steady >= 0.22 else []
    share_beat, lift_beat = sync_lift(cuts, beats, dur)

    first3 = fv.t < 3.0
    rest = ~first3
    m3 = float(fv.motion[first3].mean()) if first3.any() else 0.0
    mr = float(fv.motion[rest].mean()) if rest.any() else m3
    quarters = []
    for q in range(4):
        a, b = dur * q / 4, dur * (q + 1) / 4
        quarters.append(round(sum(1 for c in cuts if a <= c < b) / max((b - a) / 10, 0.1), 2))
    speech = speech_stats(transcript, dur)
    per10 = 10.0 / dur
    return {
        "version": PROFILE_VERSION,
        "duration_s": round(duration_s, 2),
        "cuts": [round(c, 2) for c in cuts],
        "shots": {
            "count": len(shots),
            "median_s": round(statistics.median(shots), 2) if shots else dur,
            "p25_s": round(float(np.percentile(shots, 25)), 2) if shots else dur,
            "cuts_per_10s": round(len(cuts) * per10, 2),
        },
        "transitions": {k: kc.get(k, 0) for k in ("hard", "flash", "dip", "dissolve")},
        "hook": {
            "first_cut_s": round(cuts[0], 2) if cuts else round(dur, 2),
            "cuts_in_3s": sum(1 for c in cuts if c < 3.0),
            "motion_ratio": round(m3 / mr, 2) if mr > 1e-6 else 1.0,
            "peak_s": round(peak_t, 1),
            "starts_on_payoff": peak_t <= 5.0,
            "words_in_3s": speech["words_first_3s"],
        },
        "pacing": {"cuts_per_10s_by_quarter": quarters, "peak_pos": round(peak_t / dur, 2)},
        "zoom": {
            "punch_ins": punches,
            "per_10s": round(len(punches) * per10, 2),
            "median_gain": round(statistics.median(p["gain"] for p in punches), 3)
            if punches
            else 0.0,
        },
        "audio": {
            "hits_per_10s": round(len(hits) * per10, 2),
            "cut_hit_share": round(share_hit, 2),
            "cut_hit_lift": round(lift_hit, 2),
            "bpm": round(bpm, 0),
            "beat_steadiness": round(steady, 2),
            "cut_beat_share": round(share_beat, 2),
            "cut_beat_lift": round(lift_beat, 2),
        },
        "speech": speech,
        "ending": {
            **ending_of(dur, cuts, loud, tl.hop_s),
            "after_peak_s": round(max(0.0, dur - peak_t), 1),
        },
        "look": {
            "brightness": round(float(fv.brightness.mean()), 3),
            "saturation": round(float(fv.saturation.mean()), 3),
        },
        "measured": {
            "cut_resolution_s": round(1 / FINE_FPS, 3),
            "burned_in_text": "not measured (no OCR); captions are judged by speech",
        },
    }


# ------------------------------------------------------------------ targets


@dataclass(frozen=True, slots=True)
class ViralTargets:
    """What the best Shorts of one game do, as medians over the analysed references."""

    game: str
    n: int  # references of this game used
    basis: str  # "game" or "all games" when this game has too few of its own
    length_s: float
    shot_s: float
    cuts_per_10s: float
    first_cut_s: float
    punch_per_10s: float
    punch_gain: float
    flash_share: float
    hits_per_10s: float
    cut_hit_lift: float
    beat_steadiness: float
    speech_share: float
    starts_on_payoff: float  # share of references whose strongest moment is in the first 5 s
    ending: str
    after_peak_s: float
    peak_pos: float
    confidence: float  # 0..1, grows with the number of references

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


MIN_FOR_GAME = 3


def _med(xs: list[float], default: float = 0.0) -> float:
    return float(statistics.median(xs)) if xs else default


def aggregate(
    game: str, profiles: list[dict[str, Any]], all_profiles: list[dict[str, Any]]
) -> ViralTargets | None:
    """Targets for `game`: its own references when there are enough, else all of them
    (marked as such). None with no references at all: nothing is invented."""
    own = [p for p in profiles if p]
    basis = "game"
    use = own
    if len(own) < MIN_FOR_GAME:
        use = [p for p in all_profiles if p]
        basis = "all games"
    if not use:
        return None

    def get(path: str) -> list[float]:
        out: list[float] = []
        for p in use:
            cur: Any = p
            for k in path.split("."):
                cur = cur.get(k) if isinstance(cur, dict) else None
            if isinstance(cur, (int, float)) and not isinstance(cur, bool):
                out.append(float(cur))
        return out

    trans_total = sum(sum(p["transitions"].values()) for p in use) or 1
    flash = sum(p["transitions"].get("flash", 0) for p in use) / trans_total
    ends = Counter(p["ending"]["kind"] for p in use if p["ending"]["kind"] != "unknown")
    return ViralTargets(
        game=game,
        n=len(use),
        basis=basis,
        length_s=_med(get("duration_s"), 25.0),
        shot_s=_med(get("shots.median_s"), 2.0),
        cuts_per_10s=_med(get("shots.cuts_per_10s")),
        first_cut_s=_med(get("hook.first_cut_s"), 2.0),
        punch_per_10s=_med(get("zoom.per_10s")),
        punch_gain=_med([g for g in get("zoom.median_gain") if g > 0], 0.0),
        flash_share=round(flash, 3),
        hits_per_10s=_med(get("audio.hits_per_10s")),
        cut_hit_lift=_med(get("audio.cut_hit_lift")),
        beat_steadiness=_med(get("audio.beat_steadiness")),
        speech_share=_med(get("speech.share")),
        starts_on_payoff=round(sum(1 for p in use if p["hook"]["starts_on_payoff"]) / len(use), 2),
        ending=ends.most_common(1)[0][0] if ends else "unknown",
        after_peak_s=_med(get("ending.after_peak_s"), 2.0),
        peak_pos=_med(get("pacing.peak_pos"), 0.7),
        confidence=round(min(1.0, len(use) / 6), 2),
    )


# ------------------------------------------------------------------ applying them


def length_fit(duration_s: float, t: ViralTargets) -> float:
    """1 inside the band the references live in, falling off outside it."""
    lo, hi = max(8.0, t.length_s * 0.6), max(lo_ := 12.0, t.length_s * 1.4)
    hi = max(hi, lo_)
    if lo <= duration_s <= hi:
        return 1.0
    edge = lo if duration_s < lo else hi
    return max(0.0, 1.0 - abs(duration_s - edge) / max(edge, 1.0))


def window_fit(tl: SignalTimeline | None, start_s: float, end_s: float, t: ViralTargets) -> float:
    """How much a stretch of footage looks like what the references do: it opens on action
    (their hook is quick) and its peak sits where theirs does."""
    if tl is None or end_s <= start_s:
        return 0.5
    hop = tl.hop_s
    a, b = int(start_s / hop), min(tl.length, math.ceil(end_s / hop))
    if b - a < 4:
        return 0.5
    interest = np.nan_to_num(tl.features["interest"][a:b])
    motion = np.nan_to_num(tl.features.get("z_motion", np.zeros(tl.length, np.float32))[a:b])
    head = max(2, int(3.0 / hop))
    opens_live = float(np.clip((motion[:head].mean() + 0.5) / 2.0, 0.0, 1.0))
    peak_pos = float(interest.argmax() / max(1, interest.size - 1))
    peak_fit = 1.0 - min(1.0, abs(peak_pos - t.peak_pos) / 0.5)
    return 0.55 * opens_live + 0.45 * peak_fit


def plan_factor(
    t: ViralTargets, duration_s: float, tl: SignalTimeline | None, start_s: float, end_s: float
) -> tuple[float, float]:
    """(score multiplier 0.85..1.15, fit 0..1). Scaled by confidence: a few references only
    nudge the order; they never override the judge."""
    fit = 0.5 * length_fit(duration_s, t) + 0.5 * window_fit(tl, start_s, end_s, t)
    return 1.0 + (fit - 0.5) * 0.6 * t.confidence, fit


def accent_pace(
    t: ViralTargets | None, duration_s: float, default_every_s: float, default_max: int
) -> tuple[float, int]:
    """(seconds per secondary punch-in, how many) matched to how often the references punch."""
    if t is None or t.punch_per_10s <= 0 or t.confidence <= 0:
        return default_every_s, default_max
    want_every = float(np.clip(10.0 / t.punch_per_10s, 2.5, 9.0))
    every = default_every_s + (want_every - default_every_s) * t.confidence
    most = int(np.clip(round(t.punch_per_10s * duration_s / 10.0) + 1, 1, 6))
    return every, max(1, round(default_max + (most - default_max) * t.confidence))


def tail_after_key(t: ViralTargets | None, current_s: float) -> float | None:
    """Seconds to keep after the key moment, or None to leave the cut as it is. Only
    shortens a long tail, and only when the references end soon after their peak."""
    if t is None or t.confidence < 0.5 or t.ending == "fade":
        return None
    keep = max(1.4, t.after_peak_s)
    return keep if current_s > keep + 1.5 else None


def cut_sound_wanted(t: ViralTargets | None) -> bool:
    """Whether the references' cuts land on hits (a whoosh at our cuts is then in style)."""
    return t is not None and t.confidence >= 0.5 and t.cut_hit_lift >= 1.5 and t.hits_per_10s >= 1.0


Progress = Callable[[float, str | None], None]
