"""Finds the player's deaths in a video once and keeps them. Only the stretches around the
judged moments are decoded (a few frames per second, tiny), so a long stream takes minutes,
not hours. The scan runs in the background; until it is done, callers see no deaths."""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from sphura.domain.models import HighlightCandidate
from sphura.pipeline.events import (
    FPS,
    STRIP_CROP,
    STRIP_MIN_PEAK,
    STRIP_SIZE,
    Death,
    Kill,
    Parry,
    bar_left,
    bar_level,
    burst_level,
    detect_deaths,
    detect_kills,
    detect_parries,
    detect_resets,
    frame_sig,
    frame_stats,
    merge,
    merge_kills,
    strip_level,
)
from sphura.ports.media import MediaDecoder
from sphura.ports.repositories import MediaAssetRepository
from sphura.ports.storage import StorageProvider

log = logging.getLogger(__name__)
EVENTS_VERSION = 8  # bump when the detector changes, so saved results are redone
BAR_COLOURS = ("red", "white", "green")  # tried after gold, only where the judge saw a boss
SCAN_WORKERS = 3  # stretches decoded at once
PAD_S = 20.0  # look this far around a moment: a death can come after the window ends
VERTICAL, LANDSCAPE = (180, 320), (320, 180)  # tall enough to see the thin boss bar


Found = tuple[dict[str, list[Death]], dict[str, list[Kill]], dict[str, list[Parry]]]


