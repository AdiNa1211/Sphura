"""Trend Radar: which video formats are going round now, and what they become with a stream.

It keeps one list of trends (researched, plus those a refresh discovers), measures them on
YouTube with the user's own API key, and hands the ones a recording can carry to the Creative
Studio, which cuts them into ordinary editable Shorts."""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sphura.application.research import ResearchService
from sphura.application.studio import StudioService
from sphura.domain.errors import NotFoundError
from sphura.infrastructure.research import feeds
from sphura.infrastructure.research.youtube import YouTubeApiError, YouTubeDataClient
from sphura.pipeline import trends as T
from sphura.pipeline.trend_forms import FORMS
from sphura.ports.ai import LLMProvider, LLMRequest

log = logging.getLogger(__name__)
REFRESH_EVERY_H = 24
SEARCH_DAYS = 7
MAX_MEASURED = 8  # each search costs 100 of the day's 10,000 YouTube units
KEEP_READINGS = 30
ORIGINAL = "original"  # no trend: a story found in the footage itself


class TrendRadarService:
    def __init__(
        self, data_dir: Path, research: ResearchService, studio: StudioService,
        llm: LLMProvider | None,
        client: Callable[[str], YouTubeDataClient] = YouTubeDataClient,
        read_feed: Callable[[str], dict[str, Any]] = feeds.read,
    ) -> None:  # fmt: skip
        self._file = data_dir / "trends.json"
        self._research = research
        self._studio = studio
        self._llm = llm
        self._client = client
        self._read_feed = read_feed
        self._lock = threading.RLock()
        self._run: dict[str, Any] = {"running": False, "step": "", "error": ""}

    # ------------------------------------------------------------ the list

    def _state(self) -> dict[str, Any]:
        try:
            d = json.loads(self._file.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict[str, Any]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self._file)

    def trends(self) -> list[dict[str, Any]]:
        """Every trend that is still going, hottest first, with its latest reading."""
        d, day = self._state(), T.today()
        live = d.get("live") or {}
        out = []
        for t in [*T.seed(), *(d.get("found") or [])]:
            m = {**t, **(live.get(t["id"]) or {})}
            m["examples"] = (m.get("live_examples") or []) + [
                e for e in t.get("examples") or []
                if e["url"] not in {x["url"] for x in m.get("live_examples") or []}
            ]  # fmt: skip
            stage = T.stage_of(m, day)
            if stage:
                out.append({**m, "stage": stage, "heat": T.heat(m, day)})
        out.sort(key=lambda t: (bool(t.get("blocked")), not t.get("form"), -t["heat"]))
        return out

    def overview(self) -> dict[str, Any]:
        d = self._state()
        return {"trends": self.trends(), "updated": d.get("updated"),
                "sources": d.get("sources") or [], "headlines": d.get("headlines") or [],
                "key": self._research.key_status()["set"], "ai": self._llm is not None,
                **self._run, "stale": self._stale(d)}  # fmt: skip

    def _stale(self, d: dict[str, Any]) -> bool:
        try:
            last = datetime.fromisoformat(d["updated"])
        except (KeyError, TypeError, ValueError):
            return True
        return datetime.now(UTC) - last > timedelta(hours=REFRESH_EVERY_H)

    # ------------------------------------------------------------ refresh

    def refresh(self) -> dict[str, Any]:
        with self._lock:
            if self._run["running"]:
                return self._run
            self._run = {"running": True, "step": "starting", "error": ""}
        threading.Thread(target=self._refresh, name="trend-radar", daemon=True).start()
        return self._run

    def _refresh(self) -> None:
        try:
            self.refresh_now()
        except Exception as e:
            log.exception("trend refresh failed")
            self._run["error"] = str(e) or type(e).__name__
        finally:
            self._run["running"] = False

    def refresh_now(self) -> None:
        now = datetime.now(UTC)
        d = self._state()
        sources: list[dict[str, Any]] = []
        self._run["step"] = "reading trend news and Reddit"
        heads: list[dict[str, str]] = []
        for name in feeds.SOURCES:
            r = self._read_feed(name)
            sources.append({"name": name, "ok": r["ok"], "error": r["error"]})
            heads += [{**x, "source": name} for x in r["items"][:6]]
        if heads:
            d["headlines"] = heads
        key, _ = self._research.api_key()
        if key:
            try:
                self._youtube(d, self._client(key), now)
                sources.insert(0, {"name": "YouTube Shorts", "ok": True, "error": ""})
            except YouTubeApiError as e:
                sources.insert(0, {"name": "YouTube Shorts", "ok": False, "error": str(e)})
        else:
            why = "add your YouTube API key in Shorts research"
            sources.insert(0, {"name": "YouTube Shorts", "ok": False, "error": why})
        d["sources"] = sources
        if any(s["ok"] for s in sources):
            d["updated"] = now.isoformat(timespec="seconds")
        self._save(d)
        self._run["step"] = "done"

    def _youtube(self, d: dict[str, Any], yt: YouTubeDataClient, now: datetime) -> None:
        since = (now - timedelta(days=SEARCH_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def look(q: str) -> list[dict[str, Any]]:
            ids = yt.search_shorts(q, published_after=since)
            return [T.flat(v) for v in yt.videos(ids)]

        live = d.setdefault("live", {})
        known = [t for t in self.trends() if not t.get("blocked")][:MAX_MEASURED]
        for t in known:
            self._run["step"] = f"measuring: {t['name']}"
            got = {v["id"]: v for v in look((t.get("queries") or [t["phrase"]])[0])}
            words = T._words(t["phrase"])
            vids = [v for v in got.values() if set(words) <= set(T._words(v["title"]))]
            row = live.setdefault(t["id"], {})
            hist = [*(row.get("history") or []), T.measure(vids, now)][-KEEP_READINGS:]
            stage, growth = T.judge(hist, t["stage"])
            row.update(history=hist, growth=growth, live_examples=T.examples(vids))
            # A format that lives on TikTok can be quiet on YouTube: that alone is no verdict
            if hist[-1]["channels"] >= T.MIN_CHANNELS or "YouTube Shorts" in t["platforms"]:
                row["stage"] = stage
                if hist[-1]["channels"] >= T.MIN_CHANNELS:
                    row["checked"] = now.date().isoformat()
        pool: dict[str, dict[str, Any]] = {}
        for q in T.LOOKS:
            self._run["step"] = f"looking for new formats: {q.removesuffix(' #shorts')}"
            pool |= {v["id"]: v for v in look(q)}
        taken = [str(t["phrase"]) for t in self.trends()]
        fresh = self._name(T.phrases(list(pool.values()), taken), now)
        fresh += self._spot(d, list(pool.values()), [*taken, *(f["phrase"] for f in fresh)], now)
        old = [t for t in d.get("found") or [] if t["id"] not in {f["id"] for f in fresh}]
        d["found"] = [*fresh, *old][:20]

    def _spot(
        self, d: dict[str, Any], pool: list[dict[str, Any]], known: list[str], now: datetime
    ) -> list[dict[str, Any]]:
        """Formats that share a way of telling, not a phrase: the local AI reads the week's most
        viewed titles and the trend news, and must point at the videos that prove it."""
        if self._llm is None or len(pool) < 20:
            return []
        self._run["step"] = "reading this week's viral Shorts for new ways to tell a story"
        top = sorted(pool, key=lambda v: -v["views"])[:70]
        news = [str(h.get("title") or "") for h in d.get("headlines") or []]
        try:
            resp = self._llm.complete(LLMRequest(
                system=T.EXPLAIN_SYSTEM, prompt=T.spot_prompt(top, news, known),
                json_schema=T.spot_schema(), max_tokens=2000))  # fmt: skip
            return T.spotted(top, json.loads(resp.text), known, now)
        except Exception as e:
            log.warning("couldn't look for new formats with %s: %s", self._llm.info.name, e)
            return []

    def _name(self, found: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
        if not found:
            return []
        if self._llm is not None:
            self._run["step"] = "working out why the new ones work"
            try:
                resp = self._llm.complete(LLMRequest(
                    system=T.EXPLAIN_SYSTEM, prompt=T.explain_prompt(found),
                    json_schema=T.explain_schema(), max_tokens=2200))  # fmt: skip
                return T.adopt(found, json.loads(resp.text), now)
            except Exception as e:
                log.warning("couldn't explain new trends with %s: %s", self._llm.info.name, e)
        return T.unread(found, now)

    # ------------------------------------------------------------ with a stream

    def make(
        self, project_id: str, key: str, seed: int, step: Callable[[str], None]
    ) -> str:
        """Makes one trend with this stream. key: the trend, or the form it is told in."""
        t = self.find(key)
        if self._studio.has_ai and not self.fixed(key, seed, project_id):
            return self._studio.make_script(project_id, key, t, seed, step)
        if key not in FORMS:
            raise NotFoundError("Start Ollama: this one needs an original script")
        return self._studio.make_trend(project_id, key, seed, "", step)

    def find(self, key: str) -> dict[str, Any] | None:
        """The trend behind a format; None for an original story."""
        if key == ORIGINAL:
            return None
        t = next((t for t in self.trends() if key in (t["id"], t.get("form"))), None)
        if t is None:
            raise NotFoundError("that trend is over")
        return t

    def fixed(self, key: str, seed: int, project_id: str) -> bool:
        """A purely visual gag with no story to write: made as it is, once. Another version of
        it gets a written script like everything else."""
        if key != "hold_on" or seed:
            return False
        return key in self._studio.trend_ideas(project_id)["ideas"]

