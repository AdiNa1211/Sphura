"""The banner that replaces a stream's face camera: the game's own frames, blurred, darkened and
graded blue/purple, fading in from the game above with a soft glow. The frames come from the
stream already being decoded (no second decoder). The editor preview draws the same banner live
(editor.js edCoverDraw / edCoverHtml); keep the numbers in step."""

from __future__ import annotations

from typing import Any

GAME_TOP = 0.12  # the game area starts below a stream's header strip (share of the height)
TINT, STATIC_TINT = 0.32, 0.45  # opacity of the blue-purple grade
STATIC_DARK = 0.25
FADE = 0.28  # the fade-in's height, as a share of the banner's own height
BLUE, PURPLE = "0x1b2a8f", "0x7a2fb0"
MODES = ("live", "cinematic", "static", "media")


def banner_params(cv: dict[str, Any]) -> tuple[str, float, float]:
    """(mode, blur sigma in output pixels, darkness 0..1) from the saved settings."""
    mode = cv.get("mode") if cv.get("mode") in MODES else "live"
    sigma = float(cv.get("blur", 30)) / 100 * 44
    dark = float(cv.get("dim", 35)) / 100 * 0.7
    if mode == "cinematic":
        sigma, dark = sigma * 1.5, min(0.92, dark + 0.1)
    return str(mode), sigma, dark


def _glow(n: int) -> str:
    """A small colour map (blue left, violet bottom right) that is scaled up and screened on."""
    blue, violet = (0.05, 0.119, 0.22), (0.105, 0.053, 0.155)
    g1 = "exp(-((X/W-0.18)*1.65*(X/W-0.18)*1.65+(Y/H-0.5)*(Y/H-0.5))/0.12)"
    g2 = "exp(-((X/W-0.85)*1.65*(X/W-0.85)*1.65+(Y/H-0.95)*(Y/H-0.95))/0.18)"

    def ch(i: int) -> str:
        return f"255*({blue[i]}*{g1}+{violet[i]}*{g2})"

    return f"nullsrc=s=64x{n}:r=30,format=gbrp,geq=r='{ch(0)}':g='{ch(1)}':b='{ch(2)}'"