class EventService:
    def __init__(
        self,
        assets: MediaAssetRepository,
        storage: StorageProvider,
        decoder: MediaDecoder,
        candidates: Any,
    ) -> None:
        self._assets, self._storage, self._decoder = assets, storage, decoder
        self._candidates = candidates  # project_id -> list[HighlightCandidate]
        self._running: set[str] = set()
        self._memo: dict[str, tuple[int, Found]] = {}
        self._lock = threading.Lock()

    def _file(self, project_id: str) -> Any:
        return self._storage.artifact_path(project_id, "analysis", "events.json")

    def cached(self, project_id: str) -> Found | None:
        """Deaths and kills per asset id, or None when the scan has not run (or is old)."""
        try:
            path = self._file(project_id)
            stamp = path.stat().st_mtime_ns
            if (hit := self._memo.get(project_id)) and hit[0] == stamp:
                return hit[1]  # unchanged since last read
            d = json.loads(path.read_text(encoding="utf-8"))
            if d.get("version") != EVENTS_VERSION:
                return None
            found: Found = (
                {a: [Death.from_dict(x) for x in xs] for a, xs in d["deaths"].items()},
                {
                    a: merge_kills(
                        [Kill.from_dict(x) for x in xs],  # scans saved before the
                        [Death.from_dict(y) for y in d["deaths"].get(a, [])],
                    )  # phase fix
                    for a, xs in d["kills"].items()
                },
                {a: [Parry.from_dict(x) for x in xs] for a, xs in d["parries"].items()},
            )
            self._memo[project_id] = (stamp, found)
            return found
        except (OSError, ValueError, KeyError):
            return None

    def ensure(self, project_id: str) -> Found:
        """What is known now; starts the background scan when there is nothing saved."""
        found = self.cached(project_id)
        if found is not None:
            return found
        with self._lock:
            if project_id not in self._running:
                self._running.add(project_id)
                threading.Thread(target=self._scan, args=(project_id,), daemon=True,
                                 name=f"events-{project_id[:8]}").start()  # fmt: skip
        return {}, {}, {}

    def _scan(self, project_id: str) -> None:
        try:
            cands: list[HighlightCandidate] = self._candidates(project_id)
            deaths: dict[str, list[Death]] = {}
            kills: dict[str, list[Kill]] = {}
            parries: dict[str, list[Parry]] = {}
            for asset_id in dict.fromkeys(c.asset_id for c in cands):
                deaths[asset_id], kills[asset_id], parries[asset_id] = self._scan_asset(
                    asset_id, [c for c in cands if c.asset_id == asset_id]
                )
            self._file(project_id).write_text(
                json.dumps({"version": EVENTS_VERSION,
                            "deaths": {a: [d.to_dict() for d in x] for a, x in deaths.items()},
                            "kills": {a: [k.to_dict() for k in x] for a, x in kills.items()},
                            "parries": {a: [p.to_dict() for p in x] for a, x in parries.items()}}),
                encoding="utf-8",
            )  # fmt: skip
        except Exception:
            log.exception("event scan for %s failed", project_id)
        finally:
            with self._lock:
                self._running.discard(project_id)

    def stats_of(self, project_id: str) -> dict[str, float]:
        """Counts of what the scan found, for telling what kind of game this is; empty until
        the scan has run."""
        found = self.cached(project_id)
        if found is None:
            return {}
        deaths, kills, parries = found
        return {"deaths": float(sum(map(len, deaths.values()))),
                "boss_bars": float(sum(map(len, kills.values()))),
                "parries": float(sum(map(len, parries.values())))}  # fmt: skip

    def _strip(self, uri: str, a: float, b: float) -> Any:
        """The landscape boss bar's health left, per frame, over one stretch."""
        w, h = STRIP_SIZE
        out = [
            strip_level(np.frombuffer(x.rgb, np.uint8).reshape(-1, h, w, 3))
            for x in self._decoder.iter_crop_frames(uri, a, b - a, FPS, STRIP_CROP, w, h, 32)
        ]
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    def _scan_asset(
        self, asset_id: str, cands: list[HighlightCandidate]
    ) -> tuple[list[Death], list[Kill], list[Parry]]:
        asset = self._assets.get(asset_id)
        if asset is None or asset.media_info is None:
            return [], [], []
        v = asset.media_info.primary_video
        vertical = v.height > v.width
        w, h = VERTICAL if vertical else LANDSCAPE
        dur = asset.media_info.duration_s
        # [start, end, judge saw a death, a boss, a cutscene]
        spans: list[list[Any]] = []
        for c in sorted(cands, key=lambda c: c.range.start_s):
            a, b = max(0.0, c.range.start_s - PAD_S), min(dur, c.range.end_s + PAD_S)
            tags = c.judgement.tags if c.judgement else ()
            dies, boss = "player dies" in tags, "boss/giant" in tags
            cine = any(t.startswith("cutscene") for t in tags) or (
                c.judgement is not None and c.judgement.category == "cinematic"
            )
            if spans and a <= spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], b)
                spans[-1][2] = spans[-1][2] or dies
                spans[-1][3] = spans[-1][3] or boss
                spans[-1][4] = spans[-1][4] or cine
            else:
                spans.append([a, b, dies, boss, cine])

        def scan(span: list[Any]) -> tuple[list[Death], list[Kill], list[Parry]]:
            a, b, dies, boss, cine = span
            luma: list[np.ndarray[Any, Any]] = []
            sig: list[np.ndarray[Any, Any]] = []
            other: dict[str, list[np.ndarray[Any, Any]]] = {c: [] for c in BAR_COLOURS}
            other_left: dict[str, list[np.ndarray[Any, Any]]] = {c: [] for c in BAR_COLOURS}
            red: list[np.ndarray[Any, Any]] = []
            bar: list[np.ndarray[Any, Any]] = []
            left: list[np.ndarray[Any, Any]] = []
            burst: list[np.ndarray[Any, Any]] = []
            for batch in self._decoder.iter_proxy_frames(asset.source_uri, a, b - a, FPS, w, h, 32):
                rgb = np.frombuffer(batch.rgb, np.uint8).reshape(-1, h, w, 3)
                lu, rd = frame_stats(rgb, vertical)
                luma.append(lu)
                sig.append(frame_sig(rgb, vertical))
                red.append(rd)
                if vertical and boss:
                    for c in BAR_COLOURS:
                        other[c].append(bar_level(rgb, vertical, c))
                        other_left[c].append(bar_left(rgb, vertical, c))
                bar.append(bar_level(rgb, vertical))
                left.append(bar_left(rgb, vertical))
                burst.append(burst_level(rgb, vertical))
            if not luma:
                return [], [], []
            lum = np.concatenate(luma)
            found = detect_deaths(a, lum, np.concatenate(red), dies)
            known = [(d.start_s, d.end_s) for d in found]
            found += [d for d in detect_resets(a, lum, np.concatenate(sig), dies)
                      if not any(x - 2.0 <= d.start_s <= y + 2.0 for x, y in known)]  # fmt: skip
            found.sort(key=lambda d: d.start_s)
            kills = detect_kills(a, np.concatenate(bar), found, left=np.concatenate(left))
            for c in BAR_COLOURS if vertical and boss and not kills else ():
                kills += detect_kills(a, np.concatenate(other[c]), found, STRIP_MIN_PEAK,
                                      np.concatenate(other_left[c]))  # fmt: skip
            if not vertical:
                kills += detect_kills(a, self._strip(asset.source_uri, a, b), found,
                                      STRIP_MIN_PEAK)  # fmt: skip
            if cine and not boss:
                kills = []  # a cutscene's overlay (sub goal, credits) is not a boss bar
            return found, kills, detect_parries(a, np.concatenate(burst))

        deaths: list[Death] = []
        kills: list[Kill] = []
        parries: list[Parry] = []
        # Stretches are independent ffmpeg decodes: a few at once, results kept in order
        with ThreadPoolExecutor(max(1, min(SCAN_WORKERS, len(spans)))) as pool:
            for found, k, p in pool.map(scan, spans):
                deaths += found
                kills += k
                parries += p
        deaths = merge(deaths)
        return deaths, merge_kills(kills, deaths), _once(parries)


def _once(parries: list[Parry]) -> list[Parry]:
    """The same parry seen in two overlapping stretches counts once."""
    out: list[Parry] = []
    for p in sorted(parries, key=lambda x: x.t_s):
        if not out or p.t_s - out[-1].t_s >= 0.8:
            out.append(p)
    return out
