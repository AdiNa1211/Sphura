"""Boss ranking videos: one or more recordings in, one horizontal video out that ranks every boss
by how hard it was for this player.

SPHURA finds the fights, you look them over (names, who counts), then it cuts the video. Nothing
starts on its own. What was read of a recording is kept, so a second video starts at once."""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import numpy as np

from sphura.application.clips import shorts_folder
from sphura.application.filmgather import order_key
from sphura.application.studio import SURE_SPEECH
from sphura.domain.errors import ConflictError, NotFoundError, SphuraError
from sphura.domain.models import new_id
from sphura.infrastructure.media.ffmpeg.bossvideo import SPARSE_S, BossVideoFiles
from sphura.pipeline import bosslook, bosssound, bossvideo, bosswatch
from sphura.pipeline.bossvideo import Boss, Face, Fight, Quote
from sphura.pipeline.stage_layout import FULL, Rect, StageLayout
from sphura.ports.ai import ImageInput, LLMProvider, LLMRequest

log = logging.getLogger(__name__)
VERSION = 1  # bump when reading changes, so kept readings are redone
MIDDLE: Rect = (0.2, 0.0, 0.6, 1.0)  # of a horizontal picture: boss bars sit in the middle
LENGTHS = (5, 10, 15)
AT_ONCE = 8  # names the local model reads well in one go
WORKERS = 3
SAME = 0.8  # how alike two readings of one name are
TOLD, HEARD = 14, 12  # bosses whose lines and faces are looked for; lines offered for each
Step = Callable[[str, float], None]


class Stopped(Exception):
    pass


