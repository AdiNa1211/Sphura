"""Short check: the editorial-readiness report (P7) and the cover frame (P6) of a Short
that has been rendered. Everything is measured from the rendered file or read from what
the AI judge already stored; nothing here calls an AI model."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from sphura.application.clips import ClipService
from sphura.application.queries import QueryService
from sphura.domain.errors import NotFoundError
from sphura.domain.models import Clip
from sphura.infrastructure.media.ffmpeg.gray import GrayFrameSampler
from sphura.infrastructure.media.ffmpeg.measure import AUDIO_SR, FRAME_FPS, VideoMeter
from sphura.pipeline import assess, cover, footage
from sphura.pipeline.effects import _to_clip

log = logging.getLogger(__name__)
ACCENT_FX = ("cold_open", "punch", "flash", "rgb", "glitch", "sfx", "freeze")


class ShortCheckService:
    def __init__(
        self,
        clips: ClipService,
        queries: QueryService,
        meter: VideoMeter,
        gray: GrayFrameSampler,
        sample: Any,
    ) -> None:
        self._clips, self._queries = clips, queries
        self._meter, self._gray, self._sample = meter, gray, sample

    def assess(self, clip_id: str) -> dict[str, Any]:
        clip = self._clips.get(clip_id)
        path = self._clips.draft_file(clip)
        out: dict[str, Any] = {"note": assess.NOTE, "judge": self._judge(clip)}
        if not path.is_file():
            out.update(measured=False, checks=[], readiness="render a preview first")
            return out
        measures = self._measure(clip, str(path))
        cs = assess.checks(measures)
        out.update(measured=True, measures=measures, readiness=assess.readiness(cs),
                   checks=[c.to_dict() for c in cs])  # fmt: skip
        return out

    def _measure(self, clip: Clip, path: str) -> dict[str, Any]:
        # Three separate reads of the file: run them side by side
        with ThreadPoolExecutor(3) as pool:
            f_pcm = pool.submit(self._meter.audio, path)
            f_frames = pool.submit(self._meter.frames, path)
            f_loud = pool.submit(self._meter.loudness, path)
            pcm, frames = f_pcm.result(), f_frames.result()
        db = assess.levels_db(pcm, AUDIO_SR)
        f = frames.astype(np.float32)
        motion = np.abs(np.diff(f, axis=0)).mean(axis=(1, 2)).astype(np.float32)
        share, longest = assess.dead_air(db, motion)
        duration = len(pcm) / AUDIO_SR if len(pcm) else len(frames) / FRAME_FPS
        accents = [
            a for a in (assess.first_audio_accent(db), self._fx_accent(clip)) if a is not None
        ]
        try:
            lufs, peak = f_loud.result()
        except Exception:
            log.exception("could not measure loudness for %s", clip.id)
            lufs = peak = None
        canvas = clip.publish.get("canvas") or {}
        layers = canvas.get("layers") or []
        top = layers[0]["dst"] if canvas.get("on") and layers else None
        dead = footage.analyse(frames, FRAME_FPS, top[1] + top[3] if top else 1.0)
        sharp = sorted(cover.sharpness(fr) for fr in frames[:: max(1, len(frames) // 8)])
        return {
            "duration_s": round(duration, 1),
            "first_accent_s": min(accents) if accents else None,
            "dead_air_share": round(share, 3),
            "longest_dead_s": round(longest, 2),
            "loudness_lufs": lufs,
            "peak_db": peak,
            "sharpness": round(sharp[len(sharp) // 2], 1) if sharp else None,
            "text_share": round(assess.text_share(self._text_spans(clip), duration), 3),
            **dead,
        }

    @staticmethod
    def _fx_accent(clip: Clip) -> float | None:
        times = []
        for e in clip.effects:
            if e["type"] in ACCENT_FX:
                t = float(e.get("t_s", e.get("start_s", 0.0)))
                times.append(clip.to_output_time(t))
        return round(min(times), 2) if times else None

    @staticmethod
    def _text_spans(clip: Clip) -> list[tuple[float, float]]:
        spans = [(o.start_s, o.end_s) for o in clip.overlays]
        for e in clip.effects:
            if e["type"] in ("subs", "voiceover"):
                spans += [(float(ln["start"]), float(ln["end"])) for ln in e.get("lines", [])
                          if "start" in ln and "end" in ln and not ln.get("dropped")]  # fmt: skip
        return spans

    def _judge(self, clip: Clip) -> dict[str, Any] | None:
        if not clip.candidate_id:
            return None
        for c in self._queries.candidates(clip.project_id):
            if c.id == clip.candidate_id and c.judgement is not None:
                j = c.judgement
                return {
                    "quality": j.quality, "entertainment": j.entertainment,
                    "hook_strength": j.hook_strength, "payoff_strength": j.payoff_strength,
                    "context_needed": j.context_needed, "standalone": j.standalone,
                    "payoff_seen": j.payoff_seen, "confidence": j.confidence,
                }  # fmt: skip
        return None

    def cover(self, clip_id: str) -> bytes:
        """JPEG of the best frame at the Short's payoff (from the preview render)."""
        clip = self._clips.get(clip_id)
        path = self._clips.draft_file(clip)
        if not path.is_file():
            raise NotFoundError("render a preview first")
        payoff = self._payoff_out(clip)
        duration = clip.output_duration_s
        times = cover.candidate_times(payoff, duration)
        frames = self._gray.frames(str(path), times, 192, 108)
        best = times[cover.pick(frames, times, payoff)]
        return self._sample(str(path), [best])[0]  # type: ignore[no-any-return]

    def _payoff_out(self, clip: Clip) -> float:
        """The finished video's time of the payoff: the judged one, else the strongest accent."""
        for c in self._queries.candidates(clip.project_id):
            if c.id == clip.candidate_id:
                src = c.judgement.payoff_s if c.judgement and c.judgement.payoff_s else c.peak_s
                lead = sum(
                    e["end_s"] - e["start_s"] for e in clip.effects if e["type"] == "cold_open"
                )
                return float(clip.to_output_time(lead + _to_clip(clip, src)))
        return clip.output_duration_s * 0.6
