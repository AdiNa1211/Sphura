"""Viral Shorts Intelligence: reference Shorts go through SPHURA's own analysis stages, the
editing patterns they show are stored per game, and the targets built from them steer the
highlight ranking, the cut and the effect plan for the user's own recordings.

Only videos that were imported and analysed count. Without references nothing changes."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from sphura.domain.errors import NotFoundError, SphuraError
from sphura.domain.models import Container, MediaAsset, StorageKind, new_id, utcnow
from sphura.pipeline import viral as V
from sphura.pipeline.manifest import StageManifest
from sphura.pipeline.signals import SignalsStage
from sphura.pipeline.stages import ExtractAudioStage, TranscribeStage
from sphura.pipeline.tracks import choose_mix_track, choose_voice_track
from sphura.pipeline.trending import detect_game
from sphura.pipeline.wav import WavFile
from sphura.ports.media import MediaDecoder, MediaProbe
from sphura.ports.storage import StorageProvider

log = logging.getLogger(__name__)

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
MAX_SHORT_S = 185.0  # a Short is under 3 minutes; anything longer is not a reference
DOWNLOAD_QUALITY = "720"  # plenty to read cuts and zooms


class Downloads(Protocol):
    def preview(self, url: str, playlist: bool | None = None) -> dict[str, Any]: ...
    def add(
        self, items: list[dict[str, Any]], quality: str | None, playlist_title: str | None
    ) -> dict[str, Any]: ...
    def completed(self) -> list[Any]: ...


def plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def game_key(label: str) -> str:
    """God of War and Phantom Blade Zero keep SPHURA's ids; any other game is its first word
    ("Onimusha: Way of the Sword" -> "onimusha")."""
    if g := detect_game(label):
        return g
    words = re.findall(r"[a-z0-9]+", label.lower())
    return next((w for w in words if len(w) >= 4), words[0] if words else "")


def project_matches(key: str, project_name: str) -> bool:
    return bool(key) and (detect_game(project_name) == key or key in plain(project_name))


class ViralIntelService:
    def __init__(
        self,
        data_dir: Path,
        storage: StorageProvider,
        probe: MediaProbe,
        extract: ExtractAudioStage,
        transcribe: TranscribeStage,
        signals: SignalsStage,
        decoder: MediaDecoder,
        downloads: Downloads | None = None,
    ) -> None:
        self._file = data_dir / "viral" / "references.json"
        self._storage = storage
        self._probe = probe
        self._extract = extract
        self._transcribe = transcribe
        self._signals = signals
        self._decoder = decoder
        self._downloads = downloads
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None

    # ---------------------------------------------------------------- store

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def _save(self, refs: list[dict[str, Any]]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(refs, indent=1), encoding="utf-8")
        os.replace(tmp, self._file)

    def _update(self, ref_id: str, **changes: Any) -> None:
        with self._lock:
            refs = self._load()
            for r in refs:
                if r["id"] == ref_id:
                    r.update(changes)
            self._save(refs)

    # ---------------------------------------------------------------- public

    def overview(self) -> dict[str, Any]:
        self._sync_downloads()
        self._resume()
        refs = self._load()
        done = [r for r in refs if r.get("profile")]
        keys = sorted({r["key"] for r in refs})
        everyone = [r["profile"] for r in done]
        targets = {}
        for k in keys:
            t = V.aggregate(k, [r["profile"] for r in done if r["key"] == k], everyone)
            if t is not None:
                targets[k] = t.to_dict()
        return {
            "references": [_brief(r) for r in refs],
            "analysed": len(done),
            "targets": targets,
            "labels": {k: next(r["game"] for r in refs if r["key"] == k) for k in keys},
        }

    def add_files(self, paths: list[str], game: str) -> dict[str, Any]:
        label = game.strip()
        if not label:
            raise SphuraError("Say which game these Shorts are from")
        files: list[Path] = []
        for p in paths:
            path = Path(p)
            if path.is_dir():
                files += sorted(f for f in path.iterdir() if f.suffix.lower() in VIDEO_EXT)
            elif path.is_file() and path.suffix.lower() in VIDEO_EXT:
                files.append(path)
        if not files:
            raise SphuraError("No video files found there")
        added, skipped = 0, []
        with self._lock:
            refs = self._load()
            known = {r.get("path") for r in refs}
            for f in files:
                if str(f) in known:
                    skipped.append(f.name)
                    continue
                refs.append(_new_ref(label, path=str(f), title=f.stem))
                added += 1
            self._save(refs)
        self._start()
        return {"added": added, "skipped": skipped}

    def add_links(self, urls: list[str], game: str) -> dict[str, Any]:
        """Downloads them with SPHURA's downloader; each is analysed when it finishes."""
        label = game.strip()
        if not label:
            raise SphuraError("Say which game these Shorts are from")
        if self._downloads is None:
            raise SphuraError("Downloading isn't available; import the files instead")
        added, problems = 0, []
        for url in urls:
            url = url.strip()
            if not url:
                continue
            try:
                info = self._downloads.preview(url, False)
                if info.get("kind") != "video" or info.get("problem"):
                    problems.append(f"{url}: {info.get('problem') or 'not a single video'}")
                    continue
                with self._lock:
                    refs = self._load()
                    if any(r.get("video_id") == info["id"] for r in refs):
                        problems.append(f"{url}: already imported")
                        continue
                    item = {
                        k: info.get(k)
                        for k in ("id", "title", "channel", "duration_s", "thumbnail")
                    }
                    res = self._downloads.add([item], DOWNLOAD_QUALITY, None)
                    if res.get("skipped") and not res.get("added"):
                        reason = res["skipped"][0]["reason"]
                        if "queue" not in reason:  # already queued is fine: wait for it
                            problems.append(f"{url}: {reason}")
                            continue
                    refs.append(_new_ref(label, video_id=info["id"], title=info["title"],
                                         status="downloading"))  # fmt: skip
                    self._save(refs)
                added += 1
            except SphuraError as e:
                problems.append(f"{url}: {e}")
        return {"added": added, "problems": problems}

    def remove(self, ref_id: str) -> None:
        with self._lock:
            refs = self._load()
            if not any(r["id"] == ref_id for r in refs):
                raise NotFoundError("reference not found")
            self._save([r for r in refs if r["id"] != ref_id])

    def retry(self, ref_id: str) -> None:
        self._update(ref_id, status="queued", error=None, profile=None)
        self._start()

    def targets_for(self, project_name: str | None) -> V.ViralTargets | None:
        """Targets for the game of this project; None when no reference was analysed."""
        if not project_name:
            return None
        refs = [r for r in self._load() if r.get("profile")]
        if not refs:
            return None
        key = detect_game(project_name) or next(
            (r["key"] for r in refs if project_matches(r["key"], project_name)), None
        )
        everyone = [r["profile"] for r in refs]
        if key is None:
            return None  # no game match: nothing of another game is applied
        return V.aggregate(key, [r["profile"] for r in refs if r["key"] == key], everyone)

    # ---------------------------------------------------------------- worker

    def _sync_downloads(self) -> None:
        """Downloaded links become files to analyse; failed downloads say so."""
        if self._downloads is None:
            return
        with self._lock:
            refs = self._load()
            waiting = [r for r in refs if r.get("status") == "downloading"]
            if not waiting:
                return
            done = {d.video_id: d for d in self._downloads.completed()}
            changed = False
            for r in waiting:
                d = done.get(r.get("video_id"))
                if d is not None and d.file_path and Path(d.file_path).is_file():
                    r.update(path=d.file_path, status="queued")
                    changed = True
            if changed:
                self._save(refs)
        if changed:
            self._start()

    def _resume(self) -> None:
        """After a restart, work that was running is queued again."""
        with self._lock:
            refs = self._load()
            for r in refs:
                alive = self._worker is not None and self._worker.is_alive()
                if r.get("status") == "analysing" and not alive:
                    r["status"] = "queued"
            self._save(refs)
            if any(r.get("status") == "queued" for r in refs):
                self._start()

    def _start(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="viral-intel", daemon=True)
                self._worker.start()
        self._wake.set()

    def _run(self) -> None:
        while True:
            with self._lock:
                nxt = next((r for r in self._load() if r.get("status") == "queued"), None)
                if nxt is None:
                    return
                self._update(nxt["id"], status="analysing", error=None)
            try:
                profile = self.analyse(Path(nxt["path"]), nxt["id"])
                self._update(
                    nxt["id"], status="done", profile=profile, analysed_at=utcnow().isoformat()
                )
            except Exception as e:  # one bad file never stops the rest
                log.exception("reference %s failed", nxt["id"])
                self._update(nxt["id"], status="failed", error=str(e) or type(e).__name__)

    def analyse(
        self, path: Path, ref_id: str, progress: Callable[[float, str | None], None] | None = None
    ) -> dict[str, Any]:
        """The recording analysis stages on one Short, then what its editing shows."""
        if not path.is_file():
            raise NotFoundError(f"{path.name} is missing; import it again")
        info = self._probe.probe(str(path))
        if info.duration_s > MAX_SHORT_S:
            raise SphuraError("Longer than 3 minutes, so not a Short. Import Shorts only")
        st = path.stat()
        pid = f"viral-{ref_id}"
        asset = MediaAsset(
            project_id=pid, source_uri=str(path), storage_kind=StorageKind.LOCAL_PATH,
            container=Container.MP4, size_bytes=st.st_size,
            fingerprint=f"ref:{st.st_size}:{st.st_mtime_ns}", original_name=path.name,
            media_info=info,
        )  # fmt: skip
        step = progress or (lambda f, m: None)
        manifest = StageManifest(self._storage.artifact_path(pid, "analysis", "manifest.json"))
        try:
            visual = self._signals.start_visual(asset)
            try:
                audio = self._extract.run(asset, manifest, step)
                voice = choose_voice_track(info.audio)
                transcript = None
                if voice is not None and voice.index in audio.files:
                    try:
                        transcript = self._transcribe.run(
                            asset, audio.files[voice.index], voice.index, None, manifest, step
                        )
                    except Exception:  # no speech model yet: the rest is still measured
                        log.warning("reference speech not read", exc_info=True)
                mix = choose_mix_track(info.audio)
                wav_path = audio.files.get(mix.index) if mix else None
                tl = self._signals.run(asset, wav_path, transcript, manifest, step, visual)
            finally:
                visual.stop()
            fv = V.fine_visual(self._decoder, str(path), info.duration_s)
            wav = WavFile(wav_path) if wav_path else None
            profile = V.analyse_reference(info.duration_s, fv, wav, tl, transcript)
            profile["speech"]["read"] = transcript is not None
            return profile
        finally:
            self._storage.delete_project(pid)  # the numbers are kept, the scratch is not


def _new_ref(game: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": new_id(), "game": game, "key": game_key(game), "status": "queued",
        "added": utcnow().isoformat(), "error": None, "profile": None, **fields,
    }  # fmt: skip


def _brief(r: dict[str, Any]) -> dict[str, Any]:
    p = r.get("profile") or {}
    return {
        "id": r["id"], "game": r["game"], "key": r["key"], "title": r.get("title") or "",
        "status": r.get("status"), "error": r.get("error"),
        "summary": _summary(p) if p else None,
    }  # fmt: skip


def _summary(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "duration_s": p["duration_s"], "cuts": p["shots"]["count"] - 1,
        "shot_s": p["shots"]["median_s"], "first_cut_s": p["hook"]["first_cut_s"],
        "punch_ins": len(p["zoom"]["punch_ins"]), "hits_per_10s": p["audio"]["hits_per_10s"],
        "ending": p["ending"]["kind"], "speech_share": p["speech"]["share"],
        "starts_on_payoff": p["hook"]["starts_on_payoff"],
    }  # fmt: skip
