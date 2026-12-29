"""AI super-resolution on this PC's GPU: finds a Python with PyTorch (the one the natural
voices installed, or its own), keeps the model files, and runs superres_worker.py."""

from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import logging
import queue
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sphura.domain.errors import SphuraError
from sphura.infrastructure.ai.qwen_voice import TORCH, TORCH_INDEX, QwenVoice
from sphura.infrastructure.media.ffmpeg.process import POPEN_FLAGS
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain

log = logging.getLogger(__name__)

WORKER = Path(__file__).with_name("superres_worker.py")
VERSION = 1  # bump when the picture the worker makes changes, so cached parts are made again
MIN_VRAM_GB = 3.5
STALL_S = 240.0  # no sign of life from the worker for this long: it is stuck
BASE = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/"
WEIGHTS = {  # Real-ESRGAN, BSD-3-Clause, 4.9 MB each
    "realesr-general-x4v3.pth": "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292",
    "realesr-general-wdn-x4v3.pth": (
        "1641f8c4464b9f097c9fdda5589273713f67cf59f3d909e0bd688f0cee269dca"
    ),
}
Poll = Callable[[float | None, str], None]  # (share done or None, what is happening)


class SuperResError(SphuraError):
    pass


class SuperResEngine:
    def __init__(self, models: Path, root: Path, voice: QwenVoice, tc: FFmpegToolchain) -> None:
        self._models = models
        self._voice = voice
        self._own = QwenVoice(root, voice._music)  # same uv and downloads, its own folder
        self._tc = tc
        self._gate = threading.Lock()  # one upscale at a time: they would fight over the GPU
        self._gpu: tuple[str, float] | None = None
        self._gpu_at = -1e9
        self.setup: dict[str, Any] = {"running": False, "step": "", "error": None}
        self._setup_lock = threading.Lock()

    # --- what this PC can do ------------------------------------------------------------

    def gpu(self) -> tuple[str, float] | None:
        """(name, GB of memory) of the NVIDIA card, or None."""
        if self._gpu is None and time.monotonic() - self._gpu_at > 60:
            self._gpu_at = time.monotonic()
            with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError, IndexError):
                got = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,memory.total",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=10, check=True, **POPEN_FLAGS,
                ).stdout.splitlines()  # fmt: skip
                name, mb = got[0].rsplit(",", 1)
                self._gpu = (name.replace("NVIDIA", "").replace("GeForce", "").strip(),
                             round(float(mb) / 1024, 1))  # fmt: skip
        return self._gpu

    def python(self) -> Path | None:
        for v in (self._own, self._voice):
            libs = [v._venv / "Lib/site-packages/torch",
                    *v._venv.glob("lib/python*/site-packages/torch")]  # fmt: skip
            if v._py.is_file() and any(p.is_dir() for p in libs):
                return v._py
        return None

    def status(self) -> dict[str, Any]:
        gpu, why = self.gpu(), ""
        if gpu is None:
            why = "Super Resolution needs an NVIDIA GPU; none was found on this PC."
        elif gpu[1] < MIN_VRAM_GB:
            why = f"Super Resolution needs at least 4 GB of GPU memory; {gpu[0]} has {gpu[1]:g} GB."
        ok = not why
        return {
            "supported": ok, "why": why, "ready": ok and self.python() is not None,
            "gpu": gpu[0] if gpu else "", "vram_gb": gpu[1] if gpu else 0, "setup": self.setup,
        }  # fmt: skip

    # --- install ------------------------------------------------------------------------

    def install(self) -> dict[str, Any]:
        with self._setup_lock:
            if self.setup["running"]:
                return self.setup
            self.setup = {"running": True, "step": "starting", "error": None}
        threading.Thread(target=self._install, daemon=True, name="superres-install").start()
        return self.setup

    def _install(self) -> None:
        own = self._own
        own.setup = self.setup  # its steps show as ours
        try:
            self.weights()
            if self.python() is None:
                own.root.mkdir(parents=True, exist_ok=True)
                uv = own._uv()
                if not own._py.is_file():
                    own._run([uv, "venv", "--python", "3.12", str(own._venv)],
                             "creating its Python")  # fmt: skip
                pip = [uv, "pip", "install", "--python", str(own._py)]
                own._run([*pip, TORCH[0], "--index-url", TORCH_INDEX],
                         "installing PyTorch for your GPU (about 3 GB)")  # fmt: skip
                own._run([*pip, "numpy"], "finishing")
            self.setup["step"] = "done"
        except Exception as e:
            self.setup["error"] = f"couldn't set up Super Resolution: {e}"
        finally:
            self.setup["running"] = False

    def weights(self) -> list[str]:
        out = []
        for name, sha in WEIGHTS.items():
            f = self._models / name
            if not f.is_file():
                self.setup["step"] = "downloading the model (10 MB)"
                self._models.mkdir(parents=True, exist_ok=True)
                try:
                    with urllib.request.urlopen(BASE + name, timeout=60) as r:
                        data = r.read()
                except OSError as e:
                    raise SuperResError(
                        "couldn't download the Super Resolution model: check your internet"
                    ) from e
                if hashlib.sha256(data).hexdigest() != sha:
                    raise SuperResError("the Super Resolution model download was damaged; retry")
                part = f.with_suffix(".part")
                part.write_bytes(data)
                part.replace(f)
            out.append(str(f))
        return out

    # --- upscale ------------------------------------------------------------------------

    def encoders(self, w: int, h: int, web: bool) -> list[list[str]]:
        """Near-lossless settings for the in-between file, best first. web: a browser plays it."""
        p = self._tc.profile()
        gop = ["-g", "30", "-bf", "0"]
        out = []
        if not web and "hevc_nvenc" in p.hevc_encoders:
            out.append(["-c:v", "hevc_nvenc", "-preset", "p4", "-rc", "constqp", "-qp", "14", *gop])
        if max(w, h) <= 4096:
            if "h264_nvenc" in p.h264_encoders:
                out.append(["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "constqp", "-qp", "14",
                            *gop])  # fmt: skip
            if "libx264" in p.h264_encoders:
                out.append(["-c:v", "libx264", "-preset", "veryfast", "-crf", "12", *gop])
        if not web and "libx265" in p.hevc_encoders:
            out.append(["-c:v", "libx265", "-preset", "ultrafast", "-crf", "12"])
        return out

    @contextlib.contextmanager
    def turn(self, poll: Poll) -> Any:
        """Holds the GPU for one upscale; `poll` runs (and may cancel) while waiting."""
        while not self._gate.acquire(timeout=1.0):
            poll(None, "waiting for another upscale to finish")
        try:
            yield
        finally:
            self._gate.release()

    def run(
        self, job: dict[str, Any], poll: Poll, finished: Callable[[int], None] = lambda _: None
    ) -> dict[str, Any]:
        """Upscales job["parts"]; `finished` hears of each file as soon as it is complete.
        Exceptions from `poll` (a cancel) stop the worker."""
        py = self.python()
        if py is None:
            raise SuperResError("Super Resolution isn't set up yet: open Style, Super Resolution")
        size = (job["out_w"], job["out_h"])
        encoders = self.encoders(*size, web=bool(job["parts"][0].get("before")))
        if not encoders:
            raise SuperResError(f"no video encoder on this PC can store {size[0]}x{size[1]}")
        full = {**job, "ffmpeg": self._tc.ffmpeg, "weights": self.weights(),
                "hwaccel": ["-hwaccel", "auto"] if self._tc.profile().hwaccels else []}  # fmt: skip
        for i, enc in enumerate(encoders):
            try:
                return self._once(py, {**full, "encoder": enc}, poll, finished)
            except SuperResError as e:
                if "encoder" not in str(e) or i == len(encoders) - 1:
                    raise
                log.warning("super resolution with %s failed, trying the next: %s", enc[1], e)
        raise AssertionError("unreachable")

    def _once(
        self, py: Path, job: dict[str, Any], poll: Poll, finished: Callable[[int], None]
    ) -> dict[str, Any]:
        first = Path(job["parts"][0]["out"])
        spec, elog = first.with_suffix(".job.json"), first.with_suffix(".log")
        elog.unlink(missing_ok=True)
        spec.write_text(json.dumps({**job, "log": str(elog)}), encoding="utf-8")
        ready = 0
        # -P: the worker's folder must not shadow Python's own modules (it has an http.py)
        proc = subprocess.Popen(
            [str(py), "-P", str(WORKER), str(spec)], stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
            errors="replace", **POPEN_FLAGS,
        )  # fmt: skip
        tail: collections.deque[str] = collections.deque(maxlen=20)
        lines: queue.Queue[str | None] = queue.Queue()

        def read() -> None:
            for line in proc.stdout or ():
                lines.put(line)
            lines.put(None)

        for t in (read, lambda: tail.extend(proc.stderr or ())):
            threading.Thread(target=t, daemon=True).start()
        result: dict[str, Any] = {}
        error, more, share, heard = "", "", None, time.monotonic()
        try:
            while True:
                try:
                    line = lines.get(timeout=1.0)
                except queue.Empty:
                    poll(share, "")
                    if time.monotonic() - heard > STALL_S:
                        raise SuperResError("the GPU stopped responding while upscaling") from None
                    continue
                if line is None:
                    break
                heard = time.monotonic()
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "info" in msg:
                    log.info("super resolution: %s", msg["info"])
                elif "error" in msg:
                    error = str(msg["error"])
                elif "part" in msg:
                    ready = msg["part"] + 1
                    finished(msg["part"])
                elif msg.get("ok"):
                    result = msg
                elif "done" in msg:
                    share = msg["done"] / max(1, msg["total"])
                    poll(share, "")
            proc.wait(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            spec.unlink(missing_ok=True)
            if not result:
                with contextlib.suppress(OSError):
                    more = elog.read_text(encoding="utf-8", errors="replace").strip()[-300:]
                left = [p.get(k) for p in job["parts"][ready:] for k in ("out", "before")]
                for f in (elog, *(Path(x) for x in left if x)):
                    with contextlib.suppress(OSError):
                        f.unlink()
        if not result:
            log.warning("super resolution failed: %s | %s | %s", error, more, "".join(tail)[-800:])
            raise SuperResError(error or "the upscaler stopped unexpectedly (see SPHURA's log)")
        with contextlib.suppress(OSError):
            elog.unlink()
        return result
