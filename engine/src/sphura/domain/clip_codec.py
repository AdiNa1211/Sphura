"""JSON form of a Clip's edit decision list (stored in the DB, served by the API)."""

from __future__ import annotations

from typing import Any

from sphura.domain.models import (
    AspectRatio,
    AudioMix,
    CaptionWord,
    Clip,
    CropKeyframe,
    TextOverlay,
    TimeRange,
)


def clip_to_dict(c: Clip) -> dict[str, Any]:
    d = {
        "id": c.id,
        "project_id": c.project_id,
        "asset_id": c.asset_id,
        "title": c.title,
        "segments": [[s.start_s, s.end_s] for s in c.segments],
        "aspect": c.aspect.value,
        "layout": c.layout,
        "style": c.style,
        "publish": c.publish,
        "crop_path": [[k.t_s, k.cx, k.cy, k.zoom] for k in c.crop_path],
        "crop_version": c.crop_version,
        "captions": [[w.text, w.start_s, w.end_s, w.emphasis] for w in c.captions],
        "caption_style": c.caption_style,
        "overlays": [
            [o.text, o.start_s, o.end_s, o.style, o.y, o.size, o.color, o.owner]
            + ([o.look] if o.look else [])  # only when set, so older Shorts store the same
            for o in c.overlays
        ],
        "audio": {
            "game_gain": c.audio.game_gain,
            "voice_gain": c.audio.voice_gain,
            "music_gain": c.audio.music_gain,
            "sfx_gain": c.audio.sfx_gain,
        },
        "effects": c.effects,
        "candidate_id": c.candidate_id,
        "rank": c.rank,
        "version": c.version,
        "duration_s": round(c.duration_s, 3),
    }
    if c.segment_audio:  # only when set, so untouched Shorts store exactly what they did
        d["segment_audio"] = c.segment_audio
    if c.audio_tracks:  # imported audio only exists on Shorts where you added it
        d["audio_tracks"] = c.audio_tracks
    return d


def _named(publish: dict[str, Any], title: str) -> dict[str, Any]:
    """Whole-stream edits have no judged moment, so their copy said "Gameplay moment"."""
    if title and str(publish.get("youtube_title") or "").startswith("Gameplay moment"):
        return {**publish, "youtube_title": title[:100]}
    return publish


def clip_from_dict(d: dict[str, Any]) -> Clip:
    return Clip(
        id=d["id"],
        project_id=d["project_id"],
        asset_id=d["asset_id"],
        title=d["title"],
        segments=[TimeRange(a, b) for a, b in d["segments"]],
        aspect=AspectRatio(d["aspect"]),
        layout=d.get("layout", "auto"),
        style=d.get("style", "hype"),
        publish=_named(d.get("publish", {}), d["title"]),
        crop_path=[CropKeyframe(*k) for k in d.get("crop_path", [])],
        crop_version=d.get("crop_version", 0),
        captions=[CaptionWord(*w) for w in d.get("captions", [])],
        caption_style=d.get("caption_style", "bold_pop"),
        overlays=[
            TextOverlay(*o[:8], look=dict(o[8]) if len(o) > 8 and isinstance(o[8], dict) else {})  # type: ignore[misc]
            for o in d.get("overlays", [])
        ],
        audio=AudioMix(**d.get("audio", {})),
        effects=d.get("effects", []),
        candidate_id=d.get("candidate_id"),
        rank=d.get("rank"),
        version=d.get("version", 1),
        segment_audio=d.get("segment_audio", []),
        audio_tracks=d.get("audio_tracks", []),
    )
