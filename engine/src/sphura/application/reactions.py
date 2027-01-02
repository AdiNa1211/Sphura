"""Moments to post: the streamer's own lines with what the game did to him, across every stream.

Finding them reads only what the analysis saved. The local AI, when it runs, sorts out the ones
that need explaining and translates Hindi lines. Nothing starts on its own."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np

from sphura.application.boss_videos import present
from sphura.application.filmmaker import LEVEL_DB
from sphura.domain.errors import ConflictError, NotFoundError, SphuraError
from sphura.domain.models import Clip, TextOverlay
from sphura.pipeline import filmlook, reactions
from sphura.pipeline.film import Piece
from sphura.pipeline.reactions import Moment, Said
from sphura.pipeline.stage_layout import FULL, StageLayout
from sphura.ports.ai import ImageInput, LLMProvider, LLMRequest

log = logging.getLogger(__name__)
FORMAT = "said:moment"
SHOWN, PER_STREAM = 60, 8  # moments listed; most of one stream
BEST_OF_ONE = 2  # when SPHURA chooses, no stream fills the batch
ASK = 3  # the AI looks at this many times what is wanted
QUIET_S, REST_S = 1.8, 0.6  # a silence longer than this is cut down to a breath
READ_S = 2.2  # most a caption stays
BLACK, FALL_S = 7.0, 5.0  # how dark a loading screen is; how long before it he died
LOUD_DB = -17.0
FACE_S = 2.4  # how long the face has the screen
MADE_UP = re.compile(r"^(?:Film|Lore|Reel) \u00b7 ")
Step = Callable[[str], None]

SYSTEM = (
    "You choose clips from a gaming livestream for YouTube Shorts and Instagram Reels. You get "
    "what the streamer said, with seconds, whether he died, and frames. A good clip is funny or "
    "tense for a stranger within three seconds: he claims something and the game proves him "
    "wrong, he panics, he denies what happened. Talk about settings, chat, subscribers or where "
    "to go next is bad. Lines are speech recognition: if they make no sense, score low. Never "
    "invent anything that the lines and frames don't show."
)
SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["score", "line", "hook", "english"], "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
        "line": {"type": "integer"},
        "hook": {"type": "string"},
        "english": {"type": "array", "items": {"type": "string"}}}}  # fmt: skip


class ReactionService:
    def __init__(
        self, folder: Path, queries: Any, events: Any, clips: Any, repo: Any, stages: Any,
        files: Any, sample: Callable[..., list[bytes]], llm: LLMProvider | None,
    ) -> None:  # fmt: skip
        self._file, self._queries, self._events = folder / "reactions.json", queries, events
        self._clips, self._repo, self._stages = clips, repo, stages
        self._files, self._sample, self._llm = files, sample, llm
        self._found: dict[str, tuple[Any, list[Moment]]] = {}
        self._lock = threading.Lock()
        self._choosing: dict[str, Any] = {}
        self.submit: Callable[[list[tuple[str, str, str]]], Any] | None = None

    # ------------------------------------------------------------ finding

    def _asset(self, project_id: str) -> Any:
        pool = [a for a in self._queries.assets(project_id)
                if a.media_info is not None and a.media_info.video]  # fmt: skip
        if not pool:
            raise NotFoundError("This stream has no recording")
        return pool[0]

    def moments(self, project_id: str) -> list[Moment]:
        """The moments of one stream, best first; none when it wasn't analysed."""
        try:
            asset = self._asset(project_id)
            died = self._events.cached(project_id)
            stamp = (asset.id, id(died), self._queries.transcript_version(project_id))
            if (hit := self._found.get(project_id)) and hit[0] == stamp:
                return hit[1]
            t = self._queries.transcript(project_id)
            tl = self._queries.signals(project_id)
        except NotFoundError:
            return []
        deaths = [d.start_s for d in (died[0].get(asset.id, []) if died else [])]
        said = [Said(s.start_s, s.end_s, s.text.strip(), s.confidence, s.language or "en",
                     [(w.text, w.start_s, w.end_s) for w in s.words])
                for s in t.segments if s.text.strip()]  # fmt: skip
        f = tl.features
        got = reactions.find(said, deaths, f.get("loud_rel_db"), f.get("brightness"), tl.hop_s,
                             asset.media_info.duration_s)  # fmt: skip
        self._found[project_id] = (stamp, got)
        return got

    def _streams(self) -> dict[str, str]:
        return {p.id: p.name for p in self._queries.list_projects(1000)
                if not MADE_UP.match(p.name)}  # fmt: skip

    def everything(self, project_id: str | None = None) -> dict[str, Any]:
        names = self._streams()
        checked, made = self._checked(), self._made()
        rows = []
        unread = 0
        for pid, name in names.items():
            if project_id and pid != project_id:
                continue
            got = self.moments(pid)
            unread += not got
            for m in got[:PER_STREAM]:
                rows.append(self._view(pid, name, m, checked, made))
        rows.sort(key=lambda r: -r["score"])
        with self._lock:
            busy = dict(self._choosing)
        return {"moments": rows[:SHOWN], "ai": self._llm is not None, "choosing": busy,
                "streams": len(names), "unread": unread}  # fmt: skip

    def _view(self, pid: str, name: str, m: Moment, checked: dict[str, Any],
              made: set[tuple[str, str]]) -> dict[str, Any]:  # fmt: skip
        c = checked.get(f"{pid}:{m.id}") or {}
        look = checked.get(f"seen:{pid}:{m.id}")
        score = m.score if not c else m.score * 0.3 + c["score"] * 0.4
        if look:  # a face that says nothing makes a dull Short
            score += 0.5 * float(np.clip(look["lively"] - 1.5, -1.0, 1.5))
            if m.kind == "shock" and look["fell"] is None and not c:
                score -= 0.8  # surprised by something a stranger wouldn't notice
        return {"project_id": pid, "stream": name, "id": m.id, "kind": m.kind,
                "asset": self._asset(pid).id, "quote": reactions.polite(c.get("quote") or m.quote),
                "hook": c.get("hook") or m.hook, "a": m.a, "b": m.b, "at": round(m.turn, 1),
                "seconds": round(m.b - m.a), "swears": m.swears,
                "died": m.fell is not None or bool(look and look["fell"]),
                "score": round(score, 2), "checked": c.get("score"), "seen": bool(look),
                "lines": [reactions.polite(x.text) for x in m.lines][:6],
                "made": (pid, m.id) in made}  # fmt: skip

    def _made(self) -> set[tuple[str, str]]:
        out = set()
        for clip, _, _ in self._repo.shelf(None):
            if s := clip.publish.get("said"):
                out.add((clip.project_id, str(s.get("id"))))
        return out

    def moment(self, project_id: str, key: str) -> Moment:
        m = next((m for m in self.moments(project_id) if m.id == key), None)
        if m is None:
            raise NotFoundError("That moment is no longer there. Open the page again")
        return m

    # ------------------------------------------------------------ the AI's look

    def _checked(self) -> dict[str, Any]:
        try:
            got: dict[str, Any] = json.loads(self._file.read_text(encoding="utf-8"))
            return got
        except (OSError, ValueError):
            return {}

    def _check(self, pid: str, m: Moment) -> dict[str, Any] | None:
        """The AI's opinion of one moment, kept. What it writes is used only when it fits."""
        assert self._llm is not None
        m, _ = self._look(pid, m)
        key = f"{pid}:{m.id}"
        if hit := self._checked().get(key):
            return dict(hit)
        uri = self._asset(pid).source_uri
        times = [m.a + 1, m.at, m.turn + 0.5, m.b - 0.7]
        try:
            shots = self._sample(uri, times, 420)
            fell = "He doesn't clearly die."
            if m.fell is not None:
                fell = f"He dies at {m.fell - m.a:.0f}s."
            told = "\n".join(f"{i}. [{x.a - m.a:.0f}s] {x.text}" for i, x in enumerate(m.lines))
            got = json.loads(self._llm.complete(LLMRequest(
                system=SYSTEM,
                prompt=f"The clip is {m.b - m.a:.0f}s long. {fell}\nHis lines:\n{told}\n\n"
                       "score: 0 to 10, how many strangers would watch to the end and share it. "
                       "line: the number of the line that makes the clip. hook: at most 6 words "
                       "shown at the start that make people wait for it, without giving the end "
                       "away. english: every line in natural English, in order.",
                images=[ImageInput(t - m.a, s, f"{t - m.a:.0f}s")
                        for t, s in zip(times, shots, strict=False)],
                json_schema=SCHEMA, max_tokens=700)).text)  # fmt: skip
        except SphuraError:
            raise
        except (ValueError, KeyError, TypeError):
            return None
        score = min(max(int(got.get("score") or 0), 0), 10)
        n = int(got.get("line") or 0)
        english = [str(x).strip() for x in got.get("english") or []]
        hook = " ".join(str(got.get("hook") or "").split()).strip("\"' .")
        if not 1 <= len(hook.split()) <= 7 or re.search(r"\d", hook) or not hook.isascii():
            hook = ""
        out: dict[str, Any] = {"score": score, "hook": reactions.polite(hook)}
        if len(english) == len(m.lines):
            out["english"] = english
            if 0 <= n < len(m.lines):
                line = m.lines[n]
                out["quote"] = reactions.quote_of(english[n] if line.lang == "hi" else line.text)
        self._keep(key, out)
        return out

    def best(self, count: int) -> None:
        """Choose the best moments not made yet, over all streams, and make them."""
        with self._lock:
            if self._choosing.get("busy"):
                raise ConflictError("SPHURA is choosing moments right now")
            self._choosing = {"busy": True, "done": 0, "of": 0, "error": ""}
        threading.Thread(target=self._choose, args=(min(max(count, 1), 10),), daemon=True,
                         name="reactions").start()  # fmt: skip

    def _choose(self, count: int) -> None:
        error = ""
        try:
            rows = [r for r in self.everything()["moments"] if not r["made"]]
            look = self._spread(rows, count * ASK, BEST_OF_ONE + 1)
            ai = self._llm is not None
            for i, r in enumerate(look):
                with self._lock:
                    self._choosing.update(done=i, of=len(look))
                m = self.moment(r["project_id"], r["id"])
                try:
                    self._look(r["project_id"], m)
                except SphuraError as e:  # a recording that was moved can't be made either
                    log.warning("a moment couldn't be watched: %s", e)
                    continue
                if ai:
                    try:
                        self._check(r["project_id"], m)
                    except SphuraError as e:  # Ollama is off: the order it had is good enough
                        log.warning("moments weren't checked by the AI: %s", e)
                        ai = False
            seen = {(r["project_id"], r["id"]) for r in look}
            rows = [r for r in self.everything()["moments"] if (r["project_id"], r["id"]) in seen
                    and r["seen"] and (r["checked"] is None or r["checked"] >= 5)]  # fmt: skip
            pick = self._spread(rows, count, BEST_OF_ONE)
            if not pick:
                raise SphuraError("There is no new moment to make. Analyse more streams first")
            assert self.submit is not None
            self.submit([(r["project_id"], r["id"], r["quote"]) for r in pick])
        except SphuraError as e:
            error = str(e)
        except Exception as e:
            log.exception("choosing moments failed")
            error = str(e) or type(e).__name__
        with self._lock:
            self._choosing = {"busy": False, "error": error}

    @staticmethod
    def _spread(rows: list[dict[str, Any]], count: int, most: int) -> list[dict[str, Any]]:
        n: Counter[str] = Counter()
        said = set()  # two Shorts with one title look like a mistake
        out: list[dict[str, Any]] = []
        for r in rows:
            if n[r["project_id"]] < most and len(out) < count and r["quote"].lower() not in said:
                said.add(r["quote"].lower())
                n[r["project_id"]] += 1
                out.append(r)
        return out

    # ------------------------------------------------------------ making

    def make(self, project_id: str, key: str, step: Step) -> Clip:
        m = self.moment(project_id, key)
        asset = self._asset(project_id)
        told = self._checked().get(f"{project_id}:{key}") or {}
        step("finding your face")
        m, face = self._look(project_id, m)
        layout: StageLayout = self._stages.of(asset.id)
        step("cutting it")
        spans = cut(m, face)
        gain = self._gain(asset.source_uri, [(a, b) for a, b, _ in spans])
        parts: list[dict[str, Any]] = []
        at: list[tuple[float, float, float, str]] = []
        t = 0.0
        for a, b, scene in spans:
            p = Piece(None, a, b, "said", scene=scene)
            parts.append({"a": a, "b": b, "gain_db": gain, "mute": False, "scene": {
                "role": "said", "layers": filmlook.layers(p, layout, None, True)}})  # fmt: skip
            at.append((a, b, t, scene))
            t += b - a
        overlays = words(m, told, at, layout, t)
        game = self._queries.game_profile(project_id).name
        quote = reactions.polite(told.get("quote") or m.quote)
        clip: Clip = self._clips.film(project_id, asset.id, quote, game, parts, overlays, [], None,
                                      {})  # fmt: skip
        clip.publish.pop("film", None)
        clip.publish["said"] = {"id": m.id, "kind": m.kind}
        clip.publish["level"] = LEVEL_DB
        if game:
            clip.publish["title"] = f"\u201c{quote}\u201d | {game}"[:100]
        self._repo.save(clip)
        return clip

    def _placed(self, asset: Any, layout: StageLayout, m: Moment) -> Moment:
        """Looks for the loading screen after a death the fight check didn't know of."""
        if m.fell is not None:
            return m
        a = max(min(m.at, m.lines[0].a) - 14.0, 0.0)
        t, g = self._files.frames(asset.source_uri, a, m.b + 9.0 - a, 2, layout.game, 48, 48)
        if not len(g):
            return m
        dark = np.percentile(g.reshape(len(g), -1), 90, axis=1) < BLACK
        runs = [t[i] for i in range(1, len(t) - 1) if dark[i] and dark[i + 1] and not dark[i - 1]]
        near = [x for x in runs if x - FALL_S > a + 1]
        if not near:
            return m
        black = min(near, key=lambda x: abs(x - FALL_S - m.at))
        return m.placed(black - FALL_S, asset.media_info.duration_s)

    def _look(self, pid: str, m: Moment) -> tuple[Moment, tuple[float, float] | None]:
        """When he died and where his face says most; kept, since it takes some decoding."""
        asset = self._asset(pid)
        key = f"seen:{pid}:{m.id}"
        if hit := self._checked().get(key):
            if hit["fell"] is not None and m.fell is None:
                m = m.placed(hit["fell"], asset.media_info.duration_s)
            return m, tuple(hit["face"]) if hit["face"] else None
        if not Path(asset.source_uri).is_file():
            raise SphuraError("The recording was moved or deleted")
        layout: StageLayout = self._stages.of(asset.id)
        m = self._placed(asset, layout, m)
        face, lively = self._face(asset.source_uri, layout, m)
        self._keep(key, {"fell": m.fell, "face": face, "lively": round(lively, 2)})
        return m, face

    def _keep(self, key: str, value: dict[str, Any]) -> None:
        with self._lock:
            every = self._checked() | {key: value}
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(json.dumps(every, ensure_ascii=False), encoding="utf-8")

    def _gain(self, uri: str, spans: list[tuple[float, float]]) -> float:
        """What brings a quiet stream up to the loudness people are used to in a feed."""
        heard = [x for a, b in spans if len(x := self._files.sound(uri, a, b - a, 16000, 1))]
        if not heard:
            return 0.0
        x = np.concatenate(heard)[:, 0]
        n = 16000 * 2 // 5
        power = (x[: len(x) // n * n].reshape(-1, n) ** 2).mean(axis=1)
        loud = power[power > 1e-7]
        loud = loud[loud > 0.1 * loud.mean()] if len(loud) else loud
        if not len(loud):
            return 0.0
        level = 10 * float(np.log10(loud.mean()))
        return round(min(max(LOUD_DB - level, 0.0), 14.0), 1)

    def _face(self, uri: str, layout: StageLayout,
              m: Moment) -> tuple[tuple[float, float] | None, float]:  # fmt: skip
        """The stretch in which the face says most: close to the turn, lively and in view."""
        if layout == FULL or layout.cam is None:
            return None, 0.0
        t, g = self._files.frames(uri, m.a, m.b - m.a, 4, layout.face or layout.cam, 64, 48)
        if len(g) < 24:
            return None, 0.0
        x = g.astype(np.float32)
        usual = np.median(x, axis=0)
        moved = np.abs(x - usual).mean(axis=0)
        body = moved > 0.3 * np.percentile(moved, 98)
        like = present(x, usual, body)
        seen = like > 0.8 * float(np.median(like))
        move = np.r_[0.0, np.abs(np.diff(x, axis=0)).mean(axis=(1, 2))]
        n = int(FACE_S * 4)
        best, top = None, 0.0
        for i in range(4, len(x) - n):
            if m.fell is not None and t[i] < m.fell - 2:  # what happens to him has to be seen
                continue
            near = float(np.exp(-abs(t[i] - m.turn) / 2.5))
            here = float(seen[i : i + n].mean())
            said = any(s.a < t[i] + FACE_S and s.b > t[i] for s in m.lines)
            v = float(move[i : i + n].mean()) * near * here**2 * (1.35 if said else 1.0)
            if v > top:
                best, top = t[i], v
        calm = max(float(np.median(move)), 0.5)
        return (round(best, 2), round(best + FACE_S, 2)) if best is not None else None, top / calm


def cut(m: Moment, face: tuple[float, float] | None) -> list[tuple[float, float, str]]:
    """The stretches that stay, each with its framing. Silence after the fall is cut short."""
    keep = [(s.a - 0.35, s.b + 0.45) for s in m.lines]
    if m.fell is not None:
        keep.append((m.fell - 3.5, m.fell + 2.0))
    if face:
        keep.append(face)
    keep.append((m.a, m.a + 2.0))
    keep.append((m.at - 1.2, m.at))
    keep = sorted((max(a, m.a), min(b, m.b)) for a, b in keep if min(b, m.b) > max(a, m.a))
    runs: list[list[float]] = []
    for a, b in keep:
        if runs and a - runs[-1][1] <= QUIET_S:
            runs[-1][1] = max(runs[-1][1], b)
        else:
            if runs:
                runs[-1][1] = min(runs[-1][1] + REST_S / 2, a)
                a = max(a - REST_S / 2, runs[-1][1])
            runs.append([a, b])
    out: list[tuple[float, float, str]] = []
    for a, b in runs:
        if face and a <= face[0] and face[1] <= b + 0.01:
            for x, y, scene in ((a, face[0], "game"), (*face, "face"), (face[1], b, "game")):
                if y - x >= 0.5:
                    out.append((round(x, 3), round(y, 3), scene))
                elif out and scene == "game" and y > x:  # no flicker of a shot
                    out[-1] = (out[-1][0], round(y, 3), out[-1][2])
        else:
            out.append((round(a, 3), round(b, 3), "game"))
    return out


def words(m: Moment, told: dict[str, Any], at: list[tuple[float, float, float, str]],
          layout: StageLayout, end: float) -> list[TextOverlay]:  # fmt: skip
    """The hook, then what he says, a few words at a time."""

    def out_time(s: float) -> tuple[float, str, float] | None:
        for a, b, t, scene in at:
            if a - 0.02 <= s < b:
                return t + max(s - a, 0.0), scene, t + b - a
        return None

    if layout == FULL:
        top, low = 0.17, 0.7
    elif layout.usual:
        top, low = 0.13, 0.635
    else:
        seam = 1 - min(layout.game[3], 0.66)
        above = layout.cam is not None and layout.cam[1] < layout.game[1]
        top, low = (seam + 0.09, 0.8) if above else (0.13, 0.6)
    hook = str(told.get("hook") or m.hook)
    out = [filmlook.words(hook.upper(), "me", 0.0, min(2.6, end), top, 92, True, color="#ffd84a")]
    english = told.get("english") or []
    for i, s in enumerate(m.lines):
        whole = reactions.quote_of(s.text)
        clear = s.lang != "hi" and s.sure >= reactions.SURE
        text = english[i] if i < len(english) and not clear else s.text if clear else ""
        if not text:
            continue
        if clear and s.words and text == s.text:
            timed = [(w.strip(), a, b) for w, a, b in s.words if w.strip()]
            first = timed[0][0].lower().strip(",.") if timed else ""
            if first in reactions.SCRAPS and not whole.lower().startswith(first):
                timed = timed[1:]
        else:
            ws = text.split()
            d = (s.b - s.a) / max(len(ws), 1)
            timed = [(w, s.a + k * d, s.a + (k + 1) * d) for k, w in enumerate(ws)]
        group: list[tuple[str, float, float]] = []
        for k, w in enumerate(timed):
            group.append(w)
            full = len(group) == 4 or len(" ".join(x[0] for x in group)) > 17
            if not (full or k == len(timed) - 1 or w[0][-1:] in ".?!"):
                continue
            start = out_time(group[0][1])
            stop = out_time(max(group[-1][2], group[0][1] + 0.35))
            if start and start[0] < end:
                t1 = stop[0] if stop and stop[0] > start[0] + 0.2 else start[0] + 0.5
                y = 0.74 if start[1] == "face" else low
                line = reactions.polite(" ".join(x[0] for x in group)).upper()
                t1 = min(t1, end, start[0] + READ_S)
                if stop and stop[1] != start[1]:  # the next shot has its captions elsewhere
                    t1 = max(min(t1, start[2]), start[0] + 0.3)
                out.append(filmlook.words(line, "me", start[0], t1, y, 96, True))
            group = []
    said = sorted(out[1:], key=lambda o: o.start_s)
    for x, y2 in pairwise(said):  # one caption at a time
        x.end_s = min(max(x.end_s, min(y2.start_s, x.end_s + 0.3)), y2.start_s)
    return [out[0], *[o for o in said if o.end_s - o.start_s > 0.08]]
