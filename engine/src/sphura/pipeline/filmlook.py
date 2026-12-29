"""How the shots of a film are framed and where its words go, for any stream layout.

The game keeps its own size wherever the recording allows; a face gets the whole width; the
last blow stays on screen under the face that reacts to it."""

from __future__ import annotations

from typing import Any

from sphura.domain.models import TextOverlay
from sphura.pipeline.film import Piece
from sphura.pipeline.stage_layout import FULL, Rect, StageLayout

TALL = 16 / 9  # a share of the height is this much longer than the same share of the width
CROP: Rect = (0.1, 0.065, 0.8, 0.585)  # the usual game area without its overlays (STREAM_CANVAS)
CROP_CAM: Rect = (0.1, 0.745, 0.8, 0.255)
STILL_DIM, CARD_DIM = 0.42, 0.22  # the still under a face; behind a line on its own
EDGE = 0.013  # the overlay's frame line around the camera stays out
FACE_HIGH = 0.54  # a face takes this much of the picture at most
Layer = dict[str, Any]


def _mode(k: StageLayout) -> str:
    if k == FULL:
        return "wide"
    if k.usual:
        return "usual"
    return "below" if k.cam is not None and k.cam[1] < k.game[1] else "above"


def _cover(src: Rect, wide: float, high: float, wide_source: bool = False) -> list[float]:
    """The middle of `src` with the shape of a box `wide` x `high` (shares of the Short)."""
    x, y, w, h = src
    k = 1 / TALL if wide_source else TALL  # pixels of one share of height, against width
    want = (high * TALL) / wide  # height over width, in pixels
    have = h * k / w
    if have > want:
        nh = want * w / k
        return [x, y + (h - nh) / 2, w, nh]
    nw = h * k / want
    return [x + (w - nw) / 2, y, nw, h]


def _face_of(k: StageLayout) -> Rect | None:
    f = k.face or k.cam
    if f is None or (k.usual and f[2] > 0.8):
        return None if f is None else CROP_CAM
    return (f[0], f[1] + EDGE, f[2], f[3] - 2 * EDGE)


def game_layers(k: StageLayout, cam: bool) -> list[Layer]:
    """The game over the whole width with the streamer filling what is left: never a black area,
    whatever the stream itself leaves empty."""
    m = _mode(k)
    game = CROP if m == "usual" else (0.0, 0.0, 1.0, 1.0) if m == "wide" else k.game
    face = _face_of(k)
    if m == "wide" or not cam or face is None:
        return [{"src": _cover(game, 1, 1, m == "wide"), "dst": [0, 0, 1, 1]}]
    if m == "usual":
        return [
            {"src": list(CROP), "dst": [0, 0, 1, 0.7]},
            {"src": list(CROP_CAM), "dst": [0, 0.7, 1, 0.3]},
        ]
    high = min(game[3], 0.66)
    rest = 1 - high
    above = m == "below"  # the camera keeps the side it has on the stream
    return [
        {"src": _cover(game, 1, high), "dst": [0, rest if above else 0, 1, high]},
        {"src": _cover(face, 1, rest), "dst": [0, 0 if above else high, 1, rest]},
    ]


def layers(p: Piece, k: StageLayout, held: StageLayout | None, cam: bool) -> list[Layer]:
    if p.scene == "game":
        return game_layers(k, cam)
    face = _face_of(k) if p.scene != "black" else None
    if p.scene != "black" and face is None:
        return game_layers(k, cam)
    top = 0.0 if face is None else round(min(face[3] / face[2], FACE_HIGH), 4)
    still = k if p.held is None or held is None else held
    area = CROP if still.usual else still.game
    back: Layer = {
        "src": _cover(area, 1, 1 - top, still == FULL),
        "dst": [0, top, 1, round(1 - top, 4)],
        "dim": CARD_DIM if p.scene == "black" else STILL_DIM,
    }
    if p.held is not None and held is not None:
        back["hold_s"] = p.held[1]
    if face is None:
        return [back]
    return [back, {"src": _cover(face, 1, top), "dst": [0, 0, 1, top]}]


# ---------------------------------------------------------------- words

