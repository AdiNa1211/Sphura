"""Export a clip's cut as OpenTimelineIO JSON (no OTIO library needed: it is plain JSON).

One video clip per stretch of constant speed, pointing into the source recording, so the cut
opens in any editor that reads OTIO. Effects and the direction ride along in metadata."""

from __future__ import annotations

from itertools import pairwise
from typing import Any

from sphura.domain.models import Clip

EPS = 1e-4


def _rt(seconds: float, rate: float) -> dict[str, Any]:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": rate, "value": round(seconds * rate, 3)}


def _range(start: float, dur: float, rate: float) -> dict[str, Any]:
    return {"OTIO_SCHEMA": "TimeRange.1", "start_time": _rt(start, rate),
            "duration": _rt(dur, rate)}  # fmt: skip


def export(clip: Clip, source_uri: str, fps: float) -> dict[str, Any]:
    rate = float(fps) if fps and fps > 0 else 30.0
    pieces = sorted(clip.speed_pieces())
    children: list[dict[str, Any]] = []
    body = 0.0
    for seg in clip.render_segments():
        a, b = seg.start_s, seg.end_s
        cuts = sorted(
            {
                body,
                body + (b - a),
                *(x for p in pieces for x in p[:2] if body + EPS < x < body + (b - a) - EPS),
            }
        )
        for x0, x1 in pairwise(cuts):
            f = next((p[2] for p in pieces if p[0] - EPS <= x0 and x1 <= p[1] + EPS), 1.0)
            c: dict[str, Any] = {
                "OTIO_SCHEMA": "Clip.2", "name": f"{clip.title or 'clip'} {len(children) + 1}",
                "source_range": _range(a + x0 - body, x1 - x0, rate),
                "media_reference": {"OTIO_SCHEMA": "ExternalReference.1", "target_url": source_uri,
                                    "available_range": None, "metadata": {}},
                "effects": [], "markers": [], "metadata": {},
            }  # fmt: skip
            if abs(f - 1.0) > 1e-3:
                c["effects"].append({"OTIO_SCHEMA": "LinearTimeWarp.1", "name": "speed",
                                     "effect_name": "LinearTimeWarp", "time_scalar": round(f, 3),
                                     "metadata": {}})  # fmt: skip
            children.append(c)
        body += b - a
    track: dict[str, Any] = {
        "OTIO_SCHEMA": "Track.1", "name": "video", "kind": "Video", "children": children,
        "source_range": None, "effects": [], "markers": [], "metadata": {},
    }  # fmt: skip
    return {
        "OTIO_SCHEMA": "Timeline.1", "name": clip.title or "SPHURA cut", "global_start_time": None,
        "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "children": [track],
                   "source_range": None, "effects": [], "markers": [], "metadata": {}},
        "metadata": {"sphura": {"effects": clip.effects,
                                "direction": clip.publish.get("direction")}},
    }  # fmt: skip