def _letters(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


def _alike(a: str, b: str) -> bool:
    x, y = _letters(a), _letters(b)
    return bool(x and y) and (x == y or SequenceMatcher(None, x, y).ratio() >= SAME)


def tidy(name: str) -> str:
    """A name as read from the screen, without stray marks around it."""
    s = re.sub(r"\s+", " ", re.sub(r"[^\w\s'\u2019,.&:\-]", " ", name)).strip(" .,-:'_")
    return s if len(_letters(s)) >= 3 else ""


class BossVideoService:
    def __init__(
        self,
        folder: Path,
        queries: Any,
        assets: Any,
        storage: Any,
        stages: Any,
        files: BossVideoFiles,
        sample: Callable[..., list[bytes]],
        llm: LLMProvider | None,
    ) -> None:
        self._folder, self._queries, self._assets = folder, queries, assets
        self._storage, self._stages, self._files = storage, stages, files
        self._sample, self._llm = sample, llm
        self._lock = threading.RLock()
        self._line: list[tuple[str, str]] = []  # (video, "read" | "make")
        self._stop: set[str] = set()
        self._thread: threading.Thread | None = None
        self.on_done: Callable[[str, bool], None] | None = None
        for v in self._all():  # SPHURA was closed while it worked on this one
            if v["status"] in ("reading", "making", "waiting"):
                v["status"] = "review" if v.get("bosses") else "failed"
                v["error"] = "SPHURA was closed before this was done. Start it again"
                self._save(v)

    # ------------------------------------------------------------ the videos

    def _file(self, vid: str) -> Path:
        if not re.fullmatch(r"[0-9a-f-]{8,40}", vid):
            raise NotFoundError("no such video")
        return self._folder / f"{vid}.json"

    def _load(self, vid: str) -> dict[str, Any]:
        try:
            v: dict[str, Any] = json.loads(self._file(vid).read_text(encoding="utf-8"))
            return v
        except (OSError, ValueError) as e:
            raise NotFoundError("no such video") from e

    def _save(self, v: dict[str, Any]) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        f = self._file(v["id"])
        with self._lock:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
            tmp.replace(f)

    def _all(self) -> list[dict[str, Any]]:
        out = []
        for f in self._folder.glob("*.json") if self._folder.is_dir() else []:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                log.warning("%s can't be read", f)
        return sorted(out, key=lambda v: -float(v["created"]))

    def everything(self) -> dict[str, Any]:
        return {"videos": [self._view(v) for v in self._all()], "ai": self._llm is not None,
                "lengths": LENGTHS}  # fmt: skip

    def get(self, vid: str) -> dict[str, Any]:
        return self._view(self._load(vid), full=True)

    def _view(self, v: dict[str, Any], full: bool = False) -> dict[str, Any]:
        shown = ("id", "name", "created", "status", "step", "progress", "error", "minutes",
                 "streams", "seconds", "title", "about")  # fmt: skip
        out = {k: v.get(k) for k in shown}
        out["ready"] = bool(v.get("file")) and Path(v["file"]).is_file()
        if full:
            out["bosses"] = self._table(v)
        return out

    def _table(self, v: dict[str, Any]) -> list[dict[str, Any]]:
        """The bosses for review, ranked as the video would rank them."""
        rows = v.get("bosses") or []
        if not rows:
            return []
        ranked = {b.name: b for b in self._ranked(v)}
        out = []
        for r in rows:
            b = ranked.get(r["name"])
            out.append({
                "key": r["key"], "name": r["name"], "use": r["use"], "won": r["won"],
                "tries": sum(f["boss"] == r["key"] for f in v["fights"]),
                "tier": b.tier if b else None, "rank": b.rank if b else None,
                "minutes": round(b.minutes, 1) if b else None,
                "counted": b.tries if b else 0,
                "closest": round(b.closest * 100) if b and b.closest < 1 else None,
            })  # fmt: skip
        return sorted(out, key=lambda r: (r["rank"] is None, r["rank"] or 0, r["name"]))

    def create(self, streams: list[str], minutes: int = 10) -> dict[str, Any]:
        names = {p.id: p.name for p in self._queries.list_projects(1000)}
        got = [s for s in dict.fromkeys(streams) if s in names]
        if not got:
            raise SphuraError("Pick at least one stream first")
        got.sort(key=lambda s: order_key(names[s]))
        game = self._game(got[0])
        v: dict[str, Any] = {
            "id": new_id(), "created": time.time(), "status": "waiting", "step": "Waiting",
            "progress": 0.0, "error": "", "minutes": self._length(minutes), "streams": [
                {"id": s, "name": names[s]} for s in got
            ], "name": names[got[0]] if len(got) == 1 else f"{game or 'Boss'} ranking",
            "game": game, "bosses": [], "fights": [], "file": "",
        }  # fmt: skip
        self._save(v)
        self._queue(v["id"], "read")
        return self.get(v["id"])

    @staticmethod
    def _length(minutes: Any) -> int:
        return min(LENGTHS, key=lambda x: abs(x - int(minutes)))

    def change(self, vid: str, d: dict[str, Any]) -> dict[str, Any]:
        """What you changed while looking it over: names, who counts, order, length."""
        v = self._load(vid)
        if v["status"] in ("reading", "making", "waiting"):
            raise ConflictError("SPHURA is working on this video right now")
        if "minutes" in d:
            v["minutes"] = self._length(d["minutes"])
        if d.get("name"):
            v["name"] = str(d["name"])[:120]
        by = {r["key"]: r for r in v["bosses"]}
        for x in d.get("bosses") or []:
            r = by.get(str(x.get("key")))
            if r is None:
                continue
            if name := tidy(str(x.get("name") or "")):
                r["name"] = name[:60]
            r["use"], r["won"] = bool(x.get("use", r["use"])), bool(x.get("won", r["won"]))
        if order := d.get("streams"):
            at = {s: i for i, s in enumerate(order)}
            v["streams"].sort(key=lambda s: at.get(s["id"], 99))
            v["fights"].sort(key=lambda f: (at.get(f["source"], 99), f["start_s"]))
        self._save(v)
        return self.get(vid)

    def make(self, vid: str) -> dict[str, Any]:
        v = self._load(vid)
        if v["status"] in ("reading", "making", "waiting"):
            raise ConflictError("SPHURA is working on this video right now")
        if len(self._ranked(v)) < 2:
            raise SphuraError("A ranking needs at least two bosses. Tick more, or add a stream")
        v.update(status="waiting", step="Waiting", progress=0.0, error="")
        self._save(v)
        self._queue(vid, "make")
        return self.get(vid)

    def again(self, vid: str) -> dict[str, Any]:
        """Look for the fights once more, after it failed or was stopped."""
        v = self._load(vid)
        if v["status"] in ("reading", "making", "waiting"):
            raise ConflictError("SPHURA is working on this video right now")
        v.update(status="waiting", step="Waiting", progress=0.0, error="")
        self._save(v)
        self._queue(vid, "read")
        return self.get(vid)

    def stop(self, vid: str) -> dict[str, Any]:
        with self._lock:
            waiting = any(x[0] == vid for x in self._line)
            self._line = [x for x in self._line if x[0] != vid]
            self._stop.add(vid)
        if waiting:
            v = self._load(vid)
            v.update(status="review" if v["bosses"] else "failed", error="Stopped", step="")
            self._save(v)
        return self.get(vid)

    def delete(self, vid: str) -> None:
        """Forget it. The finished video in your folder stays."""
        v = self._load(vid)
        if v["status"] in ("reading", "making", "waiting"):
            raise ConflictError("Stop it first")
        self._file(vid).unlink(missing_ok=True)
        shutil.rmtree(self._folder / vid, ignore_errors=True)

    def file_of(self, vid: str) -> Path:
        f = Path(self._load(vid).get("file") or "-")
        if not f.is_file():
            raise NotFoundError("This video isn't in its folder any more")
        return f

    # ------------------------------------------------------------ working

    def _queue(self, vid: str, what: str) -> None:
        with self._lock:
            self._stop.discard(vid)
            self._line.append((vid, what))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="boss-videos")
                self._thread.start()

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._line:
                    self._thread = None
                    return
                vid, what = self._line.pop(0)
            try:
                v = self._load(vid)
            except NotFoundError:
                continue
            v.update(status="reading" if what == "read" else "making", error="", progress=0.0)
            self._save(v)
            last = [0.0]

            def step(text: str, share: float, v: dict[str, Any] = v,
                     last: list[float] = last) -> None:  # fmt: skip
                if v["id"] in self._stop:
                    raise Stopped
                if text != v["step"] or time.time() - last[0] > 0.7:
                    v["step"], v["progress"] = text, round(min(max(share, 0), 1), 3)
                    last[0] = time.time()
                    self._save(v)

            ok = False
            try:
                (self._read if what == "read" else self._cut)(v, step)
                ok = True
                v["status"] = "review" if what == "read" else "done"
            except Stopped:
                v["status"], v["error"] = "review" if v["bosses"] else "failed", "Stopped"
            except SphuraError as e:
                v["status"], v["error"] = "review" if v["bosses"] else "failed", str(e)
            except Exception as e:
                log.exception("boss ranking video %s failed", vid)
                v["status"] = "review" if v["bosses"] else "failed"
                v["error"] = str(e) or type(e).__name__
            v["step"], v["progress"] = "", 1.0
            self._save(v)
            if self.on_done is not None and what == "make":
                self.on_done(v["name"], ok)

    # ------------------------------------------------------------ finding the fights

    def _source(self, project_id: str) -> tuple[Any, StageLayout, float]:
        found = self._assets.list_for_project(project_id)
        if not found:
            raise SphuraError("This stream has no recording")
        a = self._assets.get(found[0].id)
        if a is None or a.media_info is None or not Path(a.source_uri).is_file():
            raise SphuraError(
                f"The recording {Path(found[0].source_uri).name} can't be found. Reconnect its "
                "drive, or import the file once from where it is now"
            )
        v = a.media_info.primary_video
        return a, self._stages.of(a.id), v.display_width / max(v.display_height, 1)

    def _read(self, v: dict[str, Any], step: Step) -> None:
        n = len(v["streams"])
        rows: list[Fight] = []
        for i, s in enumerate(v["streams"]):
            tell = f"{s['name'][:60]}" + (f" ({i + 1} of {n})" if n > 1 else "")

            def told(text: str, x: float, i: int = i, tell: str = tell) -> None:
                step(f"{text}: {tell}", (i + x) / n)

            got = self._tries(s["id"], told)
            rows += [
                Fight(s["id"], g["name"] or f"Boss {g['group'] + 1} of {s['name'][:24]}",
                      g["start_s"], g["end_s"], g["low"], g["last"]) for g in got
            ]  # fmt: skip
        if not rows:
            raise SphuraError(
                "SPHURA found no boss fights here. It looks for a boss health bar in the middle of "
                "the screen, so games without one can't be ranked"
            )
        one: list[str] = []  # the same boss, read a little differently in another stream
        votes = Counter(r.boss for r in rows)
        for name, _ in votes.most_common():
            if not any(_alike(name, x) for x in one):
                one.append(name)
        for r in rows:
            r.boss = next(x for x in one if x == r.boss or _alike(r.boss, x))
        joined = bosswatch.phases(
            [bosswatch.Phase(r.source, r.boss, r.start_s, r.end_s, r.low, r.last) for r in rows]
        )
        fights: list[Fight] = []
        for r in rows:
            boss, last = joined[r.boss], fights[-1] if fights else None
            if (last is not None and last.source == r.source and last.boss == boss
                    and joined[r.boss] == boss and r.start_s - last.end_s < bosswatch.PHASE_S
                    and last.last <= bosswatch.EMPTIED and last.low <= bosswatch.EMPTIED
                    and v_phase(last, r, rows)):  # fmt: skip
                last.end_s, last.low, last.last = r.end_s, r.low, r.last
                continue
            fights.append(Fight(r.source, boss, r.start_s, r.end_s, r.low, r.last))
        step("Checking who was beaten", 0.99)
        won = self._outcomes(fights)
        names = list(dict.fromkeys(f.boss for f in fights))
        v["bosses"] = [
            {"key": f"b{i}", "name": x, "use": True, "won": won.get(x, True)}
            for i, x in enumerate(names)
        ]
        key = {x: f"b{i}" for i, x in enumerate(names)}
        v["fights"] = [{**f.to_dict(), "boss": key[f.boss]} for f in fights]

    def _tries(self, project_id: str, step: Step) -> list[dict[str, Any]]:
        """Every try of one recording, with names. Kept with the stream's other findings."""
        a, layout, aspect = self._source(project_id)
        kept = self._storage.artifact_path(project_id, "analysis", "boss_tries.json")
        try:
            d = json.loads(kept.read_text(encoding="utf-8"))
            if d["version"] == VERSION and d["asset"] == a.id and (d["named"] or not self._llm):
                rows: list[dict[str, Any]] = d["tries"]
                return rows
        except (OSError, ValueError, KeyError):
            pass
        area = MIDDLE if layout == FULL else layout.game
        size = bosswatch.FIND_W, _even(bosswatch.FIND_W * area[3] / (area[2] * aspect))
        dur = max(a.media_info.duration_s, 1.0)
        near = self._files.spacing(a.source_uri) <= SPARSE_S

        def look(box: Rect, w: int, h: int, a0: float, a1: float, text: str) -> Any:
            if near:
                yield from ((t, g) for t, g in self._watchful(
                    self._files.key_frames(a.source_uri, box, w, h), dur, a0, a1, text, step
                ))  # fmt: skip
                return
            for at in range(0, int(dur), 120):  # few key frames: every other second is decoded
                step(text, a0 + (a1 - a0) * at / dur)
                yield self._files.frames(a.source_uri, at, min(120, dur - at), 0.5, box, w, h)

        finder = bosswatch.Finder()
        for _, g in look(area, *size, 0.0, 0.42, "Looking for the boss health bar"):
            finder.feed(g)
        places = finder.places()
        tries: list[bosswatch.Try] = []
        if places:
            top, height = bosswatch.window(places)
            strip = (area[0], area[1] + area[3] * top, area[2], area[3] * height)
            w = bosswatch.READ_W
            h = _even(w * strip[3] / (strip[2] * aspect))
            times: list[float] = []
            seen: list[Any] = []
            for t, g in look(strip, w, h, 0.42, 0.84, "Reading every try"):
                times += t
                seen.append(g.copy())
            step("Telling the bosses apart", 0.85)
            got = bosswatch.watch(np.array(times, np.float32), np.concatenate(seen), places, top,
                                  height)  # fmt: skip
            tries = got.tries
        named = True
        if tries:
            named = self._names(project_id, tries, step)
            group: dict[str, int] = {}  # one name read in two groups is one boss
            same: dict[int, int] = {}
            for q in sorted(tries, key=lambda q: -len(q.frames)):
                if q.name and q.group not in same:
                    known = next((n for n in group if _alike(n, q.name)), None)
                    same[q.group] = group.setdefault(known or q.name, q.group)
            if any(a != b for a, b in same.items()):
                names = {b: next(n for n, g in group.items() if g == b) for b in same.values()}
                own = {q.start_s: q.name for q in tries}
                tries = got.joined(same)
                for q in tries:
                    q.name = own.get(q.start_s) or names.get(q.group, "")
        rows = [q.to_dict() for q in tries]
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({
            "version": VERSION, "asset": a.id, "named": named, "tries": rows,
            "places": [p.to_dict() for p in places],
        }, ensure_ascii=False), encoding="utf-8")  # fmt: skip
        return rows

    @staticmethod
    def _watchful(frames: Any, dur: float, a0: float, a1: float, text: str, step: Step) -> Any:
        for t, g in frames:
            step(text, a0 + (a1 - a0) * t[-1] / dur)
            yield t, g

    def _names(self, project_id: str, tries: list[bosswatch.Try], step: Step) -> bool:
        """Reads each group's name. Tries of one group whose own lettering reads differently are
        told apart here, so two bosses with similar names don't end up as one."""
        if self._llm is None:
            return False
        tmp = self._storage.temp_dir(project_id)
        tmp.mkdir(parents=True, exist_ok=True)
        png = tmp / "boss_name.png"
        step("Reading the bosses' names", 0.88)
        seen = [q for q in tries if q.look is not None]
        groups = sorted({q.group for q in seen})
        best = [max((q for q in seen if q.group == g), key=lambda q: len(q.frames)) for g in groups]
        told = self._read_names([
            self._files.picture(q.look, png) for q in seen if q.look is not None
        ])  # fmt: skip
        by = {id(q): name for q, name in zip(seen, told, strict=True)}
        read = {g: by[id(q)] for g, q in zip(groups, best, strict=True)}
        for q in tries:
            q.name = read.get(q.group, "")
        for q in seen:
            name = by[id(q)]
            if name and not _alike(name, q.name):
                # Alone against its group, a reading counts when it is quite another name
                far = SequenceMatcher(None, _letters(name), _letters(q.name)).ratio() < 0.5
                known = next((x for x in read.values() if _alike(x, name)), None)
                if known or not q.name or (far and len(_letters(name)) >= 5):
                    q.name = known or name
        png.unlink(missing_ok=True)
        return True

    def _read_names(self, pictures: list[bytes]) -> list[str]:
        assert self._llm is not None
        out: list[str] = []
        for i in range(0, len(pictures), AT_ONCE):
            part = pictures[i : i + AT_ONCE]
            names = [""] * len(part)
            try:
                got = json.loads(self._llm.complete(LLMRequest(
                    system="You read video game screenshots exactly, letter by letter. You never "
                    "guess.",
                    prompt=f"{len(part)} pictures. Each shows the health bar of a game boss with "
                    "the boss's name written right above or below the bar. For each, in order: "
                    "name = that name exactly as written, or empty when no name is there.",
                    images=[ImageInput(0.0, p, f"Picture {k + 1}") for k, p in enumerate(part)],
                    max_tokens=60 * len(part) + 100, temperature=0.0,
                    json_schema={"type": "object", "properties": {"names": {
                        "type": "array", "items": {"type": "string"}}}, "required": ["names"]},
                )).text)["names"]  # fmt: skip
                names = ([tidy(str(x)) for x in got] + names)[: len(part)]
            except Exception as e:  # unread names can be typed in while looking it over
                log.warning("couldn't read the bosses' names: %s", e)
            out += names
        return out

    def _outcomes(self, fights: list[Fight]) -> dict[str, bool]:
        """Whether each boss was beaten: what the screen says after its last fight, or how much
        health it had left. One with rematches later on was beaten."""
        bosses = bossvideo.bosses_of(fights, {})
        last = {b.name: b.fights[-1] for b in bosses}
        out = {b: f.last <= 0.3 or f.low <= 0.2 for b, f in last.items()}
        tries = Counter(f.boss for f in fights)
        out |= {b.name: True for b in bosses if b.tries < tries[b.name]}
        if self._llm is None:
            return out
        items = [(b.name, last[b.name]) for b in bosses if b.tries == tries[b.name]]
        sources = {f.source: self._source(f.source) for _, f in items}

        def after(f: Fight) -> Any:
            a, layout, _ = sources[f.source]
            x, y, w, h = layout.game
            return self._sample(a.source_uri, [f.end_s + d for d in (1.0, 3.0, 5.5)], 560,
                                (x, y, x + w, y + h))  # fmt: skip

        for i in range(0, len(items), 4):
            part = items[i : i + 4]
            try:
                with ThreadPoolExecutor(WORKERS) as pool:
                    looks = list(pool.map(after, [f for _, f in part]))
                images = [ImageInput(f.end_s, s, f"Fight {k + 1}")
                          for k, (_, f) in enumerate(part) for s in looks[k]]  # fmt: skip
                got = json.loads(self._llm.complete(LLMRequest(
                    system="You judge what video game screenshots show. You never guess.",
                    prompt=f"{len(part)} boss fights, three pictures each, from the seconds right "
                    "after the fight ended. For each fight, in order: result = \"won\" when the "
                    "screen says the boss fell, or shows it dying or a reward; \"lost\" "
                    "when the player's character lies dead, the screen goes dark or red, or a "
                    "death or loading screen shows; else \"unclear\".",
                    images=images, max_tokens=200, temperature=0.0,
                    json_schema={"type": "object", "properties": {"results": {
                        "type": "array", "items": {"enum": ["won", "lost", "unclear"]}}},
                        "required": ["results"]},
                )).text)["results"]  # fmt: skip
                for (b, _), r in zip(part, got, strict=False):
                    if r in ("won", "lost"):
                        out[b] = r == "won"
            except Exception as e:
                log.warning("couldn't see who was beaten: %s", e)
        return out

    # ------------------------------------------------------------ cutting

    def _ranked(self, v: dict[str, Any]) -> list[Boss]:
        by = {r["key"]: r for r in v["bosses"]}
        fights = []
        for f in v["fights"]:
            r = by[f["boss"]]
            if r["use"]:
                fights.append(Fight.from_dict({**f, "boss": r["name"]}))
        won: dict[str, bool] = {}
        for r in v["bosses"]:  # two rows with one name are one boss
            won[r["name"]] = won.get(r["name"], False) or r["won"]
        return bossvideo.bosses_of(fights, won) if fights else []

    def _cut(self, v: dict[str, Any], step: Step) -> None:
        bosses = self._ranked(v)
        ids = {f.source for b in bosses for f in b.fights}
        streams, layouts = {}, {}
        for s in ids:
            a, layout, aspect = self._source(s)
            streams[s] = {"uri": a.source_uri, "aspect": aspect, "game": list(layout.game),
                          "cam": list(layout.cam) if layout.cam else None}  # fmt: skip
            layouts[s] = (a, layout)
        cams = {s: x["cam"] is not None for s, x in streams.items()}
        step("Finding your reactions", 0.01)
        faces, centre = self._faces(
            bosses, layouts, lambda x: step("Finding your reactions", 0.08 * x)
        )
        busy = set()
        for s, x in streams.items():
            x["who"] = round(centre.get(s, 0.5), 3)
            own = [f for b in bosses for f in b.fights if f.source == s]
            if x["cam"] is None and self._busy_left(x["uri"], layouts[s][1].game, own):
                busy.add(s)
        step("Picking what you said", 0.09)
        quotes = self._quotes(bosses)
        edit = bossvideo.plan(bosses, quotes, faces, cams, v["minutes"])
        fights = [f for b in bosses for f in b.fights]
        todo = [f for f in bossvideo.used(edit, fights) if not f.exact]
        self._exact(todo, layouts, lambda x: step("Finding the exact hits", 0.12 + 0.08 * x))
        known = {(f.source, f.start_s): f for f in todo}
        for x in v["fights"]:  # another cut of this video needn't look again
            if f := known.get((x["source"], x["start_s"])):
                x["end_s"], x["exact"] = f.end_s, True
        self._save(v)
        edit = bossvideo.plan(bosses, quotes, faces, cams, v["minutes"])
        work = self._folder / v["id"]
        step("Taking the bosses' pictures", 0.21)
        pictures = self._pictures(bosses, streams, work / "pictures")
        table = [{"name": b.name, "tier": b.tier} for b in bosses]
        d = edit.to_dict()
        for x in d["shots"]:
            if x["src"] in busy:
                x["tag_x"] = -56
        pieces = self._files.render(
            d,
            table,
            streams,
            pictures,
            work / "shots",
            lambda x: step("Cutting the video", 0.22 + 0.6 * x),
        )
        step("Collecting the sound", 0.83)

        def heard(s: dict[str, Any]) -> Any:
            live = s["d"] - (s.get("freeze") or 0)
            return self._files.sound(streams[s["src"]]["uri"], s["t"], live)

        with ThreadPoolExecutor(WORKERS) as pool:
            sounds = list(pool.map(heard, d["shots"]))
        sound = bosssound.mix(d, sounds, lambda x: step("Writing the music", 0.87 + 0.08 * x))
        step("Putting it together", 0.96)
        title, about = bossvideo.describe(bosses, edit, v["game"])
        folder = shorts_folder(v["name"])
        out = _free(folder / f"{re.sub(r'[^A-Za-z0-9 -]+', '', title).strip()[:80]}.mp4")
        self._files.join(pieces, sound, work, out)
        out.with_suffix(".txt").write_text(f"{title}\n\n{about}\n", encoding="utf-8")
        v.update(file=str(out), title=title, about=about, seconds=round(edit.at, 1))
        for p in pieces[0].parent.glob("*.*"):  # gigabytes, and quick to make again
            if p.suffix in (".ts", ".ass"):
                p.unlink(missing_ok=True)

    def _exact(self, fights: list[Fight], layouts: dict[str, Any],
               step: Callable[[float], None]) -> None:  # fmt: skip
        """The moment the bar goes, to an eighth of a second: key frames are seconds apart."""
        done = 0

        def one(f: Fight) -> None:
            nonlocal done
            a, layout = layouts[f.source]
            v = a.media_info.primary_video
            aspect = v.display_width / max(v.display_height, 1)
            area = MIDDLE if layout == FULL else layout.game
            try:
                d = json.loads(self._storage.artifact_path(f.source, "analysis", "boss_tries.json")
                               .read_text(encoding="utf-8"))  # fmt: skip
                places = [bosswatch.Place.from_dict(p) for p in d["places"]]
                top, height = bosswatch.window(places)
                strip = (area[0], area[1] + area[3] * top, area[2], area[3] * height)
                w = bosswatch.READ_W
                t, g = self._files.frames(a.source_uri, f.end_s - 2, 7, 8, strip, w,
                                          _even(w * strip[3] / (strip[2] * aspect)))  # fmt: skip
                end = bosswatch.gone(np.array(t, np.float32), g, places, top, height)
                if end is not None:
                    f.end_s = end
            except (SphuraError, OSError, ValueError, KeyError):
                log.warning("the end of a fight couldn't be read closely", exc_info=True)
            f.exact = True
            done += 1
            step(done / max(len(fights), 1))

        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(one, fights))

    def _faces(self, bosses: list[Boss], layouts: dict[str, Any],
               step: Callable[[float], None],
               ) -> tuple[dict[str, list[Face]], dict[str, float]]:  # fmt: skip
        """The strongest reactions after losses and wins: how much the player moves, as long as
        the face stays in the picture. And where the player usually is, across each camera."""
        jobs: list[tuple[Boss, int, Fight, bool]] = []
        for b in bosses[:TOLD]:
            lost = sorted(range(len(b.losses)), key=lambda i: b.losses[i].low)[: 10 if b.rank == 1
                                                                               else 6]  # fmt: skip
            jobs += [(b, i + 1, b.fights[i], False) for i in lost]
            if b.won:
                jobs.append((b, b.tries, b.fights[-1], True))
        jobs = [j for j in jobs if layouts[j[2].source][1].cam is not None]
        done = 0

        def one(j: tuple[Boss, int, Fight, bool]) -> Any:
            nonlocal done
            _, _, f, win = j
            a, layout = layouts[f.source]
            try:
                t, g = self._files.frames(a.source_uri, f.end_s - 1, 9 if win else 7, 4, layout.cam,
                                          64, 48)  # fmt: skip
            except SphuraError:
                return None
            finally:
                done += 1
                step(done / max(len(jobs), 1))
            return t, g.astype(np.float32)

        with ThreadPoolExecutor(WORKERS) as pool:
            seen = list(pool.map(one, jobs))
        usual: dict[str, Any] = {}
        centre: dict[str, float] = {}
        for s in {j[2].source for j in jobs}:
            own = [x[1] for j, x in zip(jobs, seen, strict=True)
                   if j[2].source == s and x is not None and len(x[1])]  # fmt: skip
            if own:
                every = np.concatenate(own)
                mid = np.median(every, axis=0)
                moved = np.abs(every - mid).mean(axis=0)
                centre[s] = _centre(moved)
                parts = [moved > 0.3 * np.percentile(moved, 98), moved > np.percentile(moved, 55)]
                usual[s] = mid, [(p, float(np.median(present(every, mid, p)))) for p in parts]
        out: dict[str, list[Face]] = {}
        for (b, n, f, win), x in zip(jobs, seen, strict=True):
            if x is None or len(x[1]) < 12 or f.source not in usual:
                continue
            t, g = x
            mid, ((body, most), (around, often)) = usual[f.source]
            here = (present(g, mid, body) > 0.85 * most) & (
                present(g, mid, around) > 0.95 * often
            )
            move = np.abs(np.diff(g, axis=0)).mean(axis=(1, 2))
            worth = [move[i : i + 7].mean() * here[i : i + 8].mean() ** 2
                     for i in range(2, len(move) - 7)]  # fmt: skip
            best = int(np.argmax(worth)) + 2
            power = float(worth[best - 2]) * (1.15 if win else 1.0)
            if power > 1.5:
                out.setdefault(b.name, []).append(
                    Face(f.source, t[best], n, power, centre[f.source])
                )
        for k in out:
            out[k].sort(key=lambda q: -q.power)
        return out, centre

    def _busy_left(self, uri: str, area: Any, fights: list[Fight]) -> bool:
        """Whether the stream shows something of its own where the small label would go: lines that
        stay in the top left corner through different fights."""
        k = max(1, len(fights) // 8)

        def one(f: Fight) -> Any:
            try:
                _, g = self._files.frames(uri, f.start_s + 5, 0.3, 10, area, 320, 180)
            except SphuraError:
                return None
            return g[0].astype(np.float32) if len(g) else None

        with ThreadPoolExecutor(WORKERS) as pool:
            seen = [x for x in pool.map(one, fights[::k]) if x is not None]
        if len(seen) < 3:
            return False
        lines = np.abs(np.diff(np.median(np.stack(seen), axis=0), axis=1))[:60]
        return bool((lines[:, :100] > 40).mean() > 0.004 + 2 * (lines[:, -100:] > 40).mean())

    def _quotes(self, bosses: list[Boss]) -> dict[str, list[Quote]]:
        """What the player said around those fights, picked by the AI from the transcript. It only
        chooses: every line is the transcript's own."""
        if self._llm is None:
            return {}
        spoken: dict[str, list[dict[str, Any]]] = {}
        out: dict[str, list[Quote]] = {}
        for b in bosses[: TOLD + 6]:
            lines: list[tuple[str, float, float, str]] = []
            for f in b.fights:
                if f.source not in spoken:
                    spoken[f.source] = self._said(f.source)
                lines += [
                    (f.source, x["start"], x["end"], x["text"])
                    for x in spoken[f.source]
                    if f.end_s - 12 < x["start"] < f.end_s + 14
                    and 3 <= len(x["text"].split()) <= 14 and 0.7 < x["end"] - x["start"] < 6
                ]  # fmt: skip
            lines = list({x[3].lower(): x for x in lines}.values())
            if not lines:
                continue
            k = max(1, len(lines) // (HEARD * 3))
            lines = lines[::k][: HEARD * 3]
            want = 3 if b.rank == 1 else 2 if b.tier in "SA" else 1
            try:
                got = json.loads(self._llm.complete(LLMRequest(
                    system="You pick lines for a funny gaming video. You never change them.",
                    prompt=f"A player fought the boss {b.name} {b.tries} times. These are things "
                    "they said right around losing or winning, from an automatic transcript:\n"
                    + "\n".join(f"{i}: {x[3]}" for i, x in enumerate(lines))
                    + f"\nPick up to {want} that show frustration, disbelief, a joke or joy and "
                    "make sense without context. Skip garbled lines, thanks to viewers, names of "
                    "viewers and small talk. pick = its number. english = its meaning in plain "
                    "English when it isn't English, else empty. Pick none when nothing fits.",
                    max_tokens=300, temperature=0.2,
                    json_schema={"type": "object", "properties": {"lines": {"type": "array",
                        "items": {"type": "object", "properties": {"pick": {"type": "integer"},
                        "english": {"type": "string"}}, "required": ["pick", "english"]}}},
                        "required": ["lines"]},
                )).text)["lines"]  # fmt: skip
            except Exception as e:
                log.warning("couldn't pick lines for %s: %s", b.name, e)
                continue
            for x in got[:want]:
                i = int(x.get("pick", -1))
                if 0 <= i < len(lines):
                    src, a, z, text = lines[i]
                    line = text.strip().strip("\"'").rstrip(".")
                    mean = str(x.get("english") or "").strip()
                    if _alike(mean, line):
                        mean = ""
                    out.setdefault(b.name, []).append(Quote(src, a, z, line.upper(), mean[:90]))
        return out

    def _said(self, project_id: str) -> list[dict[str, Any]]:
        """The transcript in sentences with their times."""
        try:
            t = self._queries.transcript(project_id)
        except NotFoundError:
            return []
        out = []
        for x in t.segments:
            if x.text.strip() and x.confidence >= SURE_SPEECH:
                a = x.words[0].start_s if x.words else x.start_s
                z = x.words[-1].end_s if x.words else x.end_s
                out.append({"start": a, "end": z, "text": x.text.strip()})
        return out

    def _game(self, project_id: str) -> str:
        try:
            return str(self._queries.game_profile(project_id).name)
        except NotFoundError:
            return ""

    def _pictures(self, bosses: list[Boss], streams: dict[str, dict[str, Any]],
                  folder: Path) -> dict[int, Path]:  # fmt: skip
        """A picture of each boss for the list: the clearest of a few moments of its fights."""
        folder.mkdir(parents=True, exist_ok=True)
        need = {i for i, *_ in bosslook.tiles([{"tier": b.tier} for b in bosses])} | {0}

        def one(i: int) -> tuple[int, Path] | None:
            b = bosses[i]
            out = folder / f"{re.sub(r'[^a-z0-9]+', '-', b.name.lower()).strip('-') or i}.png"
            if out.is_file():
                return i, out
            looks = []
            for f in {id(f): f for f in (b.fights[0], b.fights[-1])}.values():
                d = f.end_s - f.start_s
                looks += [(f, f.start_s + d * x) for x in (0.05, 0.3, 0.6)]
            best: tuple[float, Fight, float] | None = None
            for f, t in looks:
                s = streams[f.source]
                box = _square(s["game"], s["aspect"])
                try:
                    _, g = self._files.frames(s["uri"], t, 0.2, 10, box, 96, 96)
                except SphuraError:
                    continue
                if not len(g):
                    continue
                x = g[0].astype(np.float32)
                light = float(x.mean())
                mid = x[8:72, 20:76]
                sharp = float(np.abs(np.diff(mid, axis=0)).mean() + np.abs(np.diff(mid)).mean())
                value = min(sharp, 30) * (1 if 45 < light < 190 else 0.4)
                if best is None or value > best[0]:
                    best = value, f, t
            if best is None:
                return None
            _, f, t = best
            s = streams[f.source]
            try:
                self._files.still(s["uri"], t, _square(s["game"], s["aspect"]), (620, 620), out)
            except SphuraError:
                return None
            return i, out

        with ThreadPoolExecutor(WORKERS) as pool:
            return dict(x for x in pool.map(one, sorted(need)) if x is not None)


def v_phase(last: Fight, now: Fight, rows: list[Fight]) -> bool:
    """Whether two bars in a row are phases: their names differ on screen. The same name again
    after its bar was emptied is a new try."""
    before = next((r for r in rows if r.source == last.source and r.end_s == last.end_s), None)
    return before is not None and before.boss != now.boss


def _even(x: float) -> int:
    return max(2, int(x) // 2 * 2)


def _square(area: list[float], aspect: float) -> Rect:
    """The square in the upper middle of the game: where a boss stands, without the bars."""
    x, y, w, h = area
    ph = h * 0.74
    pw = min(ph / aspect, w)
    ph = pw * aspect
    return (x + (w - pw) / 2, y + (h - ph) * 0.35, pw, ph)


def _free(path: Path) -> Path:
    n, out = 1, path
    while out.exists():
        n += 1
        out = path.with_name(f"{path.stem} {n}{path.suffix}")
    return out


def _centre(move: Any) -> float:
    """The middle of the movement across a picture, 0 to 1."""
    over = np.cumsum(np.clip(move - np.median(move), 0, None).sum(axis=0))
    if over[-1] <= 0:
        return 0.5
    return (int(np.searchsorted(over, over[-1] / 2)) + 0.5) / len(over)


def present(g: Any, usual: Any, lively: Any) -> Any:
    """How much each small camera frame looks like the player's usual pose, over the part of the
    picture that moves at all."""
    a, m = g[:, lively], usual[lively]
    m = (m - m.mean()) / (m.std() + 1e-3)
    return ((a - a.mean(axis=1, keepdims=True)) * m).mean(axis=1) / (a.std(axis=1) + 4)
