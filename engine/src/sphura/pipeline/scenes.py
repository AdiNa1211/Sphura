"""A part of a Short with a framing of its own: areas of the recording placed on black, among
them a held still (the last blow, kept under the face that reacts to it).

Stored as segment_audio[i]["scene"], so it moves, splits and copies with its part."""

from __future__ import annotations

from typing import Any

SOFT_STEPS = 14  # an edge fades out in this many steps
MOST = 4  # layers in one scene


def _rect(v: Any) -> list[float] | None:
    try:
        x, y, w, h = (float(n) for n in v)
    except (TypeError, ValueError):
        return None
    if w <= 0.01 or h <= 0.01 or not (0 <= x < 1 and 0 <= y < 1):
        return None
    return [round(n, 4) for n in (x, y, min(w, 1 - x), min(h, 1 - y))]


def clean(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    layers = []
    for ly in (raw.get("layers") or [])[:MOST]:
        src, dst = _rect(ly.get("src")), _rect(ly.get("dst"))
        if src is None or dst is None:
            continue
        one: dict[str, Any] = {"src": src, "dst": dst}
        for k, lo, hi in (("hold_s", 0.0, 1e6), ("dim", 0.05, 1.0), ("soft", 0.01, 0.3)):
            if ly.get(k) is not None:
                one[k] = round(min(max(float(ly[k]), lo), hi), 3)
        layers.append(one)
    out: dict[str, Any] = {"layers": layers}
    if raw.get("role"):
        out["role"] = str(raw["role"])[:20]
    for k in ("hit", "line"):  # recording times the score lands on
        if raw.get(k) is not None:
            out[k] = round(float(raw[k]), 3)
    if raw.get("up"):
        out["up"] = True
    return out


def of(segment_audio: list[dict[str, Any]], n: int, lead: int = 0) -> list[dict[str, Any] | None]:
    """The scene of each of n parts, after `lead` parts without; [] when no part has one."""
    got = [segment_audio[i].get("scene") if i < len(segment_audio) else None for i in range(n)]
    return [*([None] * lead), *got] if any(got) else []


def _even(v: float) -> int:
    return max(2, round(v) // 2 * 2)


def _soften(w: int, h: int, soft: float) -> str:
    """Edges fading to black, as nested strips: needs no second picture to stay in step with."""
    n, out = SOFT_STEPS, []
    dx, dy = max(1.0, w * soft / n), max(1.0, h * soft / n)
    for k in range(n, 0, -1):
        a = 1 - (k - 0.5) / (k + 0.5) if k < n else 0.5 / n
        x, y = round(dx * k), round(dy * k)
        c = f"color=black@{a:.4f}:t=fill"
        out += [
            f"drawbox=0:0:{x}:{h}:{c}",
            f"drawbox={w - x}:0:{x}:{h}:{c}",
            f"drawbox=0:0:{w}:{y}:{c}",
            f"drawbox=0:{h - y}:{w}:{y}:{c}",
        ]
    return "," + ",".join(out)


def chain(
    scene: dict[str, Any],
    src: str,
    out: str,
    tag: str,
    out_w: int,
    out_h: int,
    stills: dict[int, str],
) -> list[str]:
    """[src] (one part of the recording) -> [out]. stills: layer -> the input that holds it."""
    layers = scene["layers"]
    live = [i for i in range(len(layers)) if i not in stills]
    parts = [f"[{src}]split={len(live) + 1}[{tag}b]" + "".join(f"[{tag}s{i}]" for i in live)]
    parts.append(
        f"[{tag}b]scale={out_w}:{out_h},drawbox=color=black:t=fill,setsar=1,format=yuv420p[{tag}0]"
    )
    for k, ly in enumerate(layers):
        sx, sy, sw, sh = ly["src"]
        dx, dy, dw, dh = ly["dst"]
        w, h = _even(dw * out_w), _even(dh * out_h)
        a = f"[{stills[k]}]trim=end_frame=1,setpts=0," if k in stills else f"[{tag}s{k}]"
        dim = float(ly.get("dim") or 1.0)
        shade = f",drawbox=color=black@{1 - dim:.3f}:t=fill" if dim < 0.99 else ""
        soft = _soften(w, h, float(ly["soft"])) if ly.get("soft") else ""
        parts.append(
            f"{a}crop=iw*{sw:.4f}:ih*{sh:.4f}:iw*{sx:.4f}:ih*{sy:.4f},scale={w}:{h}:"
            f"force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},setsar=1,"
            f"format=yuv420p{shade}{soft}[{tag}l{k}]"
        )
        parts.append(
            f"[{tag}{k}][{tag}l{k}]overlay={round(dx * out_w)}:{round(dy * out_h)}"
            f":eof_action=repeat[{tag}{k + 1}]"
        )
    parts.append(f"[{tag}{len(layers)}]setsar=1,format=yuv420p[{out}]")
    return parts


def plain(src: str, out: str, out_w: int, out_h: int) -> list[str]:
    """A part without a scene beside parts that have one: the middle of its frame."""
    return [
        f"[{src}]scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={out_w}:{out_h},setsar=1,format=yuv420p[{out}]"
    ]
