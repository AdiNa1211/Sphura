"""Transitions between parts: stored per part, rendered over borrowed footage so the Short
keeps its length, and absent transitions leave the render command exactly as before."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_editor import command, real_clip

from sphura.application.clips import _clean_audio, draft_video_key
from sphura.domain.clip_codec import clip_from_dict, clip_to_dict
from sphura.domain.models import TimeRange
from sphura.pipeline import transitions as tr


def test_clean_accepts_known_kinds_and_clamps_length() -> None:
    assert tr.clean({"type": "dissolve", "dur": 9}) == {"type": "dissolve", "dur": tr.MAX_S}
    assert tr.clean({"type": "zoom", "dur": "x"}) == {"type": "zoom", "dur": tr.DEFAULT_S}
    assert tr.clean({"type": "nope"}) is None and tr.clean("dissolve") is None
    assert tr.clean({"type": "fade_in"}) is None  # only at the Short's start
    assert tr.clean({"type": "fade_in", "dur": 0.5}, "fade_in") == {"type": "fade_in", "dur": 0.5}


def test_part_settings_keep_transitions_and_drop_junk() -> None:
    a = _clean_audio(
        {"gain_db": 2, "tin": {"type": "slide_left", "dur": 0.6}, "tout": {"type": "zoom"}}
    )
    assert a["tin"] == {"type": "slide_left", "dur": 0.6} and "tout" not in a
    b = _clean_audio({"tout": {"type": "fade_out", "dur": 0.5}})
    assert b["tout"] == {"type": "fade_out", "dur": 0.5}


def _three_parts():  # type: ignore[no-untyped-def]
    c, info = real_clip("d3eef8")
    c.segments = [TimeRange(1822.5, 1827.0), TimeRange(1829.0, 1832.0), TimeRange(1833.0, 1836.5)]
    c.segment_audio = [{"gain_db": 0.0, "mute": False} for _ in range(3)]
    return c, info


def test_plan_borrows_handles_and_keeps_the_length() -> None:
    c, info = _three_parts()
    lead = len(c.render_segments()) - len(c.segments)
    c.segment_audio[1]["tin"] = {"type": "dissolve", "dur": 0.6}
    c.segment_audio[2]["tin"] = {"type": "zoom", "dur": 0.4}
    p = tr.render_plan(c, info.duration_s)
    rs = c.render_segments()
    assert p.joins[lead] == ("fade", 0.6) and p.joins[lead + 1] == ("zoomin", 0.4)
    assert lead == 0 or p.joins[lead - 1] is None  # the cold open still cuts in
    assert p.segments[lead].end_s == pytest.approx(rs[lead].end_s + 0.3)
    assert p.segments[lead + 1].start_s == pytest.approx(rs[lead + 1].start_s - 0.3)
    decoded = sum(s.duration_s for s in p.segments)
    overlap = sum(j[1] for j in p.joins if j)
    assert decoded - overlap == pytest.approx(sum(s.duration_s for s in rs))


def test_a_long_transition_never_takes_more_than_half_a_part() -> None:
    c, info = _three_parts()
    c.segments[1] = TimeRange(1829.0, 1829.6)  # 0.6 s part
    c.segment_audio[1]["tin"] = {"type": "dissolve", "dur": 2.0}
    lead = len(c.render_segments()) - len(c.segments)
    assert tr.render_plan(c, info.duration_s).joins[lead] == ("fade", 0.6)


def test_no_transitions_render_exactly_as_before_and_some_change_the_graph() -> None:
    c, info = _three_parts()
    plain = command(c, info, "h264_nvenc")
    c.segment_audio[1]["tin"] = {"type": "bogus"}
    assert command(c, info, "h264_nvenc") == plain
    c.segment_audio[0]["tin"] = {"type": "fade_in", "dur": 0.5}
    c.segment_audio[1]["tin"] = {"type": "slide_left", "dur": 0.5}
    c.segment_audio[2]["tout"] = {"type": "fade_out", "dur": 0.5}
    cmd = command(c, info, "h264_nvenc")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "xfade=transition=slideleft:duration=0.500" in graph and "acrossfade=d=0.500" in graph
    assert "fade=t=in:st=0:d=0.500" in graph and "fade=t=out" in graph


def test_transitions_survive_a_save_and_make_the_preview_stale() -> None:
    c, _ = _three_parts()
    before = draft_video_key(c)
    c.segment_audio[1]["tin"] = {"type": "black", "dur": 0.4}
    assert draft_video_key(c) != before
    back = clip_from_dict(json.loads(json.dumps(clip_to_dict(c))))
    assert back.segment_audio[1]["tin"] == {"type": "black", "dur": 0.4}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_the_join_graph_runs_in_ffmpeg_and_keeps_the_length(tmp_path: Path) -> None:
    plan = tr.RenderPlan(
        [TimeRange(0, 2.2), TimeRange(0, 2.4), TimeRange(0, 2.0)],
        [("fade", 0.4), None],
        fade_in=0.3,
        fade_out=0.3,
        total_s=6.2,
    )
    ins, pre = [], []
    for k, s in enumerate(plan.segments):
        ins += [
            "-f",
            "lavfi",
            "-t",
            f"{s.duration_s}",
            "-i",
            f"color=c=0x{k}0{k}0{k}0:s=64x64:r=30",
        ]
        ins += ["-f", "lavfi", "-t", f"{s.duration_s}", "-i", "anullsrc=r=48000:cl=stereo"]
        pre += [f"[{2 * k}:v]settb=AVTB,format=yuv420p[v{k}]", f"[{2 * k + 1}:a]anull[a{k}]"]
    graph = ";".join(pre + tr.join_filters(plan, video=True, audio=True))
    out = tmp_path / "o.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *ins, "-filter_complex", graph,
                    "-map", "[vc]", "-map", "[ac]", "-c:v", "libx264", "-preset", "ultrafast",
                    str(out)], check=True)  # fmt: skip
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
        capture_output=True,
        text=True,
    )

    assert float(probe.stdout) == pytest.approx(6.2, abs=0.1)
