"""Auto-make: when an analysis finishes, cut and render the top planned Shorts so they
wait in the Shorts tab for review. Off unless the user turns it on. Never publishes."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from sphura.application.clips import shorts_folder
from sphura.pipeline.lore import GAMES
from sphura.pipeline.trending import detect_game

log = logging.getLogger(__name__)

DEFAULT = {"enabled": False, "count": 3}
VERSION = 2  # settings saved before story ideas replaced raw clips are switched off once


class AutoMakeService:
    def __init__(self, data_dir: Path, clips: Any, queries: Any) -> None:
        self._file = data_dir / "automake.json"
        self._clips = clips
        self._queries = queries

    def settings(self) -> dict[str, Any]:
        try:
            s = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            s = {}
        if s.get("v") != VERSION:
            s.pop("enabled", None)
        return {**DEFAULT, **{k: s[k] for k in DEFAULT if k in s}}

    def save(self, enabled: bool, count: int) -> dict[str, Any]:
        s = {"enabled": bool(enabled), "count": max(1, min(int(count), 6)), "v": VERSION}
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps(s), encoding="utf-8")
        return s

    def after_analysis(self, project_id: str) -> None:
        if self.settings()["enabled"]:
            threading.Thread(target=self._make, args=(project_id,), daemon=True,
                             name=f"automake-{project_id[:8]}").start()  # fmt: skip

    def _make(self, project_id: str) -> None:
        """Top plans not made yet, each in its first (best-fitting) version."""
        try:
            name = self._queries.project(project_id).name
            game = detect_game(name) or ""
            made = {(c.publish.get("plan") or {}).get("story")
                    for c, _ in self._queries.clips(project_id)}  # fmt: skip
            out = shorts_folder(name) / "stories"
            todo = [p for p in self._clips.plans(project_id, game) if p.key not in made]
            for plan in todo[: self.settings()["count"]]:
                clip = self._clips.make_plan(project_id, plan, plan.variants[0],
                                             GAMES.get(game, {}).get("name"))  # fmt: skip
                self._clips.render([clip], out / plan.format)
        except Exception:
            log.exception("auto-make for %s failed", project_id)