FONTS = {
    "them": ("cormorant", 0.725, 0.40, "plain", 0.7),
    "me": ("anton", 0.577, 0.45, "caps", 0.9),
}


def _wrap(text: str, per_line: int) -> list[str]:
    words, rows = text.split(), [""]
    for w in words:
        if rows[-1] and len(rows[-1]) + 1 + len(w) > per_line:
            rows.append("")
        rows[-1] = f"{rows[-1]} {w}".strip()
    if len(rows) == 2 and len(rows[1]) < 0.45 * len(rows[0]):  # no single word left alone
        best = min(
            range(1, len(words)),
            key=lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))),
        )
        rows = [" ".join(words[:best]), " ".join(words[best:])]
    return rows


def words(
    text: str,
    by: str,
    t0: float,
    t1: float,
    y: float,
    px: float,
    calm: bool = False,
    x: float = 0.5,
    color: str = "",
    width: float = 0.9,
) -> TextOverlay:
    """A line at about px pixels high on a 1080 wide Short, smaller when it wouldn't fit."""
    font, em, wide, style, base = FONTS[by if by in FONTS else "me"]
    if by == "them":
        text = f"\u201c{text}\u201d"
    fit = max(int(width * 1080 / (px * wide)), 6)
    rows = _wrap(text, fit) if len(text) > fit else [text]
    if len(rows) > 2:
        rows = _wrap(text, max(len(text) // 2 + 3, 8))
    longest = max(map(len, rows))
    px = min(px, width * 1080 / (longest * wide))
    look: dict[str, Any] = {
        "font": font,
        "outline": 0.0 if by == "tag" else 0.035,
        "shadow": 0.03,
        "in": "none" if calm else "fade",
        "anim_s": 0.12,
    }
    if x != 0.5:
        look["x"] = round(x, 3)
    size = px / em / (1080 * 0.085 * base)
    return TextOverlay(
        "\n".join(rows),
        round(t0, 3),
        round(t1, 3),
        style,
        round(y, 3),
        round(size, 3),
        color,
        look=look,
    )


def spot(p: Piece, k: StageLayout) -> tuple[float, float]:
    """Where a line goes on this shot, and how big it may be."""
    big = 150.0 if len(p.text) <= 12 else 104.0
    if p.scene == "black":
        return 0.5, 180.0
    if p.scene in ("release", "face"):
        return 0.7, 112.0 if p.by == "them" else 124.0
    m = _mode(k)
    if m == "below":  # on the game, under its own bars
        return 0.6, min(big, 118.0)
    return (0.47 if p.by == "them" else 0.2), big


def counters(p: Piece, k: StageLayout, t0: float, t1: float, count: bool) -> list[TextOverlay]:
    """The small facts beside the action: which attempt this is, what the boss had left."""
    q = p.take
    if q is None or p.scene != "game" or k == FULL or (p.role == "hook" and p.text):
        return []
    rows: list[tuple[str, str, bool]] = []
    if q.kind == "fall" and q.number and count:
        rows.append(("DEATH", str(q.number), False))
    if q.hp is not None and (q.kind == "strike" or p.role == "almost"):
        n = max(1, round(q.hp * 100))
        rows.append(("BOSS HEALTH", f"{n}%", n <= 20))
    if not rows:
        return []
    out: list[TextOverlay] = []
    # An almost says the health first, then which death it became
    cuts = (
        [t0, t1] if len(rows) == 1 else [t0, min(max(t0 + (p.hit or p.b) - p.a, t0 + 0.3), t1), t1]
    )
    if len(rows) == 2:
        rows.reverse()
    for (label, big, red), a, b in zip(rows, cuts, cuts[1:], strict=False):
        color = "#e81e30" if red else ""
        if b - a < 0.2:
            continue
        seam, right = (0.7, False) if _mode(k) == "usual" else (1 - min(k.game[3], 0.66), True)
        tag = words(
            f"{label} {big}", "me", a, b, seam, 64, True, 0.95 if right else 0.05, color, 0.6
        )
        tag.look = {
            **tag.look,
            "align": "right" if right else "left",
            "outline": 0.0,
            "bg": "#000000",
            "bg_a": 0.78,
        }
        out.append(tag)
    return out
