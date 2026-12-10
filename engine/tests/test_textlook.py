"""Text looks: font, outline, box, place and animation, checked on save, kept by the codec,
and written as libass styles; texts without a look are written exactly as before."""

from __future__ import annotations

import json

from sphura.domain.clip_codec import clip_from_dict, clip_to_dict
from sphura.domain.models import TextOverlay
from sphura.infrastructure.media.ffmpeg.ass import overlays_ass
from sphura.pipeline import textlook


def test_clean_keeps_known_keys_in_range() -> None:
    lk = textlook.clean({"font": "anton", "outline": 9, "bg": "#FF0000", "align": "left",
                         "in": "slide_up", "out": "nope", "x": -2, "evil": 1})  # fmt: skip
    assert lk == {"font": "anton", "outline": 0.25, "bg": "#ff0000", "align": "left",
                  "in": "slide_up", "x": 0.0}  # fmt: skip
    assert textlook.clean("x") == {} and textlook.clean({"in": "none"}) == {"in": "none"}


def test_codec_stores_a_look_only_when_set() -> None:
    from test_editor import real_clip

    c, _ = real_clip("cc56bf")
    c.overlays = [TextOverlay("A", 0, 1), TextOverlay("B", 1, 2, look={"font": "anton"})]
    d = clip_to_dict(c)
    assert len(d["overlays"][0]) == 8 and d["overlays"][1][8] == {"font": "anton"}
    back = clip_from_dict(json.loads(json.dumps(d)))
    assert back.overlays[0].look == {} and back.overlays[1].look == {"font": "anton"}


def test_plain_texts_are_written_as_before() -> None:
    o = TextOverlay("BIG PLAY", 0.0, 2.0, "hook")
    assert "Style: u0" not in overlays_ass([o], 1080, 1920)


def test_a_look_gets_its_own_style_and_placement() -> None:
    o = TextOverlay("gg ez", 0.5, 3.0, "plain", y=0.3, color="#ffd24d",
                    look={"font": "anton", "bg": "#000000", "bg_a": 0.5, "align": "left",
                          "x": 0.1, "in": "slide_up", "out": "fade", "anim_s": 0.4})  # fmt: skip
    ass = overlays_ass([o], 1080, 1920)
    style = next(ln for ln in ass.splitlines() if ln.startswith("Style: u0"))
    f = style.split(",")
    assert f[1] == "Anton" and f[3] == "&H004DD2FF" and f[5] == "&H80000000"  # box at 50%
    assert f[7] == "0" and f[15] == "3"  # Anton isn't emboldened; BorderStyle 3 = box
    line = next(ln for ln in ass.splitlines() if ln.startswith("Dialogue"))
    assert r"\an4\move(108,672,108,576,0,400)\fad(400,400)" in line
    assert ass.index("Style: u0") < ass.index("[Events]")


def test_typewriter_reveals_letter_by_letter_and_none_stops_the_hook_pop() -> None:
    o = TextOverlay("abc", 0, 2, "plain", look={"in": "typewriter"})
    line = overlays_ass([o], 1080, 1920).splitlines()[-1]
    assert line.count(r"\alpha&HFF&") == 3
    hook = TextOverlay("x", 0, 2, "hook", look={"in": "none"})
    assert r"\fscx70" not in overlays_ass([hook], 1080, 1920).splitlines()[-1]


def test_bundled_fonts_are_flagged_for_fontsdir() -> None:
    assert textlook.bundled([{"font": "knewave"}]) and not textlook.bundled(
        [{"font": "impact"}, {}]
    )
