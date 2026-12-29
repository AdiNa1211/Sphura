from __future__ import annotations

import collections
import logging
import subprocess
import threading
from collections.abc import Iterator

from sphura.domain.errors import ToolchainError
from sphura.infrastructure.media.ffmpeg.process import POPEN_FLAGS
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain
from sphura.ports.media import FrameBatch

log = logging.getLogger(__name__)


class FFmpegFrameDecoder:
    """Streams small RGB frames over a pipe. Uses hardware decoding when FFmpeg has any."""

    def __init__(self, toolchain: FFmpegToolchain) -> None:
        self._tc = toolchain
        self._cuda_failed = False

    def iter_proxy_frames(
        self,
        uri: str,
        start_s: float,
        duration_s: float,
        fps: float,
        width: int,
        height: int,
        batch: int,
    ) -> Iterator[FrameBatch]:
        # NVIDIA: decode, drop frames and shrink on the GPU, so only tiny frames are
        # copied back. Falls back to the plain command if this FFmpeg/GPU can't.
        if "cuda" in self._tc.profile().hwaccels and not self._cuda_failed:
            got = False
            try:
                for b in self._run(self._cuda_cmd(uri, start_s, duration_s, fps, width, height),
                                   start_s, fps, width, height, batch):  # fmt: skip
                    got = True
                    yield b
                return
            except ToolchainError as e:
                if got:
                    raise
                self._cuda_failed = True
                log.info("GPU frame scaling unavailable, using the standard decode: %s", e)
        yield from self._run(self._cmd(uri, start_s, duration_s, fps, width, height),
                             start_s, fps, width, height, batch)  # fmt: skip

    def iter_crop_frames(
        self,
        uri: str,
        start_s: float,
        duration_s: float,
        fps: float,
        crop: tuple[float, float, float, float],
        width: int,
        height: int,
        batch: int,
    ) -> Iterator[FrameBatch]:
        """Frames of one region of the picture (crop: width, height, x, y as fractions of the
        frame), for things too thin to survive the whole-frame shrink."""
        cw, ch, cx, cy = crop
        hw = ["-hwaccel", "auto"] if self._tc.profile().hwaccels else []
        vf = (f"fps={fps},crop=iw*{cw}:ih*{ch}:iw*{cx}:ih*{cy},scale={width}:{height}:flags=area,"
              "format=rgb24")  # fmt: skip
        cmd = [
            self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", *hw,
            "-ss", f"{start_s:.3f}", "-t", f"{duration_s:.3f}", "-i", uri,
            "-map", "0:v:0", "-an", "-sn", "-vf", vf,
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ]  # fmt: skip
        yield from self._run(cmd, start_s, fps, width, height, batch)

    def iter_key_frames(
        self,
        uri: str,
        duration_s: float,
        fps: float,
        crop: tuple[float, float, float, float],
        width: int,
        height: int,
        batch: int,
    ) -> Iterator[FrameBatch]:
        """The whole recording from its keyframes only, on an even grid: exact to a few seconds,
        and as fast as the file can be read."""
        cw, ch, cx, cy = crop
        vf = (f"fps={fps}:round=down,crop=iw*{cw}:ih*{ch}:iw*{cx}:ih*{cy},"
              f"scale={width}:{height}:flags=area,format=rgb24")  # fmt: skip
        cmd = [
            self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-skip_frame", "nokey",
            "-t", f"{duration_s:.3f}", "-i", uri, "-map", "0:v:0", "-an", "-sn", "-vf", vf,
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ]  # fmt: skip
        yield from self._run(cmd, 0.0, fps, width, height, batch)

    def _cmd(self, uri: str, start_s: float, duration_s: float, fps: float, width: int,
             height: int) -> list[str]:  # fmt: skip
        hw = ["-hwaccel", "auto"] if self._tc.profile().hwaccels else []
        vf = (
            f"fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease"
            f":flags=area,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,format=rgb24"
        )
        return [
            self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", *hw,
            "-ss", f"{start_s:.3f}", "-t", f"{duration_s:.3f}", "-i", uri,
            "-map", "0:v:0", "-an", "-sn", "-vf", vf,
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ]  # fmt: skip

    def _cuda_cmd(self, uri: str, start_s: float, duration_s: float, fps: float, width: int,
                  height: int) -> list[str]:  # fmt: skip
        vf = (
            f"fps={fps},scale_cuda={width}:{height}:force_original_aspect_ratio=decrease,"
            f"hwdownload,format=nv12,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,format=rgb24"
        )
        return [
            self._tc.ffmpeg, "-hide_banner", "-v", "error", "-nostdin",
            "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
            "-ss", f"{start_s:.3f}", "-t", f"{duration_s:.3f}", "-i", uri,
            "-map", "0:v:0", "-an", "-sn", "-vf", vf,
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ]  # fmt: skip

    def _run(self, cmd: list[str], start_s: float, fps: float, width: int, height: int,
             batch: int) -> Iterator[FrameBatch]:  # fmt: skip
        frame_bytes = width * height * 3
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            bufsize=frame_bytes * batch,
            **POPEN_FLAGS,
        )
        err_tail: collections.deque[bytes] = collections.deque(maxlen=20)
        drain = threading.Thread(target=lambda: err_tail.extend(proc.stderr or ()), daemon=True)
        drain.start()

        index = 0
        try:
            assert proc.stdout is not None
            while True:
                buf = proc.stdout.read(frame_bytes * batch)
                n = len(buf) // frame_bytes
                if n:
                    ts = tuple(start_s + (index + i) / fps for i in range(n))
                    index += n
                    yield FrameBatch(ts, width, height, buf[: n * frame_bytes])
                if len(buf) < frame_bytes * batch:
                    break
            code = proc.wait()
        finally:
            if proc.poll() is None:  # consumer stopped early (cancel): don't leave ffmpeg running
                proc.kill()
                proc.wait()
            drain.join(timeout=5)
        if code != 0:
            tail = b"".join(err_tail).decode("utf-8", "replace").strip().splitlines()[-5:]
            raise ToolchainError(f"frame decode failed ({code}): {' | '.join(tail)}")
