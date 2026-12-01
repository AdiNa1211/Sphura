"""Runs the voice benchmark: every scene through every chosen engine, timed and measured
(loudness, clipping, speaker consistency, names heard back). Naturalness is the user's
rating while listening; SPHURA doesn't pretend to measure it."""

from __future__ import annotations

import itertools
import json
import logging
import threading
import time
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from sphura.application.voice_intel import VoiceIntelService
from sphura.application.voice_qa import VoiceQAService, read_wav
from sphura.application.voiceover import VoiceoverService
from sphura.domain.errors import NotFoundError, SphuraError
from sphura.infrastructure.ai.voice import VOICES
from sphura.pipeline import voice_audio as VA
from sphura.pipeline import voice_bench as B
from sphura.pipeline import voice_intel as V

log = logging.getLogger(__name__)

ENGINES = {
    "kokoro": {"label": "Kokoro (fast)", "voice": "en_michael", "engine": "kokoro"},
    "qwen_clone": {"label": "Qwen3-TTS Base clone (SPHURA default)", "voice": "qwen_story",
                   "engine": "qwen"},
    "qwen_design": {"label": "Qwen3-TTS VoiceDesign (direct)", "voice": "qwen_story",
                    "engine": "qwen"},
}  # fmt: skip


class VoiceBenchService:
    def __init__(self, voiceover: VoiceoverService, intel: VoiceIntelService, qa: VoiceQAService,
                 engines: dict[str, Any], root: Path) -> None:  # fmt: skip
        self._vo = voiceover
        self._intel = intel
        self._qa = qa
        self._engines = engines  # "kokoro" / "qwen" engine objects
        self._root = root
        self._run: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def available(self) -> dict[str, Any]:
        return {k: {**v, "ready": bool(self._engines[v["engine"]].ready())}
                for k, v in ENGINES.items()}  # fmt: skip

    def runs(self) -> list[dict[str, Any]]:
        out = []
        for f in sorted(self._root.glob("*/results.json"), reverse=True)[:10]:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        live = self._run
        if live and live["status"] == "running" and not any(r["id"] == live["id"] for r in out):
            out.insert(0, live)
        return sorted(out, key=lambda r: r["started_at"], reverse=True)

    def start(self, engines: list[str], kind: str = "bench") -> dict[str, Any]:
        ready = self.available()
        if kind == "stress":  # Qwen's two ways of speaking, side by side
            engines = [e for e in STRESS_ENGINES if ready[e]["ready"]]
            if not engines:
                raise SphuraError("Install the natural (Qwen) voice first")
        engines = [e for e in engines if e in ENGINES]
        missing = [ENGINES[e]["label"] for e in engines if not ready[e]["ready"]]
        if not engines:
            raise SphuraError("Pick at least one engine")
        if missing:
            raise SphuraError(f"Not installed: {', '.join(missing)}")
        with self._lock:
            if self._run and self._run["status"] == "running":
                return self._run
            rid = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
            now = datetime.now(UTC).isoformat()
            self._run = {"id": rid, "status": "running", "started_at": now, "engines": engines,
                         "step": "Starting", "progress": 0.0, "samples": [], "summary": {},
                         "notes": B.NOTES, "error": None, "kind": kind}  # fmt: skip
        work = self._stress if kind == "stress" else self._work
        threading.Thread(target=work, args=(self._run,), daemon=True, name="voice-bench").start()
        return self._run

    def _work(self, run: dict[str, Any]) -> None:
        folder = self._root / run["id"]
        folder.mkdir(parents=True, exist_ok=True)
        try:
            total = len(run["engines"]) * len(B.SCENES)
            done = 0
            for eng in run["engines"]:
                for sc, out, secs in self._generate(eng, folder, run):
                    done += 1
                    run.update(
                        progress=round(done / total, 3),
                        step=f"{ENGINES[eng]['label']}: {sc['kind']}",
                    )
                    run["samples"].append(self._measure(eng, sc, out, secs, run["id"]))
            run["summary"] = summarise(run["samples"])
            run.update(status="done", step="Done", progress=1.0)
        except Exception as e:
            log.exception("voice benchmark failed")
            run.update(status="failed", error=str(e) or type(e).__name__)
        finally:
            run["finished_at"] = datetime.now(UTC).isoformat()
            (folder / "results.json").write_text(json.dumps(run, default=_plain), encoding="utf-8")

    def _generate(
        self,
        eng: str,
        folder: Path,
        run: dict[str, Any],
        scenes: list[dict[str, Any]] | None = None,
        fresh: bool = False,
    ) -> Any:
        """(scene, wav, seconds) per scene. fresh: a new take per scene, so repeats of one
        line are generated again instead of coming from the cache."""
        cfg = ENGINES[eng]
        voice = cfg["voice"]
        scenes = scenes or B.SCENES
        if eng == "qwen_design":  # the design model says the lines itself, one batch per mood
            qwen = self._engines["qwen"]
            p = self._intel.personality_for(voice)
            groups: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
            for sc in scenes:
                pl = self._vo.plan(sc["text"], voice, sc["game"], None, {"take": run["id"]})
                groups.setdefault(V.design_for(p, pl["mood"])[0], []).append((sc, pl))
            for instruct, items in groups.items():
                outs = [folder / f"{eng}_{sc['id']}.wav" for sc, _ in items]
                t = time.perf_counter()
                qwen.design_many([pl["tts"] for _, pl in items], outs, instruct)
                each = (time.perf_counter() - t) / len(items)  # includes loading the model
                for (sc, _), out in zip(items, outs, strict=True):
                    yield sc, out, each
            return
        for sc in scenes:
            out = folder / f"{eng}_{sc['id']}.wav"
            t = time.perf_counter()
            take = f"{run['id']}-{sc['id']}" if fresh else run["id"]
            path = self._vo.cached(sc["text"], voice, sc["game"], None, {"take": take})
            secs = time.perf_counter() - t
            out.write_bytes(path.read_bytes())
            yield sc, out, secs

    def _measure(
        self, eng: str, sc: dict[str, Any], out: Path, secs: float, rid: str
    ) -> dict[str, Any]:
        a, sr = read_wav(out)
        m = VA.measure(a, sr)
        voice = ENGINES[eng]["voice"]
        said = " ".join(t for t, _ in V.parse_chunks(sc["text"]))
        names = (
            self._qa._names(a, sr, said, sc["game"], voice) if VOICES[voice][3] == "en" else None
        )
        emb = self._qa._embed(a, sr)
        return {"engine": eng, "scene": sc["id"], "kind": sc["kind"], "game": sc["game"],
                "file": out.name, "latency_s": round(secs, 2), "audio_s": m["seconds"],
                "rtf": round(secs / max(m["seconds"], 0.01), 2), "lufs": m["lufs"],
                "peak_db": m["peak_db"], "clipping": any("clipping" in x for x in m["artifacts"]),
                "artifacts": m["artifacts"], "pitch_hz": m["pitch_hz"], "rate_sps": m["rate_sps"],
                "names": names, "embedding": emb, "rating": None}  # fmt: skip

    # ---------- stress test ----------

    def _stress(self, run: dict[str, Any]) -> None:
        folder = self._root / run["id"]
        folder.mkdir(parents=True, exist_ok=True)
        items = B.stress_items()
        try:
            total, done = len(run["engines"]) * len(items), 0
            for eng in run["engines"]:
                for it, out, secs in self._generate(eng, folder, run, items, fresh=True):
                    done += 1
                    run.update(progress=round(done / total, 3),
                               step=f"{ENGINES[eng]['label']}: {it['kind']}")  # fmt: skip
                    smp = self._measure(eng, it, out, secs, run["id"])
                    smp.update(test=it["test"], take=it["take"], idx=it["idx"], text=it["text"],
                               **self._heard(out, it["text"]))  # fmt: skip
                    run["samples"].append(smp)
                for take in ("A", "B"):  # the script as a viewer hears it: lines joined
                    parts = sorted((x for x in run["samples"] if x["engine"] == eng
                                    and x["test"] == "script" and x["take"] == take),
                                   key=lambda x: x["idx"])  # fmt: skip
                    if parts:
                        _join(
                            [folder / x["file"] for x in parts], folder / f"{eng}_script_{take}.wav"
                        )
            run["stress"] = stress_summary(run["samples"], run["engines"])
            run.update(status="done", step="Done", progress=1.0)
        except Exception as e:
            log.exception("voice stress test failed")
            run.update(status="failed", error=str(e) or type(e).__name__)
        finally:
            run["finished_at"] = datetime.now(UTC).isoformat()
            (folder / "results.json").write_text(json.dumps(run, default=_plain), encoding="utf-8")

    def _heard(self, out: Path, text: str) -> dict[str, Any]:
        """Word accuracy: the whole clip transcribed and compared with the script."""
        asr = getattr(self._qa, "_asr", None)
        if asr is None:
            return {"wer": None}
        a, sr = read_wav(out)
        try:
            with self._qa._lock:
                segs = asr.transcribe(VA.resample(a, sr, 16000), 16000, "en", 0.0, lambda f: None)
        except Exception as e:
            log.warning("stress test: recognition failed: %s", e)
            return {"wer": None}
        names = {w for t in self._intel.terms("gow") for f in V._forms(V.Term.from_dict(t))
                 for w in B._words(f)}  # fmt: skip
        said = " ".join(t for t, _ in V.parse_chunks(text))
        return {**B.word_diff(said, [s.text for s in segs], names),
                "heard": " ".join(s.text.strip() for s in segs)}  # fmt: skip

    def rate(self, run_id: str, file: str, score: int | None) -> dict[str, Any]:
        """1-5 stars; None (or 0) clears the rating."""
        path = self._root / run_id / "results.json"
        if not path.is_file():
            raise NotFoundError("benchmark run not found")
        run = json.loads(path.read_text(encoding="utf-8"))
        for s in run["samples"]:
            if s["file"] == file:
                s["rating"] = max(1, min(5, int(score))) if score else None
        run["summary"] = summarise(run["samples"])
        path.write_text(json.dumps(run), encoding="utf-8")
        return dict(run)

    def audio(self, run_id: str, file: str) -> Path:
        p = (self._root / run_id / file).resolve()
        if p.parent != (self._root / run_id).resolve() or not p.is_file():
            raise NotFoundError("no such sample")
        return p


