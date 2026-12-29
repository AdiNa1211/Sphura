"""Phase 6b: render a Clip's EDL from the original recording.

Each segment is its own input with a fast input seek, so only the clip's ranges are decoded
(never the whole multi-hour file). Audio is loudness-normalised for social platforms.
Phase 8 effects (punch-ins, flash, slow motion) and text overlays are applied last.
"""

from __future__ import annotations

import contextlib
import logging
import math
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sphura.domain.errors import ToolchainError
from sphura.domain.models import (
    AspectRatio,
    Clip,
    CropKeyframe,
    MediaInfo,
    TextOverlay,
    VideoStream,
)
from sphura.infrastructure.media.ffmpeg.ass import cover_ass, overlays_ass
from sphura.infrastructure.media.ffmpeg.banner import banner_chain, logo_chain
from sphura.infrastructure.media.ffmpeg.process import run_with_progress
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain
from sphura.pipeline import enhance, keyframes, looks, scenes, sfx, textlook
from sphura.pipeline.reframe import crop_x_expression, framed, framing_spans
from sphura.pipeline.sounds import render_events as render_sound_events
from sphura.pipeline.styles import Geometry, geometry
from sphura.pipeline.transitions import join_filters, render_plan
from sphura.ports.media import RenderOutcome

log = logging.getLogger(__name__)

MAX_FPS = 60
MAX_SOURCE_HEIGHT = 2160  # the most of a source's short side that is kept
BASE_SHORT_SIDE = 1080  # the layouts (and the 1080p presets) are drawn for this short side
MAX_DETAIL = 2.0  # 4K
TARGET_LUFS = -14  # what TikTok/Shorts/Reels normalise towards

# Exports go to YouTube, which re-encodes everything: upload well above its own bitrate so
# fast motion, grain and text edges survive the second encode (AQ spends bits on detail)
_ENCODER_ARGS: dict[str, list[str]] = {
    "h264_nvenc": ["-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", "19", "-b:v", "0",
                   "-maxrate", "30M", "-bufsize", "60M", "-spatial-aq", "1",
                   "-rc-lookahead", "20", "-profile:v", "high"],
    "h264_qsv": ["-preset", "medium", "-global_quality", "19", "-profile:v", "high"],
    "h264_amf": ["-quality", "quality", "-rc", "cqp", "-qp_i", "18", "-qp_p", "20"],
    "h264_videotoolbox": ["-b:v", "16M", "-maxrate", "24M"],
    "h264_mf": ["-b:v", "16M"],
    "libx264": ["-preset", "medium", "-crf", "18", "-profile:v", "high"],
    "libopenh264": ["-b:v", "16M"],
}  # fmt: skip
END_FADE_S = 0.25  # the sound eases out on the last frame instead of clicking off
# Tagged so players and YouTube don't guess the colour space (an untagged file can shift)
# (hardware encoders drop the primaries and transfer, so they are also set in the bitstream)
_BT709 = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
          "-color_range", "tv", "-bsf:v", "h264_metadata=colour_primaries=1:"
          "transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0"]  # fmt: skip

# Editor previews: same filter graph at half size, 30 fps, fastest encoder settings
DRAFT_SCALE = 0.5
DRAFT_FPS = 30
_DRAFT_ARGS: dict[str, list[str]] = {
    "h264_nvenc": ["-preset", "p1", "-tune", "ll", "-rc", "vbr", "-cq", "28", "-b:v", "0"],
    "h264_qsv": ["-preset", "veryfast", "-global_quality", "28"],
    "h264_amf": ["-quality", "speed", "-rc", "cqp", "-qp_i", "26", "-qp_p", "28"],
    "h264_videotoolbox": ["-b:v", "4M", "-realtime", "1"],
    "h264_mf": ["-b:v", "4M"],
    "libx264": ["-preset", "ultrafast", "-crf", "26"],
    "libopenh264": ["-b:v", "4M"],
}  # fmt: skip


EXPORT_PRESETS = {"1080p60": (1.0, MAX_FPS), "1080p30": (1.0, 30), "720p": (2 / 3, 30)}


@dataclass(frozen=True, slots=True)
class SuperSource:
    """AI-upscaled footage standing in for the recording's picture (its sound is still used)."""

    files: list[tuple[float, float, Path]]  # recording start, end, file
    height: int  # of the upscaled frame; parts left as they are get scaled to it
    detail: float  # output size against the 1080 layout

    def find(self, a: float, b: float) -> tuple[float, float, Path] | None:
        return next((f for f in self.files if f[0] <= a + 0.002 and f[1] >= b - 0.002), None)


def _detail(v: VideoStream) -> float:
    """Output size factor that keeps a bigger source's detail: 1.0 up to 1080p, 1.33 for QHD,
    2.0 for 4K. A smaller source is never upscaled to more than the 1080 layout."""
    return min(MAX_DETAIL, max(1.0, min(v.display_width, v.display_height) / BASE_SHORT_SIDE))


def _out_scale(clip: Clip, draft: bool, detail: float) -> float:
    """Size of the output against the 1080 layout: the preview and preset factors, else the
    source's own detail (the 1080p30 preset asks for plain 1080p)."""
    scale = _export(clip, draft)[0]
    if draft or scale != 1.0 or clip.publish.get("export_preset") == "1080p30":
        return scale
    return detail


def _encoder_args(encoder: str, draft: bool, scale: float) -> list[str]:
    """Encoder settings; the bitrate caps grow with the picture's area."""
    args = list((_DRAFT_ARGS if draft else _ENCODER_ARGS).get(encoder, []))
    if draft or scale <= 1.0:
        return args
    for i, a in enumerate(args[:-1]):
        if a in ("-b:v", "-maxrate", "-bufsize") and args[i + 1].endswith("M"):
            args[i + 1] = f"{round(float(args[i + 1][:-1]) * scale * scale)}M"
    return args


def _export(clip: Clip, draft: bool) -> tuple[float, int]:
    """(size factor, fps cap) for a preview or the chosen export preset."""
    if draft:
        return DRAFT_SCALE, DRAFT_FPS
    return EXPORT_PRESETS.get(str(clip.publish.get("export_preset")), EXPORT_PRESETS["1080p60"])


def cover_of(clip: Clip) -> dict[str, Any] | None:
    """The face-camera banner when it applies: on, and a vertical or square Short."""
    c = clip.publish.get("cam_cover")
    if not isinstance(c, dict) or not c.get("on") or clip.aspect == AspectRatio.LANDSCAPE:
        return None
    out = {"top": 0.66, "mode": "live", "blur": 30, "dim": 35, "brand": True, "live": True, **c}
    if out["mode"] == "media" and not Path(str(c.get("path") or "")).is_file():
        out["mode"] = "live"  # the image is gone: fall back to the game frames
    return out


def canvas_of(clip: Clip) -> list[dict[str, Any]]:
    """The re-layout layers when they apply: on, with layers, and a vertical or square Short."""
    c = clip.publish.get("canvas")
    if not isinstance(c, dict) or not c.get("on") or clip.aspect == AspectRatio.LANDSCAPE:
        return []
    return [ly for ly in c.get("layers") or [] if isinstance(ly, dict)]


def split_of(clip: Clip) -> dict[str, Any] | None:
    """The second video under the Short when it applies: on, its file there, and a vertical or
    square Short."""
    c = clip.publish.get("split")
    if not isinstance(c, dict) or not c.get("on") or clip.aspect == AspectRatio.LANDSCAPE:
        return None
    if not Path(str(c.get("path") or "")).is_file() or float(c.get("end_s", 0)) <= float(
        c.get("start_s", 0)
    ):
        return None
    return c


