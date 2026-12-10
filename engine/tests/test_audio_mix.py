"""Imported audio pieces are trimmed, faded, positioned and ducked independently."""

from __future__ import annotations

from typing import Any

from sphura.domain.models import Clip, TimeRange
from sphura.infrastructure.media.ffmpeg.render import _audio_mix


def make_clip(*tracks: dict[str, Any], duration: float = 12.0) -> Clip:
    return Clip(
        project_id="proj",
        asset_id="asset",
        title="Audio test",
        segments=[TimeRange(0.0, duration)],
        audio_tracks=list(tracks),
    )


def track(**overrides: Any) -> dict[str, Any]:
    piece: dict[str, Any] = {
        "path": "song.mp3",
        "start_s": 0.0,
        "src_in_s": 0.0,
        "src_out_s": 10.0,
        "duration_s": 10.0,
        "gain_db": 0.0,
        "fade_in_s": 0.0,
        "fade_out_s": 0.0,
        "duck": True,
        "mute": False,
    }
    piece.update(overrides)
    return piece


def test_imported_track_is_trimmed_faded_and_placed() -> None:
    c = make_clip(track(start_s=2.0, fade_in_s=1.0, fade_out_s=2.0))
    parts = _audio_mix(c, None, None, None, audio_tracks=[(3, c.audio_tracks[0])])
    graph = "\n".join(parts)

    assert "[3:a]aresample=48000,aformat=channel_layouts=stereo" in graph
    assert "atrim=duration=10.000,asetpts=PTS-STARTPTS" in graph
    assert "afade=t=in:st=0:d=1.000" in graph
    assert "afade=t=out:st=8.000:d=2.000" in graph
    assert "adelay=2000|2000" in graph
    assert "[g0][impdd]amix=inputs=2:duration=first:normalize=0" in graph


def test_music_and_imported_track_get_separate_sidechain_keys() -> None:
    c = make_clip(track())
    music = {"gain_db": 0.0, "duck": True}
    parts = _audio_mix(c, None, 2, music, audio_tracks=[(3, c.audio_tracks[0])])
    graph = "\n".join(parts)

    assert "[as]volume=1.000,asplit=3[g0][gsc0][gsc1]" in graph
    assert "[mu][gsc0]sidechaincompress" in graph
    assert "[impd][gsc1]sidechaincompress" in graph
    assert "[g0][md][impdd]amix=inputs=3:duration=first:normalize=0" in graph


def test_music_that_does_not_duck_leaves_the_first_key_to_imports() -> None:
    c = make_clip(track())
    music = {"gain_db": 0.0, "duck": False}
    parts = _audio_mix(c, None, 2, music, audio_tracks=[(3, c.audio_tracks[0])])
    graph = "\n".join(parts)

    assert "asplit=2[g0][gsc0]" in graph
    assert "[mu]anull[md]" in graph
    assert "[impd][gsc0]sidechaincompress" in graph


def test_plain_imported_audio_is_not_ducked() -> None:
    c = make_clip(track(duck=False))
    parts = _audio_mix(c, None, None, None, audio_tracks=[(3, c.audio_tracks[0])])
    graph = "\n".join(parts)

    assert "asplit=" not in graph
    assert "sidechaincompress" not in graph
    assert "[g0][ta0]amix=inputs=2:duration=first:normalize=0" in graph


def test_a_piece_starting_after_the_short_is_left_out() -> None:
    c = make_clip(track(start_s=20.0))
    parts = _audio_mix(c, None, None, None, audio_tracks=[(3, c.audio_tracks[0])])
    graph = "\n".join(parts)

    assert "[ta0]" not in graph
    assert graph.endswith("loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
