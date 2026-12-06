"""Daily YouTube Analytics snapshots of published Shorts for 28 days, kept in each
publish's `meta` (no database change), and the learning report built from them.

Off until the user turns it on and reconnects with the read-only analytics permission.
Swipe-away rate is not in the API: `1 - engagedViews / views` is only a proxy."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, date, datetime
from typing import Any

from sphura.application.clips import ClipService
from sphura.application.publish import PublishService
from sphura.domain.errors import SphuraError
from sphura.infrastructure.persistence.sqlite.publish import Publish
from sphura.infrastructure.youtube import client as yt
from sphura.pipeline import learn

log = logging.getLogger(__name__)
METRICS = (
    "views,engagedViews,averageViewPercentage,shares,subscribersGained,estimatedMinutesWatched"
)
RATIOS = (0.05, 0.1, 0.25, 0.5, 0.75, 0.95)  # points on the retention curve kept per snapshot
LOOP_S = 3600.0


class AnalyticsService:
    def __init__(self, publish: PublishService, clips: ClipService) -> None:
        self._pub, self._clips = publish, clips
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- lifecycle ----------

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="analytics")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(LOOP_S):
            try:
                if self.ready():
                    self.poll()
            except Exception:
                log.exception("analytics poll failed")

    # ---------- state ----------

    def ready(self) -> bool:
        return self._pub.analytics_enabled() and self._pub.analytics_granted()

    def status(self) -> dict[str, Any]:
        on, granted = self._pub.analytics_enabled(), self._pub.analytics_granted()
        return {
            "enabled": on, "granted": granted,
            "next_step": "" if on and granted else (
                "Reconnect YouTube once to allow read-only analytics" if on
                else "Turn analytics on, then reconnect YouTube"),
        }  # fmt: skip

    # ---------- polling ----------

    def poll(self, force: bool = False) -> dict[str, int]:
        """One snapshot per Short per day, for 28 days after it went out."""
        if not self.ready():
            raise SphuraError("Analytics is off or not allowed yet: " + self.status()["next_step"])
        today = datetime.now(UTC).date()
        done = skipped = 0
        client = self._pub.client()
        with self._lock:
            for p in self._pub.finished():
                if not self._due(p, today, force):
                    skipped += 1
                    continue
                try:
                    self._snapshot(client, p, today)
                    done += 1
                except yt.AuthExpired:
                    raise
                except yt.YouTubeError as e:
                    log.warning("no analytics for %s: %s", p.video_id, e)
        return {"measured": done, "skipped": skipped}

    @staticmethod
    def _started(p: Publish) -> date:
        return datetime.fromisoformat(p.published_at or p.created_at).date()

    def _due(self, p: Publish, today: date, force: bool) -> bool:
        if (today - self._started(p)).days > learn.WATCH_DAYS:
            return False
        snaps = (p.meta.get("analytics") or {}).get("snaps") or []
        return force or not snaps or snaps[-1]["day"] != today.isoformat()

    def _snapshot(self, client: yt.YouTubeClient, p: Publish, today: date) -> None:
        start = self._started(p).isoformat()
        base = {"startDate": start, "endDate": today.isoformat(), "filters": f"video=={p.video_id}"}
        snap = {"day": today.isoformat(), **_row(client.report({**base, "metrics": METRICS}))}
        try:
            curve = client.report({**base, "dimensions": "elapsedVideoTimeRatio",
                                   "metrics": "audienceWatchRatio"})  # fmt: skip
            snap["retention"] = _curve(curve)
        except yt.YouTubeError as e:  # needs enough views; the rest is still worth keeping
            log.info("no retention curve for %s: %s", p.video_id, e)
        a = dict(p.meta.get("analytics") or {})
        a.setdefault("features", self._features(p))  # frozen at the first measurement
        a["snaps"] = [*a.get("snaps", []), snap][-(learn.WATCH_DAYS + 2) :]
        self._pub.store_meta(p, {**p.meta, "analytics": a})

    def _features(self, p: Publish) -> dict[str, str]:
        out = {f: "unknown" for f in learn.FEATURES}
        if p.kind != "clip":
            return out
        try:
            clip = self._clips.get(p.source_id)
        except SphuraError:
            return out
        dur = clip.output_duration_s
        fx = {e["type"] for e in clip.effects}
        out.update(
            style=clip.style,
            aspect=clip.aspect.value,
            teaser="yes" if "cold_open" in fx else "no",
            music="yes" if "music" in fx else "no",
            hook_text="yes" if any(o.style in ("hook", "caps") for o in clip.overlays) else "no",
            captions="yes" if "subs" in fx or "voiceover" in fx else "no",
            length="up to 15 s" if dur <= 15 else "15-30 s" if dur <= 30 else "over 30 s",
        )
        return out

    # ---------- report ----------

    def outcomes(self) -> list[learn.Outcome]:
        out = []
        for p in self._pub.finished():
            a = p.meta.get("analytics") or {}
            snaps = a.get("snaps") or []
            if not snaps:
                continue
            s = snaps[-1]
            out.append(learn.Outcome(
                p.id, a.get("features") or {}, int(s.get("views") or 0),
                s.get("engagedViews"), s.get("averageViewPercentage"),
                int(s.get("shares") or 0), int(s.get("subscribersGained") or 0),
            ))  # fmt: skip
        return out

    def report(self) -> dict[str, Any]:
        return {"status": self.status(), **learn.report(self.outcomes())}


def _row(resp: dict[str, Any]) -> dict[str, Any]:
    names = [c["name"] for c in resp.get("columnHeaders", [])]
    rows = resp.get("rows") or []
    return dict(zip(names, rows[0], strict=False)) if rows else {}


def _curve(resp: dict[str, Any]) -> dict[str, float]:
    """audienceWatchRatio at a few points of the video (ratio of the way through)."""
    names = [c["name"] for c in resp.get("columnHeaders", [])]
    if "elapsedVideoTimeRatio" not in names or "audienceWatchRatio" not in names:
        return {}
    ti, vi = names.index("elapsedVideoTimeRatio"), names.index("audienceWatchRatio")
    rows = resp.get("rows") or []
    out = {}
    for r in RATIOS:
        best = min(rows, key=lambda x: abs(float(x[ti]) - r), default=None)
        if best is not None:
            out[f"{r:g}"] = round(float(best[vi]), 3)
    return out