def stickers_of(clip: Clip) -> list[dict[str, Any]]:
    """The images placed on the Short whose files are still there."""
    return [
        s for s in clip.publish.get("stickers") or []
        if isinstance(s, dict) and Path(str(s.get("path") or "")).is_file()
        and float(s.get("end_s", 0)) > float(s.get("start_s", 0))
    ]  # fmt: skip


def screens_of(clip: Clip) -> dict[str, dict[str, Any]]:
    """The start and end screens chosen for the Short whose videos are still there."""
    got = clip.publish.get("screens") or {}
    return {
        k: v for k in ("start", "end")
        if isinstance(v := got.get(k), dict) and Path(str(v.get("path") or "")).is_file()
    }  # fmt: skip


def _screens_join(
    screens: dict[str, dict[str, Any]], first: int, w: int, h: int, fps: float,
    total: float = 0.0, tail: float = 0.0,
) -> list[str]:
    """Joins the start/end screen videos to [vmain][amain]: -> [vout][aout].
    With tail > 0, [amain] runs tail seconds past the Short: that part plays over the end screen."""
    parts, order, main = [], [], "[amain]"
    if tail > 0:
        main = "[amain0]"
        parts += [
            "[amain]asplit=2[am1][am2]",
            f"[am1]atrim=end={total:.3f},asetpts=PTS-STARTPTS{main}",
            f"[am2]atrim=start={total:.3f}:end={total + tail:.3f},asetpts=PTS-STARTPTS[atail]",
        ]
    k = first
    for slot in ("start", "main", "end"):
        if slot == "main":
            order.append("[vmain][amain]")
            continue
        if slot not in screens:
            continue
        parts += [
            f"[{k}:v:0]scale={w}:{h}:flags=lanczos,setsar=1,fps={fps:g},format=yuv420p[sv{k}]",
            f"[{k}:a:0]aresample=48000,aformat=channel_layouts=stereo[sa{k}]",
        ]
        if slot == "end" and tail > 0:
            parts.append(f"[sa{k}][atail]amix=inputs=2:duration=first:normalize=0[sa{k}m]")
            order.append(f"[sv{k}][sa{k}m]")
        else:
            order.append(f"[sv{k}][sa{k}]")
        k += 1
    parts.append(f"{main}aformat=channel_layouts=stereo[amain2]")
    joined = "".join(o.replace("[amain]", "[amain2]") for o in order)
    return [*parts, f"{joined}concat=n={len(order)}:v=1:a=1[vout][aout]"]