def n_ramp(hb: int, fh: int) -> tuple[int, int]:
    n = max(hb // 8, 8)
    return n, max(round(n * fh / hb), 1)


def _media_chain(
    idx: int, w: int, hb: int, dark: float, y0: int, ramp: tuple[int, int], ass_name: str | None,
    cv: dict[str, Any],
) -> list[str]:
    """Your image or GIF fills the banner (cover-fitted), darkened a little, with a solid edge
    (no ramp), so nothing of the camera behind it shows. Branding text is drawn by the caption
    pass as usual."""
    n, r = ramp
    k = 1 - dark
    zoom = min(max(float(cv.get("zoom", 1.0)), 1.0), 4.0)  # size and position set in the editor
    px, py = (min(max(float(cv.get(a, 0.5)), 0.0), 1.0) for a in ("px", "py"))
    zw, zh = round(w * zoom) // 2 * 2, round(hb * zoom) // 2 * 2
    if cv.get("stretch"):  # squeezed to exactly the banner box: no bars, nothing cropped
        place = f"scale={w}:{hb}"
    elif cv.get("fit"):  # the whole picture, letterboxed in black
        place = (f"scale={w}:{hb}:force_original_aspect_ratio=decrease,"
                 f"pad={w}:{hb}:(ow-iw)/2:(oh-ih)/2:color=black")  # fmt: skip
    else:
        place = (f"scale={zw}:{zh}:force_original_aspect_ratio=increase,"
                 f"crop={w}:{hb}:(iw-{w})*{px:.4f}:(ih-{hb})*{py:.4f}")  # fmt: skip
    if r == 0:
        return [
            f"[{idx}:v:0]fps=30,{place},setsar=1,lutrgb=r='val*{k:.3f}':g='val*{k:.3f}':b='val*{k:.3f}',"
            f"format=yuv420p[bn]",
            f"[vcv][bn]overlay=0:{y0}:shortest=1:format=auto[vcv2]",
            f"[vcv2]ass={ass_name}[vf]" if ass_name else "[vcv2]null[vf]",
        ]
    return [
        f"[{idx}:v:0]fps=30,{place},setsar=1,lutrgb=r='val*{k:.3f}':g='val*{k:.3f}':b='val*{k:.3f}',"
        f"format=yuva420p[mm]",
        f"nullsrc=s=4x{n}:r=30,format=gray,geq=lum='min(255,255*Y/{r})',"
        f"scale={w}:{hb}:flags=bilinear[mk]",
        "[mm][mk]alphamerge[bn]",
        f"[vcv][bn]overlay=0:{y0}:shortest=1:format=auto[vcv2]",
        f"[vcv2]ass={ass_name}[vf]" if ass_name else "[vcv2]null[vf]",
    ]


LOGO = 0.15  # the channel logo's width, as a share of the Short


def logo_chain(logo_in: int, w: int, h: int, top: float) -> list[str]:
    """[vlg] -> [vf]: the channel logo in a circle at the left of the banner, on its middle
    line. The editor preview draws the same (editor.js edCoverHtml)."""
    y = round(h * top)
    d = round(min(w * LOGO, (h - y) * 0.8)) // 2 * 2
    c = (d - 1) / 2
    edge = f"clip({d / 2}-hypot(X-{c},Y-{c}),0,1)"
    return [
        f"[{logo_in}:v]trim=end_frame=1,scale={d}:{d}:force_original_aspect_ratio=increase:"
        f"flags=lanczos,crop={d}:{d},format=rgba,"
        f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='alpha(X,Y)*{edge}'[lgo]",
        f"[vlg][lgo]overlay={round(w * 0.06)}:{round(y + (h - y) / 2 - d / 2)}:"
        "eof_action=repeat:format=auto[vf]",
    ]


def banner_chain(
    cv: dict[str, Any], w: int, h: int, ass_name: str | None, gradients: bool,
    media_in: int | None = None,
) -> list[str]:
    """[vcv] (footage w x h) -> [vf] with the banner over its bottom part."""
    mode, sigma, dark = banner_params(cv)
    y0 = min(max(round(h * float(cv["top"])) // 2 * 2, 2), h - 2)
    hb = (h - y0) // 2 * 2
    game_end = y0 = h - hb
    # The fade reaches up over the game's last rows, so the camera below never shows through it
    fh = 0 if mode == "media" else round(hb * FADE)  # your own picture has a solid edge
    hb = (hb + fh) // 2 * 2
    y0 = h - hb
    grad = (
        f"gradients=s={w}x{hb}:c0={BLUE}:c1={PURPLE}:x0=0:y0=0:x1={w}:y1={hb}:nb_colors=2:seed=7:rate=30"
        if gradients
        else f"color=c={PURPLE}:s={w}x{hb}:r=30"
    )
    static = mode == "static"
    if mode == "media" and media_in is not None:
        return _media_chain(
            media_in, w, hb, dark, y0, (0, 0) if fh == 0 else n_ramp(hb, fh), ass_name, cv
        )
    # blend weighs the first input by all_opacity, so the video keeps 1 - tint
    keep = 1 - (STATIC_TINT if static else TINT)
    k = 1 - (STATIC_DARK if static else dark)
    shade = f"lutrgb=r='val*{k:.3f}':g='val*{k:.3f}':b='val*{k:.3f}'"
    n = max(hb // 8, 8)
    ramp = max(round(n * fh / hb), 1)
    if static:
        base = f"color=c=0x090b1c:s={w}x{hb}:r=30,format=gbrp[bb]"
        src: list[str] = []
    else:
        gy = round(h * GAME_TOP) // 2 * 2
        gh = max(game_end - gy, 64) // 2 * 2
        bw, bh = max(w // 4, 2) // 2 * 2, max(hb // 4, 2) // 2 * 2
        zoom = 1.18 if mode == "cinematic" else 1.0
        zw, zh = round(bw * zoom) // 2 * 2, round(bh * zoom) // 2 * 2
        mix = "tmix=frames=8" if mode == "cinematic" else "tmix=frames=3"
        src = ["[vcv]split=2[vm][vb]"]
        base = (
            f"[vb]crop={w}:{gh}:0:{gy},scale={zw}:{zh}:force_original_aspect_ratio=increase,"
            f"crop={bw}:{bh},gblur=sigma={max(sigma / 4, 0.1):.2f},{mix},"
            f"scale={w}:{hb}:flags=bilinear,eq=saturation=1.1,format=gbrp[bb]"
        )
    parts = [
        *src,
        base,
        f"{grad},format=gbrp[bg]",
        f"[bb][bg]blend=all_mode=normal:all_opacity={keep:.2f}:shortest=1,{shade}[gr]",
        f"{_glow(n)},scale={w}:{hb}:flags=bilinear[gl]",
        "[gr][gl]blend=all_mode=screen:all_opacity=1:shortest=1[lit]",
        f"nullsrc=s=4x{n}:r=30,format=gray,geq=lum='min(255,255*Y/{ramp})',"
        f"scale={w}:{hb}:flags=bilinear[mk]",
        "[lit][mk]alphamerge[bn]",
        f"{'[vcv]' if static else '[vm]'}[bn]overlay=0:{y0}:shortest=1:format=auto[vcv2]",
    ]
    out = "[vcv2]"
    parts.append(f"{out}ass={ass_name}[vf]" if ass_name else f"{out}null[vf]")
    return parts