def summarise(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Per engine: speed, names heard right, loudness spread, clipping, speaker consistency
    across its scenes, and the user's average rating."""
    out: dict[str, Any] = {}
    for eng in dict.fromkeys(s["engine"] for s in samples):
        ss = [s for s in samples if s["engine"] == eng]
        names = [n for s in ss for n in (s["names"] or [])]
        embs = [np.asarray(s["embedding"]) for s in ss if s.get("embedding") is not None]
        sims = [
            VA.cosine(embs[i], embs[j]) for i in range(len(embs)) for j in range(i + 1, len(embs))
        ]
        loud = [s["lufs"] for s in ss if s["lufs"] > -60]
        ratings = [s["rating"] for s in ss if s.get("rating")]
        out[eng] = {
            "samples": len(ss),
            "latency_s": round(float(np.mean([s["latency_s"] for s in ss])), 2),
            "rtf": round(float(np.mean([s["rtf"] for s in ss])), 2),
            "names_ok": round(sum(n["status"] == "ok" for n in names) / len(names), 2)
            if names
            else None,
            "names_checked": len(names),
            "consistency": round(float(np.mean(sims)), 3) if sims else None,
            "loudness_spread_lu": round(max(loud) - min(loud), 2) if len(loud) > 1 else None,
            "clipping": sum(bool(s["clipping"]) for s in ss),
            "rating": round(float(np.mean(ratings)), 2) if ratings else None,
            "rated": len(ratings),
        }
    return out


STRESS_ENGINES = ("qwen_design", "qwen_clone")


def _sims(embs: list[Any]) -> list[float]:
    e = [np.asarray(x) for x in embs if x is not None]
    return [VA.cosine(e[i], e[j]) for i in range(len(e)) for j in range(i + 1, len(e))]


def _sorted(ss: list[dict[str, Any]], test: str, take: str = "A") -> list[dict[str, Any]]:
    return sorted(
        (s for s in ss if s["test"] == test and s["take"] == take), key=lambda s: s["idx"]
    )


def _pair(x: dict[str, Any], y: dict[str, Any]) -> float | None:
    v = _sims([x["embedding"], y["embedding"]])
    return v[0] if v else None


def stress_summary(samples: list[dict[str, Any]], engines: list[str]) -> dict[str, Any]:
    """Per engine and test: the numbers that show where it breaks, plus its worst clip."""
    out: dict[str, Any] = {}
    for eng in engines:
        ss = [s for s in samples if s["engine"] == eng]
        r: dict[str, Any] = {}
        if rep := _sorted(ss, "repeat"):
            sims, lu, sec = (
                _sims([s["embedding"] for s in rep]),
                [s["lufs"] for s in rep],
                [s["audio_s"] for s in rep],
            )
            r["repeat"] = {
                "same_voice_min": _r(min(sims)) if sims else None,
                "same_voice_avg": _r(np.mean(sims)) if sims else None,
                "loudness_spread_lu": _r(max(lu) - min(lu)),
                "length_spread_s": _r(max(sec) - min(sec)),
            }
        a, b = _sorted(ss, "script", "A"), _sorted(ss, "script", "B")
        if a:
            joins = [(v, k) for k, (x, y) in enumerate(itertools.pairwise(a))
                     if (v := _pair(x, y)) is not None]  # fmt: skip
            jumps = [abs(x["lufs"] - y["lufs"]) for x, y in itertools.pairwise(a)]
            worst = min(joins)[1] if joins else None
            r["script"] = {
                "line_to_line_min": _r(min(joins)[0]) if joins else None,
                "line_to_line_avg": _r(np.mean([v for v, _ in joins])) if joins else None,
                "loudness_jump_max_lu": _r(max(jumps)) if jumps else None,
                "worst": [a[worst]["file"], a[worst + 1]["file"]] if worst is not None else None,
                "joined": f"{eng}_script_A.wav",
            }
        if a and b:
            pair = [v for x, y in zip(a, b, strict=False) if (v := _pair(x, y)) is not None]
            r["takes"] = {
                "same_voice_avg": _r(np.mean(pair)) if pair else None,
                "same_voice_min": _r(min(pair)) if pair else None,
                "joined": f"{eng}_script_B.wav",
            }
        if wer := [s for s in ss if s.get("wer") is not None]:
            bad = max(wer, key=lambda s: s["wer"])
            r["words"] = {
                "wer_avg": _r(np.mean([s["wer"] for s in wer])),
                "clips_with_errors": sum(s["wer"] > 0 for s in wer),
                "clips": len(wer),
                "repeated_words": sum(bool(s.get("repeats")) for s in wer),
                "worst": bad["file"],
                "worst_wer": bad["wer"],
                "worst_missing": bad.get("missing"),
                "worst_extra": bad.get("extra"),
            }
        if nm := [n for s in _sorted(ss, "names") for n in (s.get("names") or [])]:
            per: dict[str, set[str]] = {}
            for n in nm:
                per.setdefault(n.get("term") or "?", set()).add(n["status"])
            r["names"] = {
                "heard_right": _r(sum(n["status"] == "ok" for n in nm) / len(nm)),
                "inconsistent": sorted(k for k, v in per.items() if len(v) > 1),
            }
        if lg := _sorted(ss, "long"):
            s = lg[0]
            r["long"] = {"wer": s.get("wer"), "cut_end": s.get("cut_end"), "seconds": s["audio_s"],
                         "rate_sps": s["rate_sps"], "file": s["file"]}  # fmt: skip
        r["seconds_per_line"] = _r(np.mean([s["latency_s"] for s in ss])) if ss else None
        out[eng] = r
    return out


def _r(x: Any) -> float:
    return round(float(x), 3)


def _join(paths: list[Path], out: Path, gap_s: float = 0.35) -> None:
    """Lines one after another with a short gap, at the first line's sample rate."""
    parts, sr0 = [], None
    for p in paths:
        a, sr = read_wav(p)
        sr0 = sr0 or sr
        parts += [
            VA.resample(a, sr, sr0) if sr != sr0 else a,
            np.zeros(int(gap_s * sr0), np.float32),
        ]
    pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype("<i2")
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr0 or 24000)
        w.writeframes(pcm.tobytes())


def _plain(o: Any) -> Any:
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)
