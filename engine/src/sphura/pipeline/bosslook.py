"""What is written over a boss ranking video, as ASS subtitles: small tags for boss, tier and
tries, name cards, death stamps, spoken lines and the tier list itself."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from sphura.infrastructure.media.ffmpeg.fontmetrics import metrics

W, H = 1920, 1080
FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
TITLE, BODY = "Anton", "Barlow Condensed ExtraBold"
FILES = {TITLE: "Anton-Regular.ttf", BODY: "BarlowCondensed-ExtraBold.ttf"}
RGB = {"S": "E6192D", "A": "FF7D1A", "B": "FFC42D", "C": "37C06F", "D": "7FA5CB"}
GOLD, WHITE, INK = "FFCB3D", "FFFFFF", "0B0B0D"
CAM = (1064, 145, 832, 600)  # the camera beside the game: x, y, width, height
GAME_W = 1040
POP = r"\fscx118\fscy118\t(0,90,\fscx100\fscy100)"


@lru_cache(maxsize=512)
def width(text: str, font: str, size: float) -> float:
    m = metrics(str(FONTS / FILES[font]))
    return m.width(text, size) if m else len(text) * size * 0.4


def bgr(rgb: str) -> str:
    return f"&H{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}&"


def clean(s: str) -> str:
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def fit(text: str, font: str, size: float, room: float, lines: int) -> tuple[float, list[str]]:
    """The largest size at which the text fits the room on that many lines, and those lines."""
    words = clean(text).split()
    while True:
        out: list[str] = []
        for w in words:
            if out and width(f"{out[-1]} {w}", font, size) <= room:
                out[-1] += f" {w}"
            else:
                out.append(w)
        if (len(out) <= lines and all(width(x, font, size) <= room for x in out)) or size < 26:
            return size, out
        size *= 0.95


def stamp_of(t: float) -> str:
    t = max(t, 0.0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


class Sheet:
    """Lines of one shot, timed from its first frame."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def put(self, a: float, b: float, tags: str, text: str, layer: int = 1) -> None:
        if b - a >= 0.02:
            self.lines.append(f"Dialogue: {layer},{stamp_of(a)},{stamp_of(b)},base,,0,0,0,,"
                              f"{{{tags}}}{text}")  # fmt: skip

    def box(self, a: float, b: float, x: float, y: float, w: float, h: float, rgb: str,
            alpha: int = 0, r: float = 0, layer: int = 0) -> None:  # fmt: skip
        """A filled rectangle with round corners. alpha: 0 solid, 255 invisible."""
        k = r * 0.45
        path = (
            f"m {r:.0f} 0 l {w - r:.0f} 0 b {w - k:.0f} 0 {w:.0f} {k:.0f} {w:.0f} {r:.0f} "
            f"l {w:.0f} {h - r:.0f} b {w:.0f} {h - k:.0f} {w - k:.0f} {h:.0f} {w - r:.0f} {h:.0f} "
            f"l {r:.0f} {h:.0f} b {k:.0f} {h:.0f} 0 {h - k:.0f} 0 {h - r:.0f} "
            f"l 0 {r:.0f} b 0 {k:.0f} {k:.0f} 0 {r:.0f} 0"
        ) if r else f"m 0 0 l {w:.0f} 0 l {w:.0f} {h:.0f} l 0 {h:.0f}"  # fmt: skip
        self.put(a, b, rf"\an7\pos({x:.0f},{y:.0f})\bord0\shad0\1c{bgr(rgb)}\1a&H{alpha:02X}&\p1",
                 path, layer)  # fmt: skip

    def write(self, a: float, b: float, text: str, font: str, size: float, x: float, y: float,
              rgb: str = WHITE, edge: float = 0, an: int = 5, more: str = "",
              layer: int = 2) -> None:  # fmt: skip
        self.put(a, b, rf"\an{an}\pos({x:.0f},{y:.0f})\fn{font}\fs{size:.0f}\1c{bgr(rgb)}"
                 rf"\3c{bgr(INK)}\bord{edge:g}\shad0{more}", clean(text), layer)  # fmt: skip

    def block(self, a: float, b: float, text: str, font: str, size: float, room: float, x: float,
              y: float, rgb: str = WHITE, lines: int = 2, edge: float = 7,
              more: str = POP) -> float:  # fmt: skip
        """Centred lines around (x, y). Returns where the text ends below."""
        size, rows = fit(text, font, size, room, lines)
        step = size * (0.74 if font == TITLE else 0.86)
        for i, line in enumerate(rows):
            self.write(a, b, line, font, size, x, y + (i - (len(rows) - 1) / 2) * step, rgb, edge,
                       more=more)  # fmt: skip
        return y + len(rows) / 2 * step

    def tag(self, a: float, b: float, t: dict[str, Any], x: float, y: float) -> None:
        """The small label: tier, boss and tries."""
        n = max(width(t["name"], TITLE, 64), width(t["line"], BODY, 37))
        if x < 0:  # measured from the right edge
            x += W - 112 - n
        self.box(a, b, x, y, 112 + n, 98, "0E0E12", 45, 12)
        self.box(a, b, x + 11, y + 12, 74, 74, RGB[t["tier"]], 0, 12, 1)
        self.write(a, b, t["tier"], TITLE, 84, x + 48, y + 49, INK)
        self.write(a, b, t["name"], TITLE, 64, x + 97, y + 36, an=4)
        self.write(a, b, t["line"], BODY, 37, x + 98, y + 76, GOLD, an=4)

    def file(self) -> str:
        head = [
            "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}",
            "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: base,{TITLE},80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,"
            "0,0,1,0,0,5,0,0,0,1", "", "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]  # fmt: skip
        return "\n".join(head + self.lines) + "\n"


def shot(s: dict[str, Any], texts: list[dict[str, Any]], bosses: list[dict[str, Any]]) -> Sheet:
    """Everything written over one shot."""
    out = Sheet()
    split = s["mode"] == "split"
    cx, room = (520.0, 940.0) if split else (W / 2, W * 0.88)
    if s.get("tag"):
        x, y = (CAM[0], CAM[1] + CAM[3] + 31) if split else (s.get("tag_x", 56), 48)
        out.tag(0, s["d"], s["tag"], x, y)
        if split:
            _frame(out, s["d"], RGB[s["tag"]["tier"]])
    for t in texts:
        a, b = t["a"] - s["at"], min(t["b"] - s["at"], s["d"])
        if a >= s["d"] - 0.02 or b <= 0.02:
            continue
        on = a > -0.01  # it appears here; else it goes on from the shot before
        t = {**t, "x": s.get("tag_x", 56)}
        _text(out, t, max(a, 0.0), b, cx, room, split, POP if on else "", bosses)
    return out


def _frame(out: Sheet, d: float, rgb: str) -> None:
    x, y, w, h = CAM
    for r in ((x - 4, y - 4, w + 8, 6), (x - 4, y + h - 2, w + 8, 6), (x - 4, y, 6, h),
              (x + w - 2, y, 6, h)):  # fmt: skip
        out.box(0, d, *r, rgb)


def _text(out: Sheet, t: dict[str, Any], a: float, b: float, cx: float, room: float, split: bool,
          pop: str, bosses: list[dict[str, Any]]) -> None:  # fmt: skip
    kind, s = t["kind"], t["s"]
    if kind == "big":
        end = out.block(a, b, s, TITLE, 188, room, cx, H * 0.46, more=pop, edge=8)
        if t.get("sub"):
            size, rows = fit(t["sub"], BODY, 62, room * 0.94, 1)
            w = width(rows[0], BODY, size)
            y = end + 44
            out.box(a, b, cx - w / 2 - 26, y - 33, w + 52, 66, RGB.get(t.get("tier", ""), GOLD), 0,
                    10, 1)  # fmt: skip
            out.write(a, b, rows[0], BODY, size, cx, y, INK)
    elif kind == "left":
        out.block(a, b, s, TITLE, 196, room, cx, 300, RGB[t["tier"]], 1, 9, pop)
    elif kind == "cap":
        out.block(a, b, s, BODY, 102, room * 0.96, cx, 925, lines=2, edge=7, more=pop)
    elif kind == "quote":
        y = 860 if t.get("meaning") else 890
        end = out.block(a, b, s, BODY, 108, room * 0.98, cx, y, GOLD, 2, 7, pop)
        if t.get("meaning"):
            out.block(a, b, t["meaning"], BODY, 66, room * 0.98, cx, end + 34, edge=5, more="")
    elif kind == "stamp":
        w = width(s, TITLE, 172) + 72
        x, y = cx, 320
        turn = r"\frz8"
        path = f"m 0 0 l {w:.0f} 0 l {w:.0f} 178 l 0 178"
        red = bgr("FF2B3D")
        out.put(a, b, rf"\an5\pos({x:.0f},{y})\bord10\shad0\1c{bgr('0C080A')}\1a&H50&\3c{red}"
                rf"{turn}{pop}\p1", path, 1)  # fmt: skip
        out.write(a, b, s, TITLE, 172, x, y, "FF2B3D", 0, more=turn + pop)
    elif kind == "tag":
        out.tag(a, b, t["tag"], t["x"], 48)
    elif kind == "tier":
        z, cy = 330.0, H * 0.42
        out.box(a, b, cx - z / 2, cy - z / 2, z, z, RGB[s], 0, 44, 1)
        out.write(a, b, s, TITLE, 392, cx, cy, INK, more=pop)
        out.block(a, b, t["sub"], TITLE, 112, room, cx, cy + z / 2 + 92, edge=6, more=pop)
    elif kind == "title":
        end = out.block(a, b, s, TITLE, 290, room, cx, H * 0.4, lines=1, edge=9, more=pop)
        out.block(a, b, t["sub"], TITLE, 160, room, cx, end + 70, RGB["S"], 2, 8, pop)
    elif kind == "rules":
        out.block(a, b, s, TITLE, 160, room, cx, H * 0.18, GOLD, 1, 7, pop)
        for i, line in enumerate(("HOW MANY TRIES IT TOOK", "HOW LONG I FOUGHT",
                                  "HOW OFTEN I LOST AT THE LAST MOMENT")):  # fmt: skip
            out.block(min(a + 0.35 * (i + 1), b), b, f"{i + 1}. {line}", BODY, 100, room, cx,
                      H * (0.38 + 0.13 * i), lines=1)  # fmt: skip
        out.block(a, b, "MY OWN STREAMS. NOT THE INTERNET'S OPINION.", BODY, 78, room, cx, H * 0.85,
                  RGB["A"], 1, more="")  # fmt: skip
    elif kind == "verdict":
        _verdict(out, t, a, b)
    elif kind == "list":
        _list(out, t, a, b, bosses)


def _verdict(out: Sheet, t: dict[str, Any], a: float, b: float) -> None:
    c = RGB[t["tier"]]
    out.block(a, b, t["s"], TITLE, 214, W * 0.9, W / 2, H * 0.21, lines=1, edge=8, more="")
    facts = [(str(t["tries"]), "TRY" if t["tries"] == 1 else "TRIES"),
             (str(t["minutes"]), "MINUTE" if t["minutes"] == 1 else "MINUTES")]  # fmt: skip
    if t.get("closest") is not None:
        facts.append((f"{t['closest']}%", "CLOSEST LOSS"))
    for i, (big, small) in enumerate(facts):
        x = W * (0.18 + 0.21 * i)
        out.write(a, b, big, TITLE, 250, x, H * 0.55, c, 8)
        out.write(a, b, small, BODY, 66, x, H * 0.55 + 132, WHITE, 5)
    at = min(a + 0.55, b)
    x, y, z = W * 0.82, H * 0.53, 330.0
    path = f"m 0 0 l {z:.0f} 0 l {z:.0f} {z:.0f} l 0 {z:.0f}"
    slam = r"\fscx170\fscy170\t(0,110,\fscx100\fscy100)"
    out.put(at, b, rf"\an5\pos({x:.0f},{y:.0f})\bord0\shad0\1c{bgr(c)}\frz-7{slam}\p1", path, 3)
    out.write(at, b, t["tier"], TITLE, 392, x, y, INK, more=rf"\frz-7{slam}", layer=4)
    out.write(at, b, f"#{t['rank']}", TITLE, 150, x, y + z / 2 + 86, WHITE, 7)


# ---- the tier list


def rows_of(tiers: list[str]) -> dict[str, tuple[int, int]]:
    """Top and height of each row of the list, for the tiers that have a boss."""
    order = [t for t in "SABCD" if t in tiers]
    h = (H - 40 - 6 * (len(order) - 1)) // max(len(order), 1)
    h = min(h, 300)
    top = (H - h * len(order) - 6 * (len(order) - 1)) // 2
    return {t: (top + i * (h + 6), h) for i, t in enumerate(order)}


def tiles(bosses: list[dict[str, Any]]) -> list[tuple[int, int, int, int, int]]:
    """Where each boss's picture goes: number in `bosses`, x, y, width, height. A long D tier is
    written out instead."""
    out = []
    for t, (y, h) in rows_of([b["tier"] for b in bosses]).items():
        own = [i for i, b in enumerate(bosses) if b["tier"] == t]
        if len(own) > 14:
            continue
        room = W - 20 - 170 - 30
        w = min(room // max(len(own), 1) - 8, 232)
        for j, i in enumerate(own):
            out.append((i, 200 + j * (w + 8), y + 8, w, h - 46))
    return out


def _list(out: Sheet, t: dict[str, Any], a: float, b: float, bosses: list[dict[str, Any]]) -> None:
    rows = rows_of([x["tier"] for x in bosses])
    when = {k: a + float(v) for k, v in t["rows"]}
    first = a + float(t["first"])
    placed = {i: (x, y, w, h) for i, x, y, w, h in tiles(bosses)}
    for k, (y, h) in rows.items():
        at = when.get(k, a)
        out.write(at, b, k, TITLE, min(196, h * 0.92), 105, y + h / 2, INK, more=POP)
        own = [i for i, x in enumerate(bosses) if x["tier"] == k]
        if own and own[0] not in placed:
            size, line = 41.0, " \u00b7 ".join(bosses[i]["name"].upper() for i in own)
            while True:
                size, rowsof = fit(line, BODY, size, W - 260, 99)
                if len(rowsof) * size * 0.93 < h - 12 or size < 24:
                    break
                size -= 1
            for j, part in enumerate(rowsof):
                out.write(at, b, part, BODY, size, 206, y + 26 + j * size * 0.93, "C9D6E4", an=4)
        for i in own:
            if i not in placed:
                continue
            x, ty, w, th = placed[i]
            start = first + 2.5 if i == 0 else at
            if i == 0:
                out.write(at, first + 2.5, "?", TITLE, th * 1.05, x + w / 2, ty + th / 2, RGB["S"])
            size, name = fit(bosses[i]["name"].upper(), BODY, 36, w, 1)
            out.write(start, b, name[0], BODY, size, x + w / 2, ty + th + 19, WHITE, 2)
    if bosses:
        out.write(first, first + 2.5, f"#1 {bosses[0]['name'].upper()}", TITLE,
                  fit(f"#1 {bosses[0]['name'].upper()}", TITLE, 250, W * 0.94, 1)[0],
                  W / 2, 868, GOLD, 10, more=POP, layer=6)  # fmt: skip