def _sticker_chain(stickers: list[dict[str, Any]], first: int, src: str, out_w: int,
                   out_h: int, bar_h: int) -> tuple[list[str], str]:  # fmt: skip
    """Each sticker scaled, turned and faded, laid over `src` while it is on; returns the
    filters and the label of the result. Positions are shares of the whole frame, caption
    bar included, as in the editor; `src` is the video without the bar."""
    parts: list[str] = []
    for k, st in enumerate(stickers):
        w = max(2, round(float(st["w"]) * out_w) // 2 * 2)
        rad = float(st.get("rot", 0)) * math.pi / 180
        turn = f",rotate={rad:.4f}:c=none:ow=rotw({rad:.4f}):oh=roth({rad:.4f})" if rad else ""
        op = float(st.get("opacity", 1))
        fade = f",colorchannelmixer=aa={op:.2f}" if op < 1 else ""
        parts.append(f"[{first + k}:v:0]format=rgba,scale={w}:-1{turn}{fade}[sk{k}]")
        x = float(st["x"]) * out_w
        y = float(st["y"]) * (out_h + bar_h) - bar_h
        nxt = f"[so{k}]"
        parts.append(
            f"{src}[sk{k}]overlay=x={x:.1f}-w/2:y={y:.1f}-h/2"
            f":enable='between(t,{float(st['start_s']):.3f},{float(st['end_s']):.3f})'"
            f":format=auto{nxt}"
        )
        src = nxt
    return parts, src


def _split_chain(c: dict[str, Any], src: int, out_w: int, out_h: int) -> list[str]:
    """[vsm] (the Short's footage) over a second video: the main part on top, the other video
    cover-fitted underneath, held on its last frame if it runs out first."""
    top = max(2, round(out_h * float(c.get("ratio", 0.5))) // 2 * 2)
    bot = out_h - top
    # The user's crop, else the game's rows of a tall stream (its face camera stays out)
    crop, rows = c.get("crop"), c.get("rows")
    if crop:
        x0, y0, x1, y1 = (float(n) for n in crop)
        pre = f"crop=iw*{x1 - x0:.4f}:ih*{y1 - y0:.4f}:iw*{x0:.4f}:ih*{y0:.4f},"
    elif rows:
        pre = f"crop=iw:ih*{float(rows[1]) - float(rows[0]):.4f}:0:ih*{float(rows[0]):.4f},"
    else:
        pre = ""
    return [
        f"[vsm]crop={out_w}:{top}:0:(ih-{top})/2,setsar=1,format=yuv420p[vst]",
        f"[{src}:v:0]setpts=PTS-STARTPTS,{pre}scale={out_w}:{bot}:force_original_aspect_ratio=increase:"
        f"flags=lanczos,crop={out_w}:{bot},setsar=1,format=yuv420p,"
        "tpad=stop_mode=clone:stop_duration=600[vsb]",
        "[vst][vsb]vstack=inputs=2:shortest=1,setsar=1,format=yuv420p[vf]",
    ]


def _canvas_chain(layers: list[dict[str, Any]], out_w: int, out_h: int,
                  frame_w: int, frame_h: int) -> list[str]:  # fmt: skip
    """[vc] -> [vf]: the whole frame blurred as a background, then each layer cropped from
    the recording and placed on it, later layers on top."""

    def ev(v: float) -> int:
        return max(2, round(v) // 2 * 2)

    n = len(layers)
    outs = "".join(f"[cv{i}]" for i in range(n))
    parts = [
        f"[vc]split={n + 1}[cbg]{outs}",
        f"[cbg]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
        f"crop={out_w}:{out_h},gblur=sigma=24,eq=brightness=-0.08[cb0]",
    ]
    for i, ly in enumerate(layers):
        sx, sy, sw, sh = ly["src"]
        dx, dy, dw, dh = ly["dst"]
        w, h = ev(dw * out_w), ev(dh * out_h)
        parts.append(
            f"[cv{i}]crop={ev(sw * frame_w)}:{ev(sh * frame_h)}:{round(sx * frame_w)}:"
            f"{round(sy * frame_h)},scale={w}:{h}:force_original_aspect_ratio=increase:"
            f"flags=lanczos,crop={w}:{h}[cl{i}]"
        )
        parts.append(
            f"[cb{i}][cl{i}]overlay={round(dx * out_w)}:{round(dy * out_h)}:format=auto[cb{i + 1}]"
        )
    parts.append(f"[cb{n}]setsar=1,format=yuv420p[vf]")
    return parts


def _geo(clip: Clip, frame_w: int, frame_h: int, draft: bool, detail: float = 1.0) -> Geometry:
    g = geometry(clip, frame_w, frame_h)
    scale = _out_scale(clip, draft, detail)
    if scale == 1.0:
        return g

    def even(v: int) -> int:
        return max(2, round(v * scale) // 2 * 2)

    return Geometry(even(g.out_w), even(g.out_h), even(g.video_h), even(g.bar_h) if g.bar_h else 0)


class FFmpegRenderer:
    def __init__(
        self, toolchain: FFmpegToolchain, logo: Callable[[], Path | None] = lambda: None
    ) -> None:
        self._tc = toolchain
        self._logo = logo
        self._gpu_failed: set[str] = set()  # source codecs the GPU draft path failed on

    def _banner_logo(self, cv: dict[str, Any] | None) -> Path | None:
        return self._logo() if cv and cv.get("brand") and cv.get("logo", True) else None

    def _gpu_draft(self, codec: str) -> bool:
        """Previews only: decode, drop frames and shrink on the GPU (NVIDIA)."""
        if codec in self._gpu_failed or "cuda" not in self._tc.profile().hwaccels:
            return False
        return self._tc.has_filter("scale_cuda") and self._tc.has_filter("hwdownload")

    def render(
        self,
        clip: Clip,
        source_uri: str,
        info: MediaInfo,
        audio_stream: int | None,
        out_path: Path,
        on_progress: Callable[[float], None],
        draft: bool = False,
        sr: SuperSource | None = None,
    ) -> RenderOutcome:
        profile = self._tc.profile()
        encoders = list(profile.h264_encoders) or ["libx264"]
        codec = info.primary_video.codec
        # Previews try the GPU decode chain first; then (and for exports) the usual command
        tries = [(encoders[0], "gpu")] if draft and self._gpu_draft(codec) else []
        tries += [(e, "auto") for e in encoders]
        last: ToolchainError | None = None
        for enc, hw in tries:  # hardware first; fall back if the GPU path fails mid-render
            try:
                done = self._run(clip, source_uri, info, audio_stream, out_path, enc,
                                 on_progress, draft, hw, sr)  # fmt: skip
                return RenderOutcome(done, enc, clip.output_duration_s)
            except ToolchainError as e:
                log.warning("render with %s (decode %s) failed, trying the next way: %s",
                            enc, hw, e)  # fmt: skip
                if hw == "gpu":
                    self._gpu_failed.add(codec)
                last = e
        raise last or ToolchainError("no working H.264 encoder")

    def remux_audio(
        self,
        clip: Clip,
        source_uri: str,
        info: MediaInfo,
        audio_stream: int | None,
        video_from: Path,
        out_path: Path,
        on_progress: Callable[[float], None],
        draft: bool = True,
    ) -> RenderOutcome:
        """A preview whose picture is unchanged: copy its video, render only the sound."""
        tag = uuid.uuid4().hex[:8]
        part = out_path.with_name(f"{out_path.stem}.{tag}.part.mp4")
        sounds = out_path.with_name(f"{out_path.stem}.{tag}.sfx.wav")
        sfx_name = self._write_sfx(clip, sounds)
        cmd = self._audio_command(clip, source_uri, info, audio_stream, video_from, part,
                                  sfx_name, draft)  # fmt: skip
        try:
            run_with_progress(cmd, clip.output_duration_s, lambda f, _t: on_progress(f),
                              out_path.parent)  # fmt: skip
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink()
            raise
        finally:
            with contextlib.suppress(OSError):
                sounds.unlink()
        return RenderOutcome(_place(part, out_path), "copy", clip.output_duration_s)

    def _audio_command(self, clip: Clip, source_uri: str, info: MediaInfo,
                       audio_stream: int | None, video_from: Path, out: Path,
                       sfx_file: str | None, draft: bool) -> list[str]:  # fmt: skip
        cmd = [self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin"]
        plan = render_plan(clip, info.duration_s)
        segments = plan.segments
        for s in segments:
            cmd += ["-vn", "-ss", f"{s.start_s:.3f}", "-t", f"{s.duration_s:.3f}", "-i", source_uri]
        extra, sfx_in, music_in, voice_in, music, tracks = self._extra_inputs(
            cmd, clip, len(segments), sfx_file
        )
        cmd += ["-i", str(video_from)]
        video_in = extra
        parts = _audio_parts(clip, segments, audio_stream)
        n = len(segments)
        if plan.any:
            parts += join_filters(plan, video=False, audio=True)
        else:
            parts.append(f"{''.join(f'[a{i}]' for i in range(n))}concat=n={n}:v=0:a=1[ac]")
        parts += _speed_audio(clip)
        parts += _audio_mix(clip, sfx_in, music_in, music, voice_in, draft, tracks)
        return [*cmd, "-filter_complex", ";".join(parts),
                "-map", f"{video_in}:v:0", "-map", "[aout]", "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", "-f", "mp4", str(out)]  # fmt: skip

    @staticmethod
    def _extra_inputs(
        cmd: list[str], clip: Clip, first: int, sfx_file: str | None
    ) -> tuple[
        int,
        int | None,
        int | None,
        int | None,
        dict[str, Any] | None,
        list[tuple[int, dict[str, Any]]],
    ]:
        """Adds sfx, music, narration and imported audio inputs; returns (next index, sfx,
        music, voice, music effect, imported tracks)."""  # fmt: skip
        extra = first
        sfx_in = music_in = voice_in = None
        if sfx_file:
            cmd += ["-i", sfx_file]
            sfx_in, extra = extra, extra + 1
        music = next((e for e in clip.effects if e["type"] == "music"), None)
        if music and Path(music["path"]).is_file():
            off = max(0.0, music["offset_s"] + _user_mix(clip)["music_shift_s"])
            cmd += ["-ss", f"{off:.3f}", "-i", music["path"]]
            music_in, extra = extra, extra + 1
        voice = next((e for e in clip.effects if e["type"] == "voiceover"), None)
        if voice and Path(voice["path"]).is_file():
            cmd += ["-i", voice["path"]]
            voice_in, extra = extra, extra + 1
        tracks: list[tuple[int, dict[str, Any]]] = []
        for t in clip.audio_tracks[:12]:
            path = Path(str(t.get("path") or ""))
            if t.get("mute") or not path.is_file():
                continue
            cmd += ["-ss", f"{max(0.0, float(t.get('src_in_s') or 0.0)):.3f}", "-i", str(path)]
            tracks.append((extra, t))
            extra += 1
        return extra, sfx_in, music_in, voice_in, music, tracks

    def build_command(
        self,
        clip: Clip,
        source_uri: str,
        info: MediaInfo,
        audio_stream: int | None,
        out: Path,
        encoder: str,
        text_file: str | None = None,
        sfx_file: str | None = None,
        draft: bool = False,
        hw: str = "auto",
        cover_file: str | None = None,
        sr: SuperSource | None = None,
    ) -> list[str]:
        """text_file / sfx_file / cover_file: names relative to the directory ffmpeg runs in.
        hw: "auto" (FFmpeg picks the decoder) or "gpu" (previews: see _gpu_draft)."""
        v = info.primary_video
        if hw == "gpu":
            flags = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
        else:
            flags = ["-hwaccel", "auto"] if self._tc.profile().hwaccels else []
        cmd = [self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin"]
        plan = render_plan(clip, info.duration_s)
        segments = plan.segments
        for s in segments:
            cmd += [*flags, "-ss", f"{s.start_s:.3f}", "-t", f"{s.duration_s:.3f}", "-i",
                    source_uri]  # fmt: skip
        nxt, sfx_in, music_in, voice_in, music, tracks = self._extra_inputs(
            cmd, clip, len(segments), sfx_file
        )
        sp = split_of(clip)
        if sp:
            sa, sb = float(sp["start_s"]), float(sp["end_s"])
            cmd += ["-an", "-ss", f"{sa:.3f}", "-t", f"{sb - sa:.3f}", "-i", str(sp["path"])]
        stk = [] if draft else stickers_of(clip)  # the editor draws stickers live
        for st in stk:
            cmd += ["-loop", "1", "-t", f"{clip.output_duration_s + 1:.3f}", "-i", st["path"]]
        landscape = clip.aspect == AspectRatio.LANDSCAPE
        scr = {} if draft or landscape else screens_of(clip)  # the editor plays them itself
        cv = None if draft else cover_of(clip)
        media = cv is not None and cv["mode"] == "media"
        media_in = nxt + (1 if sp else 0) + len(stk)
        if media and cv:
            still = Path(str(cv["path"])).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
            loop = ["-loop", "1"] if still else ["-stream_loop", "-1"]  # a GIF plays on repeat
            cmd += [*loop, "-t", f"{clip.output_duration_s + 1:.3f}", "-i", str(cv["path"])]
        scr_in = media_in + (1 if media else 0)
        logo = self._banner_logo(cv)
        logo_in = scr_in if logo else None
        if logo:
            cmd += ["-i", str(logo)]
            scr_in += 1
        for slot in scr:
            cmd += ["-i", str(scr[slot]["path"])]
        picture_in = {i: f"{i}:{v.index}" for i in range(len(segments))}  # part -> its video
        if sr:
            first = scr_in + len(scr)
            for i, s in enumerate(segments):
                if hit := sr.find(s.start_s, s.end_s):
                    cmd += [*flags, "-ss", f"{max(0.0, s.start_s - hit[0]):.3f}",
                            "-t", f"{s.duration_s:.3f}", "-i", str(hit[2])]  # fmt: skip
                    picture_in[i] = f"{first}:v:0"
                    first += 1
        lead = len(segments) - len(clip.segments)
        sets = scenes.of(clip.segment_audio, len(clip.segments), lead)
        if landscape or len(sets) != len(segments):
            sets = []  # no part has a framing of its own
        stills: dict[int, dict[int, str]] = {}  # part -> layer -> the input that holds it
        at = sum(1 for c in cmd if c == "-i")
        for i, sc in enumerate(sets):
            for k, ly in enumerate(sc["layers"] if sc else []):
                if ly.get("hold_s") is not None:
                    cmd += ["-ss", f"{max(0.0, ly['hold_s']):.3f}", "-t", "0.5", "-i", source_uri]
                    stills.setdefault(i, {})[k] = f"{at}:{v.index}"
                    at += 1
        # Vertical/square crop a slice of the frame, so keep source detail until the crop
        short = min(v.display_width, v.display_height)  # only a 4K+ picture is ever shrunk
        height = round(v.display_height * min(1.0, MAX_SOURCE_HEIGHT / short)) // 2 * 2
        detail = _detail(v)
        if sr:
            height, detail = sr.height, sr.detail
        cap = _export(clip, draft)[1]
        capped = v.fps > cap + 0.5
        # With slow motion the cap waits until after the speed plan: capping first leaves
        # half the real frames in a 0.5x piece (each shown twice, choppy)
        post_fps = cap if capped and _speed_plan(clip) else None
        pre_fps = capped and post_fps is None
        prescaled = False
        if hw == "gpu":
            # Shrink on the GPU to what the preview needs, so only small frames reach the CPU
            g0 = _geo(clip, round(height * v.display_width / v.display_height), height, True)
            need = round(height * DRAFT_SCALE) if landscape else max(360, g0.video_h)
            height = min(height, need) // 2 * 2
            prescaled = landscape
            gpu_fps = f",fps={cap}" if pre_fps else ""
            chain = f"{gpu_fps},scale_cuda=-2:{height}:format=nv12,hwdownload,format=nv12"
        else:
            scale = (f",scale=-2:{height}:flags=lanczos"
                     if landscape or sr or height < v.display_height else "")  # fmt: skip
            chain = scale + (f",fps={cap}" if pre_fps else "")
        parts: list[str] = []
        if any(plan.joins):  # xfade needs both sides at one rate, format and time base
            rate = cap if pre_fps else v.fps
            chain += f",format=yuv420p,fps={rate:g},settb=AVTB"
        full = _geo(clip, round(height * v.display_width / v.display_height) // 2 * 2, height,
                    draft, detail)  # fmt: skip
        for i, a in enumerate(_audio_parts(clip, segments, audio_stream)):
            pic = f"w{i}" if sets else f"v{i}"
            parts += [f"[{picture_in[i]}]setpts=PTS-STARTPTS{chain},setsar=1[{pic}]", a]
            if sets and (sc := sets[i]):
                parts += scenes.chain(sc, pic, f"v{i}", f"z{i}_", full.out_w, full.video_h,
                                      stills.get(i, {}))  # fmt: skip
            elif sets:
                parts += scenes.plain(pic, f"v{i}", full.out_w, full.video_h)
        n = len(segments)
        if plan.any:
            parts += join_filters(plan, video=True, audio=True)
        else:
            joined = "".join(f"[v{i}][a{i}]" for i in range(n))
            parts.append(f"{joined}concat=n={n}:v=1:a=1[vc][ac]")
        frame_h = height
        frame_w = round(frame_h * v.display_width / v.display_height) // 2 * 2
        parts += (["[vc]format=yuv420p[vf]"] if sets else
                  self._frame_chain(clip, frame_w, frame_h, draft, prescaled, detail))  # fmt: skip
        g = _geo(clip, frame_w, frame_h, draft, detail)
        if sp and parts[-1].endswith("[vf]"):
            parts[-1] = parts[-1][: -len("[vf]")] + "[vsm]"
            parts += _split_chain(sp, nxt, g.out_w, g.video_h)
        if cv and parts[-1].endswith("[vf]"):
            # Exports only: the editor preview draws the banner live from the playing video
            parts[-1] = parts[-1][: -len("[vf]")] + "[vcv]"
            parts += banner_chain(
                cv, g.out_w, g.video_h, cover_file, self._tc.has_filter("gradients"),
                media_in if media else None,
            )
            if logo_in is not None:
                parts[-1] = parts[-1][: -len("[vf]")] + "[vlg]"
                parts += logo_chain(logo_in, g.out_w, g.video_h, float(cv["top"]))
        parts += _effects_chain(
            clip, g.out_w, g.video_h, text_file, g.bar_h, post_fps, stk, nxt + (1 if sp else 0),
            motion=not draft,  # the editor moves the preview itself (CSS transform)
        )
        tail = float(scr["end"].get("duration_s") or 0.0) if "end" in scr else 0.0
        parts += _audio_mix(clip, sfx_in, music_in, music, voice_in, draft, tracks, tail)
        if scr:
            parts = [p.replace("[vout]", "[vmain]").replace("[aout]", "[amain]") for p in parts]
            parts += _screens_join(
                scr, scr_in, g.out_w, g.out_h, min(v.fps, cap), clip.output_duration_s, tail
            )
        cmd += [
            "-filter_complex", ";".join(parts),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", encoder, *_encoder_args(encoder, draft, _out_scale(clip, draft, detail)),
            *([] if v.hdr else _BT709),
            "-c:a", "aac", "-b:a", "192k" if draft else "256k", "-ar", "48000",
            "-movflags", "+faststart",
            "-f", "mp4", str(out),
        ]  # fmt: skip
        return cmd

    @staticmethod
    def _frame_chain(clip: Clip, frame_w: int, frame_h: int, draft: bool = False,
                     prescaled: bool = False, detail: float = 1.0) -> list[str]:  # fmt: skip
        """[vc] (concatenated, source framing) -> [vout] in the clip's aspect and layout.
        prescaled: a landscape preview already shrunk on the GPU."""
        if clip.aspect == AspectRatio.LANDSCAPE:
            scale = _export(clip, draft)[0]
            if scale != 1.0 and not prescaled:  # half size for previews, 720p for the fast export
                w, h = round(frame_w * scale) // 2 * 2, round(frame_h * scale) // 2 * 2
                return [f"[vc]scale={w}:{h},format=yuv420p[vf]"]
            return ["[vc]format=yuv420p[vf]"]
        g = _geo(clip, frame_w, frame_h, draft, detail)
        out_w, out_h = g.out_w, g.video_h  # footage area; a caption bar is added later
        if layers := canvas_of(clip):
            return _canvas_chain(layers, out_w, out_h, frame_w, frame_h)
        if clip.layout == "fit":
            # Whole frame centred over a blurred, zoomed copy: nothing important cut off
            return [
                "[vc]split=2[bgi][fgi]",
                f"[bgi]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
                f"crop={out_w}:{out_h},gblur=sigma=24,eq=brightness=-0.08[bg]",
                f"[fgi]scale={out_w}:-2:flags=lanczos[fg]",
                "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[vf]",
            ]
        crop_w = min(frame_w, round(frame_h * out_w / out_h) // 2 * 2)
        keys = framed(clip.crop_path, framing_spans(clip)) or [CropKeyframe(0.0, 0.5, 0.5)]
        x = crop_x_expression(keys, frame_w, crop_w)
        upscale = out_h / frame_h
        sharpen = ",unsharp=5:5:0.5" if upscale > 1.3 else ""  # soften the cost of upscaling
        return [
            f"[vc]crop=w={crop_w}:h={frame_h}:x='{x}':y=0,"
            f"scale={out_w}:{out_h}:flags=lanczos{sharpen},setsar=1,format=yuv420p[vf]"
        ]

    def _run(
        self,
        clip: Clip,
        source_uri: str,
        info: MediaInfo,
        audio_stream: int | None,
        out_path: Path,
        encoder: str,
        on_progress: Callable[[float], None],
        draft: bool = False,
        hw: str = "auto",
        sr: SuperSource | None = None,
    ) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Unique temp names: two renders of one clip must never write the same file
        tag = uuid.uuid4().hex[:8]
        part = out_path.with_name(f"{out_path.stem}.{tag}.part.mp4")
        text = out_path.with_name(f"{out_path.stem}.{tag}.ass")
        text_name: str | None = None
        overlays = clip.overlays + _narration_captions(clip) + _dialogue_captions(clip)
        if overlays:
            if self._tc.has_filter("ass"):
                g = geometry(clip, 1920, 1080)
                text.write_text(
                    overlays_ass(overlays, g.out_w, g.out_h, g.bar_h, clip.caption_style),
                    encoding="utf-8",
                )
                text_name = text.name  # relative: avoids drive-letter escaping in filters
                if textlook.bundled([o.look for o in overlays]):  # fonts SPHURA ships
                    _copy_fonts(out_path.parent)
                    text_name += ":fontsdir=fonts"
            else:
                log.warning("this FFmpeg build has no libass; on-screen text is skipped")
        cover = out_path.with_name(f"{out_path.stem}.{tag}.cover.ass")
        cover_name: str | None = None
        cv = None if draft else cover_of(clip)
        if cv and cv.get("brand") and self._tc.has_filter("ass"):
            g = geometry(clip, 1920, 1080)
            name = "" if self._banner_logo(cv) else str(cv.get("name") or "")
            cover.write_text(
                cover_ass(g.out_w, g.video_h, float(cv["top"]), name,
                          str(cv.get("tag") or ""), bool(cv.get("live"))),
                encoding="utf-8",
            )  # fmt: skip
            cover_name = cover.name
        sounds = out_path.with_name(f"{out_path.stem}.{tag}.sfx.wav")
        sfx_name = self._write_sfx(clip, sounds)
        cmd = self.build_command(clip, source_uri, info, audio_stream, part, encoder, text_name,
                                 sfx_name, draft, hw, cover_name, sr)  # fmt: skip
        try:
            run_with_progress(
                cmd, clip.output_duration_s, lambda frac, _t: on_progress(frac), out_path.parent
            )
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink()
            raise
        finally:
            for tmp in (text, sounds, cover):
                with contextlib.suppress(OSError):
                    tmp.unlink()
        return _place(part, out_path)

    @staticmethod
    def _write_sfx(clip: Clip, sounds: Path) -> str | None:
        events = [
            {**e, "out_s": clip.to_output_time(e["t_s"])}
            for e in clip.effects
            if e["type"] == "sfx"
        ]
        events += sound_events(clip)[0]
        if not events:
            return None
        sfx.write_wav(sounds, sfx.mix_track(events, clip.output_duration_s))
        return sounds.name


def _audio_parts(clip: Clip, segments: list[Any], audio_stream: int | None) -> list[str]:
    """[a0]..[aN]: each part's game audio with short fades at the joins and its volume."""
    parts = []
    lead = len(segments) - len(clip.segments)  # the cold-open teaser comes first
    for i, s in enumerate(segments):
        fade_out = max(0.0, s.duration_s - 0.05)
        src = (
            f"[{i}:{audio_stream}]asetpts=PTS-STARTPTS,"
            if audio_stream is not None
            else f"anullsrc=r=48000:cl=stereo,atrim=duration={s.duration_s:.3f},"
        )
        tempo = _part_tempo(clip, i - lead, s.duration_s, audio_stream)
        # Short fades at every join stop clicks at the jump cuts
        parts.append(
            f"{src}aresample=48000,aformat=channel_layouts=stereo{tempo},"
            f"afade=t=in:d=0.03,afade=t=out:st={fade_out:.3f}:d=0.05"
            f"{_part_volume(clip, i - lead)}[a{i}]"
        )
    return parts


def _fast_tempo(k: float) -> str:
    """Sound sped up with the picture (same pitch), so it stays as long as the video."""
    if k <= 1.001:
        return ""
    steps = []
    while k > 2.0:
        steps.append("atempo=2")
        k /= 2.0
    steps.append(f"atempo={k:.4f}")
    return "," + ",".join(steps)


def _speed_audio(clip: Clip) -> list[str]:
    """[ac] -> [as] with the speed changes, matching _effects_chain's audio side."""
    pieces = _speed_plan(clip)
    if not pieces:
        return ["[ac]anull[as]"]
    n = len(pieces)
    labels = [f"x{i}" for i in range(n)]
    parts = [f"[ac]asplit={n}{''.join(f'[a{x}]' for x in labels)}"]
    for x, (a, b, k) in zip(labels, pieces, strict=True):
        rng = f"start={a:.3f}" + (f":end={b:.3f}" if b is not None else "")
        slow = (
            f",asetrate={round(48000 * k)},aresample=48000,lowpass=f=2500,volume=0.7"
            if k < 1
            else _fast_tempo(k)
        )
        parts.append(f"[a{x}]atrim={rng},asetpts=PTS-STARTPTS{slow}[{x}a]")
    parts.append(f"{''.join(f'[{x}a]' for x in labels)}concat=n={n}:v=0:a=1[as]")
    return parts


def _place(part: Path, out_path: Path) -> Path:
    """Move the finished render to its name. Windows refuses while the old file is open
    (playing in SPHURA or another app): wait a little, then save it under a new name."""
    for _ in range(10):
        try:
            part.replace(out_path)  # never leave a half-written file under the final name
            return out_path
        except PermissionError:
            time.sleep(0.5)
    fallback = out_path.with_name(f"{out_path.stem}.{part.stem.split('.')[-2]}.mp4")
    part.replace(fallback)
    log.warning("%s is in use; saved the new render as %s", out_path.name, fallback.name)
    return fallback


def _effects_chain(
    clip: Clip,
    out_w: int,
    out_h: int,
    text_file: str | None,
    bar_h: int = 0,
    post_fps: int | None = None,
    stickers: list[dict[str, Any]] | None = None,
    stk_first: int = 0,
    motion: bool = True,
) -> list[str]:
    """[vf][ac] -> [vout][as]. Grade, zooms/shake, flashes and RGB splits run on the
    pre-speed timeline; speed ramps come next; text goes on the final timeline."""
    fx = clip.effects
    chain = ""
    for e in fx:
        if e["type"] == "grade":
            chain += (
                f",eq=contrast={e['contrast']}:saturation={e['saturation']}:gamma={e['gamma']}"
                ",unsharp=5:5:0.25"
            )
            if e.get("tint") == "cool":
                chain += ",colorbalance=rs=-0.05:bs=0.07:rm=-0.03:bm=0.05"
    punches = [e for e in fx if e["type"] == "punch"]
    pushes = [e for e in fx if e["type"] == "push"]
    if punches or pushes:
        z = "+".join([_punch_term(e) for e in punches] + [_push_term(e) for e in pushes])
        shake = "+".join(_punch_env(e) for e in punches if e.get("shake")) or "0"
        amp = out_w * 0.022
        chain += (
            f",scale=w='trunc({out_w}*(1+{z})/2)*2':h='trunc({out_h}*(1+{z})/2)*2'"
            f":eval=frame:flags=bicubic,crop={out_w}:{out_h}"
            # Shake rides on the punch zoom, so it never reveals the frame edge
            f":x='clip((iw-ow)/2+{amp:.1f}*({shake})*sin(2*PI*13*t),0,iw-ow)'"
            f":y='clip((ih-oh)/2+{amp * 0.7:.1f}*({shake})*cos(2*PI*11*t),0,ih-oh)'"
        )
    for e in fx:
        a, b = e.get("t_s", 0.0) - e.get("dur_s", 0.0) / 2, e.get("t_s", 0.0) + e.get("dur_s", 0.0)
        if e["type"] == "flash":
            alpha = float(e.get("strength", 0.6))
            chain += f",drawbox=c=white@{alpha:g}:t=fill:enable='between(t,{a:.3f},{b:.3f})'"
        elif e["type"] == "rgb":
            sh = round(float(e.get("shift", 7)))
            chain += f",rgbashift=rh=-{sh}:bh={sh}:enable='between(t,{e['t_s']:.3f},{b:.3f})'"
        elif e["type"] == "glitch":
            sh = round(float(e.get("shift", 16)))
            win = f"enable='between(t,{a:.3f},{b:.3f})'"
            chain += (
                f",rgbashift=rh=-{sh}:bh={round(sh * 0.75)}:gv=4:{win}"
                f",noise=alls={round(float(e.get('noise', 28)))}:allf=t"
                f":{win}"
            )
        elif e["type"] == "pixel":
            # Datamosh-style smear: chunky blocks plus a colour split, for a few frames
            w = f"between(t,{a:.3f},{b:.3f})"
            blk = round(float(e.get("block", 36)))
            chain += (
                f",pixelize=width={blk}:height={blk}:enable='{w}'"
                f",rgbashift=rh=-12:bh=12:enable='{w}'"
            )
        elif e["type"] == "ghost":
            w = f"between(t,{e['start_s']:.3f},{e['end_s']:.3f})"
            chain += f",tmix=frames=4:weights='1 1 2 4':enable='{w}'"
        elif e["type"] == "vignette":
            ang = float(e.get("angle", 0.75))
            chain += (
                f",vignette=angle={ang:g}:enable='between(t,{e['start_s']:.3f},{e['end_s']:.3f})'"
            )
        elif e["type"] == "letterbox":
            bh = round(out_h * float(e.get("bar", 0.1)))
            w = f"between(t,{e['start_s']:.3f},{e['end_s']:.3f})"
            chain += (
                f",drawbox=x=0:y=0:w=iw:h={bh}:c=black:t=fill:enable='{w}'"
                f",drawbox=x=0:y=ih-{bh}:w=iw:h={bh}:c=black:t=fill:enable='{w}'"
            )
    # The colour grade (Colour tab) goes after the style's own grade, before the hits
    look = looks.filters(clip.publish.get("color"))
    parts = [f"[vf]null{''.join(',' + f for f in look)}{chain}[vp]"]

    pieces = _speed_plan(clip)
    if pieces:
        n = len(pieces)
        labels = [f"x{i}" for i in range(n)]
        parts.append(f"[vp]split={n}{''.join(f'[{x}]' for x in labels)}")
        parts.append(f"[ac]asplit={n}{''.join(f'[a{x}]' for x in labels)}")
        vo, ao = "", ""
        for x, (a, b, k) in zip(labels, pieces, strict=True):
            rng = f"start={a:.3f}" + (f":end={b:.3f}" if b is not None else "")
            parts.append(f"[{x}]trim={rng},setpts=(PTS-STARTPTS)/{k}[{x}v]")
            # Slowed game audio drops in pitch and gets muffled: the "time slows" feel
            slow = (
                f",asetrate={round(48000 * k)},aresample=48000,lowpass=f=2500,volume=0.7"
                if k < 1
                else _fast_tempo(k)
            )
            parts.append(f"[a{x}]atrim={rng},asetpts=PTS-STARTPTS{slow}[{x}a]")
            vo += f"[{x}v]"
            ao += f"[{x}a]"
        parts.append(f"{vo}concat=n={n}:v=1:a=0[vt]")
        parts.append(f"{ao}concat=n={n}:v=0:a=1[as]")
    else:
        parts += ["[vp]null[vt]", "[ac]anull[as]"]

    bar = f",pad={out_w}:{out_h + bar_h}:0:{bar_h}:color=white" if bar_h else ""
    text = f",ass={text_file}" if text_file else ""
    cap = f",fps={post_fps}" if post_fps else ""
    top = "[vt]"
    if motion and (mv := keyframes.filters(clip.publish.get("motion"), out_w, out_h)):
        parts.append(f"[vt]null{mv}[vkf]")  # keyframed zoom/pan/rotate, before text
        top = "[vkf]"
    if stickers:
        more, top = _sticker_chain(stickers, stk_first, top, out_w, out_h, bar_h)
        parts += more
    parts.append(f"{top}setsar=1{cap}{bar}{text},format=yuv420p[vout]")
    return parts


def _part_tempo(clip: Clip, i: int, dur: float, audio_stream: int | None) -> str:
    """The part's own audio speed: the sound speeds up or slows down on its own, then is
    padded or cut to the part's length so it stays in step with the picture."""
    f = _audio_speed(clip, i)
    if audio_stream is None or f == 1.0:
        return ""
    return f",atempo={f:g},apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}"


def _audio_speed(clip: Clip, i: int) -> float:
    if 0 <= i < len(clip.segment_audio):
        return float(clip.segment_audio[i].get("speed") or 1.0)
    return 1.0


def _part_volume(clip: Clip, i: int) -> str:
    """Volume set for one part in the editor; nothing when it's untouched."""
    if i < 0 or i >= len(clip.segment_audio):
        return ""
    a = clip.segment_audio[i]
    if a.get("mute"):
        return ",volume=0"
    db = float(a.get("gain_db") or 0.0)
    out = f",volume={10 ** (db / 20):.4f}" if abs(db) >= 0.05 else ""
    start, end = clip.segments[i].start_s, clip.segments[i].end_s
    f0 = _audio_speed(clip, i)
    if a.get("cut_a") is not None and float(a["cut_a"]) - start >= 0.03:  # sound trimmed: start
        out += f",volume=enable='lt(t,{(float(a['cut_a']) - start) / f0:.3f})':volume=0"
    if a.get("cut_b") is not None and end - float(a["cut_b"]) >= 0.03:  # ...and at the end
        out += f",volume=enable='gt(t,{(float(a['cut_b']) - start) / f0:.3f})':volume=0"
    for z in a.get("zones") or []:  # a stretch of the part with its own volume
        f = _audio_speed(clip, i)  # stretches follow the sound when its speed changes
        za, zb = (max(float(z["a"]), start) - start) / f, (min(float(z["b"]), end) - start) / f
        if zb - za >= 0.05:
            gain = 10 ** (float(z["db"]) / 20)
            out += f",volume=enable='between(t,{za:.3f},{zb:.3f})':volume={gain:.4f}"
    return out


def _speed_plan(clip: Clip) -> list[tuple[float, float | None, float]]:
    """Contiguous (start, end, factor) pieces covering the whole clip; [] when no speed
    changes. The last piece is open-ended."""
    changes = [(a, b, f) for a, b, f in clip.speed_pieces() if b - a > 0.04]
    if not changes:
        return []
    out: list[tuple[float, float | None, float]] = []
    cursor = 0.0
    for a, b, f in changes:
        a = max(a, cursor)
        if a - cursor > 0.04:
            out.append((cursor, a, 1.0))
        if b > a:
            out.append((a, b, f))
            cursor = b
    out.append((cursor, None, 1.0))
    return out


def _audio_mix(
    clip: Clip,
    sfx_in: int | None,
    music_in: int | None,
    music: dict[str, Any] | None,
    voice_in: int | None = None,
    draft: bool = False,
    audio_tracks: list[tuple[int, dict[str, Any]]] | None = None,
    tail: float = 0.0,
) -> list[str]:
    """[as] game audio (+ generated SFX, + music and imported tracks ducked under the game,
    + narration with everything else ducked under it) -> [aout]. Previews and exports both
    end in loudnorm at the Short's loudness target."""
    um = _user_mix(clip)
    game = clip.audio.game_gain * 10 ** (um["game_db"] / 20)
    enh = "".join(f"{f}," for f in enhance.filters(clip.publish.get("enhance")))
    duck = sfx.duck_expression(sound_events(clip)[1])
    dip = "" if duck == "1" else f",volume='{duck}':eval=frame"  # the game under a death/kill sound
    tracks = [
        t
        for _, t in (audio_tracks or [])
        if float(t.get("src_out_s", 0)) - float(t.get("src_in_s", 0)) >= 0.05
        and float(t.get("start_s", 0)) < clip.output_duration_s + tail
    ]
    ducked = any(t.get("duck", True) for t in tracks)
    duck_music = bool(music_in is not None and music is not None and music.get("duck", True))
    # The game track is the sidechain key for every ducked bed; each consumer needs its
    # own split, or ffmpeg rejects the graph as a label used twice.
    n_sc = int(duck_music) + int(ducked)
    pad = f",apad=whole_dur={clip.output_duration_s + tail:.3f}" if tail > 0 else ""
    if n_sc:
        keys = "".join(f"[gsc{i}]" for i in range(n_sc))
        parts = [f"[as]{enh}volume={game:.3f}{dip}{pad},asplit={1 + n_sc}[g0]{keys}"]
    else:
        parts = [f"[as]{enh}volume={game:.3f}{dip}{pad}[g0]"]
    mix = ["[g0]"]
    over: list[str] = []  # tracks the narrator doesn't push down
    if music_in is not None and music is not None:
        dur = clip.output_duration_s
        gain = 10 ** ((music["gain_db"] + um["music_db"]) / 20)
        env = _music_envelope(music, dur)
        parts.append(
            f"[{music_in}:a]aresample=48000,aformat=channel_layouts=stereo,apad,"
            f"atrim=duration={dur:.3f},volume='{gain:.4f}*{env}':eval=frame[mu]"
        )
        if duck_music:
            # Duck under the game: the music backs off whenever the game gets loud
            parts.append(
                "[mu][gsc0]sidechaincompress=threshold=0.04:ratio=6:attack=15:release=350[md]"
            )
        else:  # music-led edit: the game sits underneath instead
            parts.append("[mu]anull[md]")
        mix.append("[md]")
    # Imported tracks: each piece trimmed, faded, placed at its position on the Short.
    # Music-like ones duck under the game like the generated soundtrack; others don't.
    if tracks:
        duck_l: list[str] = []
        plain_l: list[str] = []
        for n, (idx, t) in enumerate(audio_tracks or []):
            start = max(0.0, float(t.get("start_s") or 0.0))
            a = max(0.0, float(t.get("src_in_s") or 0.0))
            b = max(a, float(t.get("src_out_s") or a))
            dur = min(b - a, clip.output_duration_s + tail - start)
            if dur <= 0.05:
                continue
            gain = 10 ** ((float(t.get("gain_db") or 0.0) + um["music_db"]) / 20)
            chain = (
                f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"atrim=duration={dur:.3f},asetpts=PTS-STARTPTS"
            )
            fi = min(max(float(t.get("fade_in_s") or 0.0), 0.0), dur)
            fo = min(max(float(t.get("fade_out_s") or 0.0), 0.0), dur)
            if fi > 0.01:
                chain += f",afade=t=in:st=0:d={fi:.3f}"
            if fo > 0.01:
                chain += f",afade=t=out:st={dur - fo:.3f}:d={fo:.3f}"
            chain += f",volume={gain:.4f}"
            ms = round(start * 1000)
            if ms > 0:
                chain += f",adelay={ms}|{ms}"
            label = f"[ta{n}]"
            parts.append(chain + label)
            if voice_in is not None and t.get("over"):
                over.append(label)
            else:
                (duck_l if t.get("duck", True) else plain_l).append(label)
        if duck_l:
            if len(duck_l) == 1:
                parts.append(f"{duck_l[0]}anull[impd]")
            else:
                parts.append(
                    f"{''.join(duck_l)}amix=inputs={len(duck_l)}:duration=longest:"
                    "normalize=0[impd]"
                )
            parts.append(
                f"[impd][gsc{int(duck_music)}]sidechaincompress=threshold=0.04:"
                "ratio=6:attack=15:release=350[impdd]"
            )
            mix.append("[impdd]")
        if plain_l:
            if len(plain_l) == 1:
                mix.append(plain_l[0])
            else:
                parts.append(
                    f"{''.join(plain_l)}amix=inputs={len(plain_l)}:duration=longest:"
                    "normalize=0[impp]"
                )
                mix.append("[impp]")
    if sfx_in is not None:
        parts.append(f"[{sfx_in}:a]aresample=48000,aformat=channel_layouts=stereo[fx]")
        mix.append("[fx]")
    end = clip.output_duration_s
    fade = (
        f"afade=t=out:st={end - END_FADE_S:.3f}:d={END_FADE_S},"
        if end > END_FADE_S * 4 and tail <= 0 else ""
    )  # fmt: skip
    # Previews are loudness-matched like exports, so what you hear is what gets published.
    # A scored film keeps its own quiet and loud: loudnorm would lift the silences
    level = clip.publish.get("level")
    even = (
        f"volume={float(level):.1f}dB,alimiter=limit=0.84:attack=3:release=60:level=disabled,"
        if isinstance(level, (int, float)) else
        f"loudnorm=I={enhance.lufs(clip.publish.get('enhance')):g}:TP=-1.5:LRA=11,"
    )  # fmt: skip
    finish = fade + even + "aresample=48000[aout]"
    if voice_in is not None:
        dur = clip.output_duration_s
        bed = (
            "[g0]anull[bed]"
            if len(mix) == 1
            else (f"{''.join(mix)}amix=inputs={len(mix)}:duration=first:normalize=0[bed]")
        )
        parts.append(bed)
        parts.append(
            f"[{voice_in}:a]aresample=48000,aformat=channel_layouts=stereo,apad,"
            f"atrim=duration={dur:.3f},volume={1.6 * 10 ** (um['voice_db'] / 20):g},"
            "asplit=2[vo][vsc]"
        )
        # The game and music back off while the narrator speaks
        parts.append("[bed][vsc]sidechaincompress=threshold=0.015:ratio=10:attack=20:"
                     "release=400:makeup=1[bd]")  # fmt: skip
        parts.append(f"[bd][vo]{''.join(over)}amix=inputs={2 + len(over)}:duration=first:"
                     f"normalize=0,{finish}")  # fmt: skip
    elif len(mix) == 1:
        parts.append(f"[g0]{finish}")
    else:
        parts.append(f"{''.join(mix)}amix=inputs={len(mix)}:duration=first:normalize=0,{finish}")
    return parts


def sound_events(clip: Clip) -> tuple[list[dict[str, Any]], list[tuple[float, float, float]]]:
    return render_sound_events(clip)


def _user_mix(clip: Clip) -> dict[str, float]:
    """The editor's mixer, on top of what the style planned (all 0 = as planned)."""
    m = clip.publish.get("mix") or {}
    out = {k: float(m.get(k) or 0.0) for k in ("game_db", "music_db", "voice_db", "music_shift_s")}
    for k in ("game", "music", "voice"):  # a muted track in the editor's track headers
        if m.get(f"{k}_off"):
            out[f"{k}_db"] = -90.0
    return out


def _dialogue_captions(clip: Clip) -> list[TextOverlay]:
    """The characters' lines, big enough for a phone, with the speaker's name."""
    subs = next((e for e in clip.effects if e["type"] == "subs"), None)
    if not subs:
        return []
    return [
        TextOverlay(
            (f"{ln['speaker']}|" if ln.get("speaker") else "") + str(ln["text"]),
            ln["start"], ln["end"], "sub", y=float(subs.get("y") or 0.755),
            words=tuple((str(w), float(a), float(b)) for w, a, b in ln.get("words") or []),
        )
        for ln in subs.get("lines", [])
        if ln["end"] > ln["start"]
    ]  # fmt: skip


BITE_Y, BITE_SIZE = 0.5, 1.7  # the editor (edBites) draws them the same way
BITE_WORDS, BITE_CHARS = 3, 15


def bites(text: str, start: float, end: float) -> list[tuple[str, float, float]]:
    """A spoken line in groups of up to three words, breaking at punctuation; each group gets
    its share of the line's time by length."""
    groups: list[list[str]] = [[]]
    for w in text.split():
        g = groups[-1]
        if g and (len(g) >= BITE_WORDS or len(" ".join([*g, w])) > BITE_CHARS
                  or g[-1][-1] in ".,!?:;"):  # fmt: skip
            groups.append([w])
        else:
            g.append(w)
    said = [" ".join(g) for g in groups if g]
    total = sum(len(s) + 1 for s in said) or 1
    out, t = [], start
    for s in said:
        t2 = t + (end - start) * (len(s) + 1) / total
        out.append((s, round(t, 2), round(t2, 2)))
        t = t2
    return out


def _narration_captions(clip: Clip) -> list[TextOverlay]:
    """Each spoken narration line as a subtitle, higher than the characters' captions."""
    voice = next((e for e in clip.effects if e["type"] == "voiceover"), None)
    if not voice or voice.get("captions") is False:
        return []
    y = 0.86 if clip.aspect == AspectRatio.LANDSCAPE else 0.62  # 16:9: subtitles at the bottom
    if clip.publish.get("narr_bites"):  # story Shorts: a few big words at a time
        return [
            TextOverlay(text, a, b, "narr", y=BITE_Y, size=BITE_SIZE)
            for ln in voice.get("lines", [])
            if not ln.get("dropped") and "start" in ln
            for text, a, b in bites(
                str(ln.get("caption") or ln.get("text")), float(ln["start"]), float(ln["end"])
            )
        ]
    return [
        TextOverlay(str(ln.get("caption") or ln.get("text")), ln["start"], ln["end"], "narr", y=y)
        for ln in voice.get("lines", [])
        if not ln.get("dropped") and "start" in ln
    ]


def _music_envelope(music: dict[str, Any], dur: float) -> str:
    """Silent through the teaser, fade in, dip out before the key hit, fade out at the end."""
    t0 = music.get("in_s", 0.0)
    env = f"clip((t-{t0:.3f})/0.25,0,1)*clip(({dur:.3f}-t)/1.2,0,1)"
    if music.get("dip"):
        a, b = music["dip"]
        env += f"*(1-clip((t-{a - 0.15:.3f})/0.15,0,1)*clip(({b:.3f}-t)/0.05,0,1))"
    for a, b in music.get("dialogue") or []:
        # Down to ~35% under dialogue, easing in before the line and out after it
        env += f"*(1-0.65*clip((t-{a - 0.25:.3f})/0.25,0,1)*clip(({b + 0.3:.3f}-t)/0.3,0,1))"
    return env


def _punch_env(e: dict[str, Any]) -> str:
    """0..1 bump: 60 ms ramp in, eased decay out."""
    t, d, up = float(e["t_s"]), float(e["dur_s"]), 0.06
    return (
        f"if(between(t,{t - up:.3f},{t:.3f}),(t-{t - up:.3f})/{up},"
        f"if(between(t,{t:.3f},{t + d:.3f}),pow(1-(t-{t:.3f})/{d:.3f},2),0))"
    )


def _punch_term(e: dict[str, Any]) -> str:
    return f"{float(e['zoom']) - 1:.3f}*{_punch_env(e)}"


def _push_term(e: dict[str, Any]) -> str:
    """Slow push-in over [start, end], released quickly afterwards."""
    a, b, z = float(e["start_s"]), float(e["end_s"]), float(e["zoom"])
    return (
        f"{z:.3f}*if(between(t,{a:.3f},{b:.3f}),(t-{a:.3f})/{max(b - a, 0.01):.3f},"
        f"if(between(t,{b:.3f},{b + 0.6:.3f}),1-(t-{b:.3f})/0.6,0))"
    )


def _copy_fonts(folder: Path) -> None:
    """The bundled fonts next to the render, for libass's fontsdir (a relative path, like
    the subtitle file, so no drive letter needs escaping in the filter graph)."""
    from sphura.infrastructure.media.ffmpeg.screens import FONTS

    fonts = folder / "fonts"
    fonts.mkdir(exist_ok=True)
    for f in FONTS.glob("*.ttf"):
        if not (fonts / f.name).is_file():
            (fonts / f.name).write_bytes(f.read_bytes())
