"""Audio enhancement for the game sound, and the loudness the export is matched to.

Stored as `clip.publish["enhance"]`. The chain follows cutscene's voice bus (highpass,
FFT denoise, presence EQ, a gentle compressor) and claude-video-studio's platform
loudness targets. Draft previews and exports run the same chain; only the final
loudness step differs (previews use a limiter, exports loudnorm).
"""

from __future__ import annotations

from typing import Any

# key: (label, low, high, neutral)
SLIDERS: dict[str, tuple[str, float, float, float]] = {
    "denoise": ("Noise removal", 0.0, 1.0, 0.0),
    "clarity": ("Voice clarity", 0.0, 1.0, 0.0),
    "punch": ("Bass punch", 0.0, 1.0, 0.0),
    "compress": ("Compression", 0.0, 1.0, 0.0),
}

# Loudness target (LUFS integrated): the platforms normalise towards these
TARGETS: dict[str, tuple[str, float]] = {
    "shorts": ("Shorts / TikTok / Reels (-14 LUFS)", -14.0),
    "loud": ("Loud (-11 LUFS)", -11.0),
    "podcast": ("Calm (-16 LUFS)", -16.0),
}
DEFAULT_TARGET = "shorts"


def clean(e: Any) -> dict[str, Any]:
    if not isinstance(e, dict):
        return {}
    out: dict[str, Any] = {}
    for k, (_, lo, hi, n) in SLIDERS.items():
        try:
            v = round(min(max(float(e.get(k, n)), lo), hi), 3)
        except (TypeError, ValueError):
            continue
        if abs(v - n) > 1e-3:
            out[k] = v
    if e.get("target") in TARGETS and e["target"] != DEFAULT_TARGET:
        out["target"] = e["target"]
    return out


def lufs(e: dict[str, Any] | None) -> float:
    return TARGETS[clean(e).get("target", DEFAULT_TARGET)][1]


def filters(e: dict[str, Any] | None) -> list[str]:
    """Filters for the game audio bus, in order; [] when nothing is set."""
    e = clean(e)
    out: list[str] = []
    dn, cl, pu, co = (float(e.get(k, 0.0)) for k in ("denoise", "clarity", "punch", "compress"))
    if cl > 0:
        out.append(f"highpass=f={60 + cl * 40:.0f}:poles=2")
    if dn > 0:  # noise reduction in dB; tn tracks the noise floor as it changes
        out.append(f"afftdn=nr={6 + dn * 18:.1f}:nf=-45:tn=1")
    if pu > 0:  # low shelf: explosions and hits land harder
        out.append(f"bass=g={pu * 6:.2f}:f=90:w=0.6")
    if cl > 0:  # presence band where speech intelligibility sits
        out.append(f"equalizer=f=3000:t=q:w=1.0:g={cl * 4:.2f}")
    if co > 0:
        out.append(
            f"acompressor=threshold={0.25 - co * 0.17:.3f}:ratio={2 + co * 4:.2f}"
            f":attack=5:release=120:makeup={1 + co * 1.5:.2f}"
        )
    return out


def spec() -> dict[str, Any]:
    return {
        "sliders": [
            {"key": k, "label": lab, "lo": lo, "hi": hi, "neutral": n}
            for k, (lab, lo, hi, n) in SLIDERS.items()
        ],
        "targets": [{"key": k, "label": v[0]} for k, v in TARGETS.items()],
        "default_target": DEFAULT_TARGET,
    }
