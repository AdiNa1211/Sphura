"""Finds the player's deaths in a video once and keeps them. Only the stretches around the
judged moments are decoded (a few frames per second, tiny), so a long stream takes minutes,
not hours. The scan runs in the background; until it is done, callers see no deaths."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from sphura.domain.models import HighlightCandidate
from sphura.pipeline import banner, encounters
from sphura.pipeline.encounters import Fight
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
from sphura.pipeline.stage_layout import in_wide
from sphura.ports.media import MediaDecoder
from sphura.ports.repositories import MediaAssetRepository
from sphura.ports.storage import StorageProvider

log = logging.getLogger(__name__)
FIGHTS_VERSION = 1
BANNERS_VERSION = 1
BANNER_SPAN_S = 14.0  # the stretch read around each fight's end to look for the banner
STAGES = ("Reading deaths, kills and parries", "Finding the fights", "Looking for defeat banners")
EVENTS_VERSION = 8  # bump when the detector changes, so saved results are redone
SWEEP = 2  # which way of learning the fight display found (or missed) the fights
SWEEP_FPS, SWEEP_GAP_S = 0.5, 8.0  # the quick look through a whole stream for more fights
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
        eyes: Callable[[str], MediaDecoder] | None = None,
    ) -> None:
        self._assets, self._storage, self._decoder = assets, storage, decoder
        self._eyes = eyes or (lambda _: decoder)  # shows any stream layout as the usual one
        self._candidates = candidates  # project_id -> list[HighlightCandidate]
        self._running: set[str] = set()
        self._fight_memo: dict[str, dict[str, list[Fight]]] = {}
        self._banner_memo: dict[str, dict[str, list[tuple[float, float]]]] = {}
        self._prog: dict[str, list[Any]] = {}  # project -> [stage, seconds done, total, start]
        self._memo: dict[str, tuple[int, Found]] = {}
        self._lock = threading.Lock()
        self.on_found: Callable[[str], None] | None = None  # project whose fights are all read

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

    def _begin(self, project_id: str, stage: int, total: float = 0.0) -> None:
        with self._lock:
            self._prog[project_id] = [stage, 0.0, total, time.monotonic()]

    def _grow(self, project_id: str, total: float) -> None:
        with self._lock:
            if p := self._prog.get(project_id):
                p[2] += total

    def _step(self, project_id: str, seconds: float) -> None:
        with self._lock:
            if p := self._prog.get(project_id):
                p[1] += seconds

    def progress(self, project_id: str) -> dict[str, Any] | None:
        """Where the running scan is: step, share done and the time left for this step."""
        with self._lock:
            p = self._prog.get(project_id)
            if p is None or not {project_id, f"fights:{project_id}"} & self._running:
                return None
            stage, done, total, t0 = p
        frac = min(done / total, 0.99) if total > 0 else 0.0
        used = time.monotonic() - t0
        eta = used * (1 - frac) / frac if frac >= 0.02 and used >= 5.0 else None
        return {"step": stage + 1, "steps": len(STAGES), "name": STAGES[stage],
                "progress": round(frac, 3), "eta_s": None if eta is None else round(eta),
                "elapsed_s": round(used)}  # fmt: skip

    def _scan(self, project_id: str) -> None:
        try:
            self._begin(project_id, 0)
            cands: list[HighlightCandidate] = self._candidates(project_id)
            deaths: dict[str, list[Death]] = {}
            kills: dict[str, list[Kill]] = {}
            parries: dict[str, list[Parry]] = {}
            for asset_id in dict.fromkeys(c.asset_id for c in cands):
                deaths[asset_id], kills[asset_id], parries[asset_id] = self._scan_asset(
                    asset_id, [c for c in cands if c.asset_id == asset_id], project_id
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

    def fights(self, project_id: str) -> dict[str, list[Fight]] | None:
        """Fights per asset id, or None until the scan has run. The scan needs the parries, so
        it starts after the event scan and runs in the background."""
        try:
            if project_id in self._fight_memo:
                return self._fight_memo[project_id]
            d = json.loads(self._storage.artifact_path(project_id, "analysis", "fights.json")
                           .read_text(encoding="utf-8"))  # fmt: skip
            if d.get("version") == FIGHTS_VERSION and not self._missed(project_id, d):
                got = {a: [Fight.from_dict(x) for x in xs] for a, xs in d["fights"].items()}
                saved = self._load_banners(project_id)
                if saved is None:  # fights saved before banners were kept: read them now
                    self._start(f"fights:{project_id}", self._scan_banners, project_id, got)
                    return None
                self._banner_memo[project_id] = saved
                self._fight_memo[project_id] = got
                return got
        except (OSError, ValueError, KeyError):
            pass
        if self.cached(project_id) is None:
            self.ensure(project_id)
            return None
        self._start(f"fights:{project_id}", self._scan_fights, project_id)
        return None

    def _start(self, key: str, target: Any, *args: Any) -> None:
        with self._lock:
            if key not in self._running:
                self._running.add(key)
                threading.Thread(target=target, args=args, daemon=True,
                                 name=f"{key[:14]}").start()  # fmt: skip

    def _load_banners(self, project_id: str) -> dict[str, list[tuple[float, float]]] | None:
        try:
            d = json.loads(self._storage.artifact_path(project_id, "analysis", "banners.json")
                           .read_text(encoding="utf-8"))  # fmt: skip
            if d.get("version") == BANNERS_VERSION:
                return {a: [(float(x), float(y)) for x, y in xs] for a, xs in d["banners"].items()}
        except (OSError, ValueError, KeyError):
            pass
        return None

    def banners_saved(self, project_id: str, asset_id: str) -> list[tuple[float, float]]:
        """The defeat banners found for one recording (none until the scan has run)."""
        return self._banner_memo.get(project_id, {}).get(asset_id, [])

    def _scan_banners(self, project_id: str, got: dict[str, list[Fight]]) -> None:
        try:
            self._banners_of(project_id, got)
            self._fight_memo[project_id] = got
            if self.on_found is not None:
                self.on_found(project_id)
        except Exception:
            log.exception("banner scan for %s failed", project_id)
        finally:
            with self._lock:
                self._running.discard(f"fights:{project_id}")

    def _banners_of(self, project_id: str, got: dict[str, list[Fight]]) -> None:
        """Looks for the defeat banner at the end of every fight, a few fights at once."""
        jobs = [(a, f) for a, fs in got.items() for f in fs if not f.cut]
        self._begin(project_id, 2, BANNER_SPAN_S * len(jobs))
        failed = False

        def one(job: tuple[str, Fight]) -> list[tuple[float, float]]:
            nonlocal failed
            try:
                return self.banners(job[0], job[1].end_s - 6.0, job[1].end_s + 8.0)
            except Exception:
                failed = True
                log.exception("banner read failed")
                return []
            finally:
                self._step(project_id, BANNER_SPAN_S)

        out: dict[str, list[tuple[float, float]]] = {a: [] for a in got}
        with ThreadPoolExecutor(max(1, min(SCAN_WORKERS, len(jobs)))) as pool:
            for (a, _), found in zip(jobs, pool.map(one, jobs), strict=True):
                out[a] += found
        out = {a: sorted(set(xs)) for a, xs in out.items()}
        self._banner_memo[project_id] = out
        if not failed:  # a failed read (drive offline) is retried next start, not saved
            self._storage.artifact_path(project_id, "analysis", "banners.json").write_text(
                json.dumps({"version": BANNERS_VERSION, "banners": out}), encoding="utf-8"
            )

    def _scan_fights(self, project_id: str) -> None:
        try:
            self._begin(project_id, 1)
            found = self.cached(project_id)
            cands: list[HighlightCandidate] = self._candidates(project_id)
            got: dict[str, list[Fight]] = {}
            for asset_id, parries in (found[2] if found else {}).items():
                got[asset_id] = self._fights_of(
                    asset_id, [p.t_s for p in parries],
                    [c for c in cands if c.asset_id == asset_id], project_id,
                )  # fmt: skip
            self._storage.artifact_path(project_id, "analysis", "fights.json").write_text(
                json.dumps({"version": FIGHTS_VERSION, "swept": SWEEP,
                            "fights": {a: [f.to_dict() for f in x] for a, x in got.items()}}),
                encoding="utf-8",
            )  # fmt: skip
            self._banners_of(project_id, got)
            self._fight_memo[project_id] = got
            if self.on_found is not None:
                self.on_found(project_id)
        except Exception:
            log.exception("fight scan for %s failed", project_id)
        finally:
            with self._lock:
                self._running.discard(f"fights:{project_id}")

    def _fights_of(
        self, asset_id: str, parries: list[float], cands: list[HighlightCandidate], pid: str = ""
    ) -> list[Fight]:
        asset = self._assets.get(asset_id)
        if asset is None or asset.media_info is None:
            return []
        v = asset.media_info.primary_video
        vertical = v.height > v.width
        w, h = VERTICAL if vertical else LANDSCAPE
        runs = encounters.chains(parries)
        if not runs:
            return []
        eyes = self._eyes(asset_id)
        dur = asset.media_info.duration_s
        wins: list[list[float]] = []
        for r in runs:
            a, b = max(0.0, r[0] - encounters.PAD_S), min(dur, r[-1] + encounters.PAD_S)
            if wins and a <= wins[-1][1]:
                wins[-1][1] = b
            else:
                wins.append([a, b])
        self._grow(pid, sum(b - a for a, b in wins))
        strong = [t for r in runs if len(r) >= 4 for t in r]
        cine = [(c.range.start_s, c.range.end_s) for c in cands if _cutscene(c)]
        # A boss talking mid-fight is easily judged a cutscene, with its health bar on screen
        sure = [
            (c.range.start_s, c.range.end_s) for c in cands
            if _cutscene(c) and not (c.judgement and "boss/giant" in c.judgement.tags)
        ]  # fmt: skip
        shots: list[tuple[float, Any]] = []  # (window start, packed outlines)
        good: list[Any] = []
        bad: list[Any] = []
        calm: list[Any] = []
        apart: list[Any] = []  # each strong chain on its own
        for a, b in wins:
            parts = []
            for x in eyes.iter_proxy_frames(
                asset.source_uri, a, b - a, encounters.FPS, w, h, 32
            ):
                rgb = np.frombuffer(x.rgb, np.uint8).reshape(-1, h, w, 3)
                parts.append(encounters.edge_maps(rgb, vertical))
                self._step(pid, len(rgb) / encounters.FPS)
            if not parts:
                continue
            e = np.concatenate(parts)
            t = a + np.arange(len(e)) / encounters.FPS
            near = np.zeros(len(e), bool)
            for p in strong:
                near |= np.abs(t - p) <= 2.0
            good.append(e[near])
            for r in runs:
                if len(r) >= 4 and a <= r[0] and r[-1] <= b:
                    apart.append(e[(t >= r[0] - 2.0) & (t <= min(r[-1], r[0] + 16) + 2.0)])
            bad.append(e[np.array([any(x <= s <= y for x, y in cine) for s in t], bool)])
            calm.append(e[np.array([any(x <= s <= y for x, y in sure) for s in t], bool)])
            shots.append((a, np.packbits(e.reshape(len(e), -1), axis=1)))
            shape = e.shape[1:]
        if not shots:
            return []
        mask = encounters.learn(np.concatenate(good), np.concatenate(bad))
        if mask is None:
            mask = encounters.learn(np.concatenate(good), np.concatenate(calm))
        if mask is None:
            fought = encounters.together([x for x in apart if len(x)], np.concatenate(calm))
            if fought is not None:
                good, mask = [fought], encounters.learn(fought, np.concatenate(calm))
        if mask is None:
            return []
        base = float(np.median(encounters.presence(np.concatenate(good), mask)))
        if base <= 0:
            return []
        out: list[Fight] = []
        for a, packed in shots:
            e = np.unpackbits(packed, axis=1, count=shape[0] * shape[1]).astype(bool)
            out += encounters.find(a, encounters.presence(e.reshape(len(e), *shape), mask), base)
        out = encounters.merge(out)
        try:
            more = self._sweep(asset, vertical, mask, base, out, eyes)
        except Exception:  # what was found near the judged moments still counts
            log.exception("the quick look through %s for more fights failed", asset_id)
            more = []
        return encounters.merge(out + more)

    def _sweep(
        self, asset: Any, vertical: bool, mask: Any, base: float, known: list[Fight], eyes: Any
    ) -> list[Fight]:
        """The fights far from any judged moment: the whole stream is looked through quickly for the
        fight HUD, then only the start and the end of each new run are read closely."""
        w, h = VERTICAL if vertical else LANDSCAPE
        dur = asset.media_info.duration_s

        def score(frames: Any) -> Any:
            got = []
            for x in frames:
                rgb = np.frombuffer(x.rgb, np.uint8).reshape(-1, h, w, 3)
                got.append(encounters.presence(encounters.edge_maps(rgb, vertical), mask))
            return np.concatenate(got) if got else np.zeros(0, np.float32)

        on = score(
            eyes.iter_key_frames(asset.source_uri, dur, SWEEP_FPS, (1.0, 1.0, 0.0, 0.0), w, h, 32)
        ) >= encounters.ON_FRAC * base
        runs: list[list[float]] = []
        for i in np.flatnonzero(on):
            t = float(i) / SWEEP_FPS
            if runs and t - runs[-1][1] <= SWEEP_GAP_S:
                runs[-1][1] = t
            else:
                runs.append([t, t])
        new = [
            (a, b) for a, b in runs
            if b - a >= encounters.MIN_FIGHT_S
            and not any(f.start_s < b and a < f.end_s and not f.cut for f in known)
        ]  # fmt: skip

        def edges(run: tuple[float, float]) -> Fight:
            a, b = run
            first, last = max(0.0, a - 8), max(0.0, b - 4)
            ends = [
                encounters.runs_on(
                    score(eyes.iter_proxy_frames(asset.source_uri, t, d, encounters.FPS, w, h, 32)),
                    base,
                )
                for t, d in ((first, 14.0), (last, 14.0))
            ]
            return Fight(first + ends[0][0] if ends[0] else a, last + ends[1][1] if ends[1] else b)

        with ThreadPoolExecutor(SCAN_WORKERS) as pool:
            return list(pool.map(edges, new))

    def _missed(self, project_id: str, d: dict[str, Any]) -> bool:
        """An older scan that found no fight in spite of much parrying took the health bar for a
        cutscene's overlay: it is done again when the fights are next asked for."""
        found = self.cached(project_id)
        return d.get("swept") != SWEEP and found is not None and any(
            not d["fights"].get(a) and len(encounters.chains([p.t_s for p in ps])) >= 5
            for a, ps in found[2].items()
        )  # fmt: skip

    def ready(self, project_id: str) -> bool:
        """Whether deaths, fights and defeat banners are all saved. Never starts a scan."""
        if self.cached(project_id) is None:
            return False
        try:
            path = self._storage.artifact_path(project_id, "analysis", "fights.json")
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if self._missed(project_id, d):
            return False
        return d.get("version") == FIGHTS_VERSION and self._load_banners(project_id) is not None

    def scanning(self, project_id: str) -> str | None:
        """What the background scan is doing for this project right now, if anything."""
        with self._lock:
            running = f"fights:{project_id}" in self._running or project_id in self._running
            stage = (self._prog.get(project_id) or [0])[0]
        return STAGES[stage] if running else None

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

    def banners(self, asset_id: str, a: float, b: float) -> list[tuple[float, float]]:
        """(first, last) time of each boss-defeated banner between a and b."""
        asset = self._assets.get(asset_id)
        v = asset.media_info.primary_video if asset and asset.media_info else None
        if asset is None or v is None or b - a < 1.0:
            return []
        n = banner.SIZE
        crop, rows = banner.CROP, n
        if v.height <= v.width:  # the square starts above a horizontal picture: that part is black
            w, h, x0, y0 = in_wide(banner.CROP)
            crop, rows = (w, h + y0, x0, 0.0), round(n * (h + y0) / h)
        got = [
            np.frombuffer(x.rgb, np.uint8).reshape(-1, rows, n, 3)
            for x in self._eyes(asset_id).iter_crop_frames(
                asset.source_uri, a, b - a, banner.FPS, crop, n, rows, 32
            )
        ]
        if not got:
            return []
        gray = np.concatenate(got).astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
        gray = np.pad(gray, ((0, 0), (n - rows, 0), (0, 0)))
        return banner.runs(a, banner.scores(gray))

    def _strip(self, uri: str, a: float, b: float) -> Any:
        """The landscape boss bar's health left, per frame, over one stretch."""
        w, h = STRIP_SIZE
        out = [
            strip_level(np.frombuffer(x.rgb, np.uint8).reshape(-1, h, w, 3))
            for x in self._decoder.iter_crop_frames(uri, a, b - a, FPS, STRIP_CROP, w, h, 32)
        ]
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    def _scan_asset(
        self, asset_id: str, cands: list[HighlightCandidate], pid: str = ""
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

        self._grow(pid, sum(s[1] - s[0] for s in spans))
        eyes = self._eyes(asset_id)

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
            for batch in eyes.iter_proxy_frames(asset.source_uri, a, b - a, FPS, w, h, 32):
                rgb = np.frombuffer(batch.rgb, np.uint8).reshape(-1, h, w, 3)
                self._step(pid, len(rgb) / FPS)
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


def _cutscene(c: HighlightCandidate) -> bool:
    j = c.judgement
    return j is not None and (
        any(t.startswith("cutscene") for t in j.tags)
        or (j.category is not None and j.category.value == "cinematic")
    )


def _once(parries: list[Parry]) -> list[Parry]:
    """The same parry seen in two overlapping stretches counts once."""
    out: list[Parry] = []
    for p in sorted(parries, key=lambda x: x.t_s):
        if not out or p.t_s - out[-1].t_s >= 0.8:
            out.append(p)
    return out
