"""Colour grade, game-audio enhancement and keyframed motion: what is stored is clean, the
FFmpeg expressions follow the same curves as the preview, and FFmpeg accepts the graphs."""

from __future__ import annotations

import math
import re
import shutil
import subprocess

import pytest

from sphura.pipeline import enhance, keyframes, looks


def _eval(expr: str, t: float) -> float:
    """Evaluates an FFmpeg expression of t (the functions keyframes.expr uses)."""
    py = re.sub(r"\bif\(", "_if(", expr)
    env = {
        "_if": lambda c, a, b: a if c else b,
        "lt": lambda a, b: 1.0 if a < b else 0.0,
        "gte": lambda a, b: 1.0 if a >= b else 0.0,
        "pow": math.pow, "exp": math.exp, "cos": math.cos, "sin": math.sin,
        "t": t,
    }  # fmt: skip
    return float(eval(py, {"__builtins__": {}}, env))


@pytest.mark.parametrize("ease", list(keyframes.EASES))
def test_ffmpeg_curve_matches_the_preview_curve(ease: str) -> None:
    keys = keyframes.clean(
        {
            "scale": [
                {"t": 1, "v": 1, "ease": ease},
                {"t": 3, "v": 2, "ease": "linear"},
                {"t": 4, "v": 1.2, "ease": ease},
            ]
        }
    )["scale"]
    e = keyframes.expr(keys, 1.0)
    for i in range(0, 60):
        t = i * 0.1
        assert _eval(e, t) == pytest.approx(keyframes.value(keys, t, 1.0), abs=1e-6), t


def test_spring_overshoots_then_settles() -> None:
    ys = [keyframes.ease("spring", i / 100) for i in range(101)]
    assert max(ys) > 1.1  # Remotion's default spring overshoots about 16%
    assert ys[-1] == pytest.approx(1.0, abs=0.01)


def test_keyframes_are_clamped_sorted_and_deduplicated() -> None:
    m = keyframes.clean(
        {
            "scale": [{"t": 2, "v": 9}, {"t": 1, "v": 1.5, "ease": "bogus"}, {"t": 2, "v": 1.2}],
            "x": "nope",
            "opacity": [{"t": 0, "v": 1}],
        }
    )
    assert list(m) == ["scale"]
    assert [(k["t"], k["v"]) for k in m["scale"]] == [(1, 1.5), (2, 1.2)]
    assert m["scale"][0]["ease"] == "ease_in_out"
    assert keyframes.filters({"scale": [{"t": 0, "v": 1}]}, 1080, 1920) == ""  # no move


def test_turning_zooms_enough_to_fill_the_frame() -> None:
    assert keyframes.cover(0, 1080, 1920) == pytest.approx(1.0)
    k = keyframes.cover(8, 1080, 1920)
    assert k == pytest.approx(math.cos(math.radians(8)) + 1920 / 1080 * math.sin(math.radians(8)))
    assert "max(" in keyframes.filters(
        {"rotation": [{"t": 0, "v": 0}, {"t": 1, "v": 8}]}, 1080, 1920
    )


def test_grade_is_clean_and_presets_blend_with_amount() -> None:
    assert looks.clean({"preset": "evil;rm", "contrast": "x", "bogus": 1}) == {}
    assert looks.clean({"contrast": 9})["contrast"] == 1.6
    assert looks.filters({}) == []
    half, _ = looks.values({"preset": "noir", "amount": 0.5})
    assert half["saturation"] == pytest.approx(0.5)
    full = looks.filters({"preset": "cinematic"})
    assert any(f.startswith("colorbalance=") for f in full)
    assert all(re.fullmatch(r"[a-z]+=[A-Za-z0-9=:.'/ \-]+", f) for f in full)


def test_enhance_chain_and_loudness_target() -> None:
    assert enhance.filters({}) == [] and enhance.lufs({}) == -14
    f = enhance.filters({"denoise": 1, "clarity": 1, "punch": 1, "compress": 1, "target": "loud"})
    assert [x.split("=")[0] for x in f] == [
        "highpass",
        "afftdn",
        "bass",
        "equalizer",
        "acompressor",
    ]
    assert enhance.lufs({"target": "loud"}) == -11
    assert enhance.clean({"target": "nope", "denoise": 5}) == {"denoise": 1.0}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg on PATH")
def test_ffmpeg_accepts_the_graphs() -> None:
    vf = ",".join(looks.filters({"preset": "vintage", "temperature": 0.4, "tint": 0.3}))
    vf += keyframes.filters({"scale": [{"t": 0, "v": 1, "ease": "spring"}, {"t": 0.5, "v": 1.5}],
                             "rotation": [{"t": 0, "v": 0}, {"t": 0.8, "v": 5}],
                             "x": [{"t": 0, "v": -1}, {"t": 1, "v": 1}]}, 180, 320)  # fmt: skip
    af = ",".join(enhance.filters({"denoise": 0.5, "clarity": 0.5, "punch": 0.5, "compress": 0.5}))
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=180x320:d=1",
         "-f", "lavfi", "-i", "sine=d=1", "-vf", vf.lstrip(","), "-af", af, "-f", "null", "-"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
