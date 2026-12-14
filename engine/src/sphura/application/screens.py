"""Start and end screens for a Short: the AI writes 3-5 ideas from the Short's moment, each
is drawn as a short gaming-styled video, and you pick, edit and regenerate them. Nothing is
added to a Short on its own; the editor places a chosen screen at the start or end. The
Subscribe call to action exists only on end screens."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from sphura.domain.errors import InvalidMediaError, NotFoundError
from sphura.infrastructure.media.ffmpeg.screens import (
    END_STYLES,
    FPS,
    START_STYLES,
    THEME_NAMES,
    H,
    W,
    render_screen,
)
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain
from sphura.ports.ai import LLMProvider, LLMRequest

log = logging.getLogger(__name__)

CHANNEL = "NodzZone"
KEEP = 12  # per Short and kind; older ones are cleared
DURATION = {"start": (2.2, 1.0, 5.0), "end": (3.0, 1.5, 8.0)}  # default, min, max seconds
AUDIO_PART = ";[0:a:0]aresample=48000,aformat=channel_layouts=stereo[a0]"
CLIP_MAX_S = 60.0  # your own video clip, used as a start or end screen
_CTA = re.compile(
    r"subscri|\bfollow (us|me)\b|\bhit (the )?(like|bell)\b|\bsmash\b|nodz", re.IGNORECASE
)
_TEXT = ("title", "sub", "tag")
SYSTEM = """You write the opening screen of a gaming YouTube Short: a big title shown for two
seconds before the footage. A viewer scrolling must stop and wonder about THIS clip.
Write like a top gaming creator, specific to this game and this moment. Each option has an
angle, and each angle is drawn as its own poster design:
- statement: a bold claim the footage proves, short punchy sentences ("Two games. Two
  styles. One *clear winner*.", "Parry or *die*")
- question: a pointed question the clip answers ("Which game has the more *brutal* sword
  combat?", "Why does this boss *never* block?")
- contrast: two things set against each other ("Speed *vs* weight", "Phantom Blade Zero *vs*
  Onimusha")
- observation: a sharp detail most players miss, a rule or secret of the game, a boss or move
  named exactly ("The sword that *changes* everything")
Mark the one word (or two-word phrase) that carries the punch with *stars*: it is painted in
the accent colour. Hard rules: title 2 to 8 words and under 46 characters; sub 2 to 6 words
that finish the thought ("Let's find out", "Two very different combat styles"); use only
names and facts you were given or can see in the frames; never invent events; never ask to
subscribe, follow or like. Banned filler: epic, insane, ultimate, legendary, unstoppable,
you won't believe, get ready, watch this, intense, incredible, battle begins, game changer."""
SCHEMA = {
    "type": "object",
    "properties": {
        "options": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "angle": {
                        "type": "string",
                        "enum": ["statement", "question", "contrast", "observation"],
                    },
                    "title": {"type": "string"},
                    "sub": {"type": "string"},
                    "tag": {"type": "string"},
                    "left": {"type": "string"},
                    "right": {"type": "string"},
                },
                "required": ["title", "sub"],
            },
        }
    },
    "required": ["options"],
}
START_ORDER = ("impact", "question", "poster", "cinematic")
END_ORDER = ("channel", "brand", "banner", "thanks", "spotlight")
# the angle each design is drawn for: an idea goes to the design that suits its angle
ANGLE = {"impact": "statement", "question": "question", "poster": "contrast",
         "cinematic": "observation", "versus": "contrast"}  # fmt: skip
# one house colour (red) with a second voice on some designs; options differ in layout first
DEFAULT_THEME = {"versus": "crimson", "impact": "crimson", "question": "crimson",
                 "poster": "crimson", "cinematic": "gold", "brand": "crimson", "channel": "crimson",
                 "banner": "violet", "thanks": "crimson", "spotlight": "gold"}  # fmt: skip
END_TEXTS = {
    "channel": ("", "Like and subscribe for more"),
    "brand": ("GAMING · SHORTS · MORE", "New {game} Shorts every day"),
    "banner": ("JOIN THE ZONE", "For more {game} content"),
    "thanks": ("THANKS FOR WATCHING!", "The next one drops soon"),
    "spotlight": ("MORE CLIPS DAILY", "Subscribe so you never miss one"),
}


def _line(text: Any, limit: int) -> str:
    t = " ".join(str(text or "").split())
    return t[:limit].rstrip()


class ScreenService:
    def __init__(
        self,
        data_dir: Path,
        toolchain: FFmpegToolchain,
        llm: LLMProvider | None,
        sample: Callable[[str, list[float]], list[bytes]] | None,
        context: Callable[[str], dict[str, Any]],
    ) -> None:
        self._dir = data_dir / "screens"
        self._index = self._dir / "library.json"
        self._tc, self._llm, self._sample, self._context = toolchain, llm, sample, context
        self._lock = threading.Lock()
        self._busy: dict[str, threading.Lock] = {}  # one drawing at a time per screen

    # --- library -------------------------------------------------------------------------

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            out: dict[str, dict[str, Any]] = json.loads(self._index.read_text(encoding="utf-8"))
            return out
        except (OSError, ValueError):
            return {}

    def _save(self, items: dict[str, dict[str, Any]]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._index.with_suffix(".tmp")
        tmp.write_text(json.dumps(items), encoding="utf-8")
        tmp.replace(self._index)

    @staticmethod
    def view(item: dict[str, Any]) -> dict[str, Any]:
        rev = item.get("rev", 0)
        return {
            k: item.get(k)
            for k in (
                "id",
                "clip_id",
                "kind",
                "style",
                "title",
                "sub",
                "tag",
                "theme",
                "accent",
                "scale",
                "duration_s",
            )
        } | {
            "video": f"/v1/screens/{item['id']}/video?v={rev}",
            "thumb": f"/v1/screens/{item['id']}/thumb?v={rev}",
        }

    def library(self, clip_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        items = [
            i
            for i in self._load().values()
            if i.get("clip_id") == clip_id and (kind is None or i.get("kind") == kind)
        ]
        return [self.view(i) for i in sorted(items, key=lambda i: i.get("created", 0))]

    def get(self, screen_id: str) -> dict[str, Any]:
        item = self._load().get(screen_id)
        if item is None:
            raise NotFoundError("screen not found")
        return item

    def path(self, screen_id: str, what: str) -> Path:
        self.get(screen_id)
        p = self._dir / f"{screen_id}.{'mp4' if what == 'video' else 'jpg'}"
        if not p.is_file():
            raise NotFoundError("screen file not found")
        return p

    def remove(self, screen_id: str) -> None:
        with self._lock:
            items = self._load()
            if items.pop(screen_id, None) is not None:
                self._save(items)
        for ext in ("mp4", "jpg", "bg.jpg", "bg2.jpg", "ass"):
            (self._dir / f"{screen_id}.{ext}").unlink(missing_ok=True)

    # --- ideas ---------------------------------------------------------------------------

    def _ideas(self, ctx: dict[str, Any], kind: str, n: int) -> list[dict[str, str]]:
        game = str(ctx.get("game") or "")
        if kind == "end":
            short = game if 0 < len(game) <= 14 else "gaming"
            return [
                {"title": CHANNEL, "tag": t, "sub": s.format(game=short), "angle": k}
                for k, (t, s) in list(END_TEXTS.items())[:n]
            ]
        cmp = [c for c in ctx.get("compare") or [] if c]
        got: list[dict[str, str]] = []
        if self._llm is not None:
            prompt = (
                f"Game: {game or 'unknown (do not name it)'}\n"
                f"Short's title: {ctx.get('title')}\n"
                f"Hook already written for it: {ctx.get('hook') or 'none'}\n"
                f"What happens: {ctx.get('what')}\n"
                f"Names read on screen: {', '.join(ctx.get('names') or []) or 'none known'}\n"
                + (
                    f"THIS IS A COMPARISON of two similar games shown one above the other: top "
                    f"'{cmp[0]}', bottom '{cmp[1]}' (video file names: work out the two game "
                    "names; the last frame shows the second game). Every option must make "
                    "clear two games are being compared and tease what differs (combat feel, "
                    "speed, parry, camera). Fill left (top game name) and right (bottom game "
                    "name) with the real game names, short.\n"
                    if len(cmp) == 2
                    else ""
                )
                + f"\nWrite {n} options, at least one of each angle (statement, question, "
                "contrast, observation). title: the big line with one *starred* word. sub: the "
                "line under it that finishes the thought. tag: the game name (or short label)."
            )
            try:
                raw = json.loads(
                    self._llm.complete(
                        LLMRequest(
                            system=SYSTEM,
                            prompt=prompt,
                            json_schema=SCHEMA,
                            max_tokens=900,
                            images=list(ctx.get("frames") or []),
                        )
                    ).text
                )
                for o in raw.get("options") or []:
                    t, s, g = (
                        _line(o.get("title"), 48),
                        _line(o.get("sub"), 56),
                        _line(o.get("tag"), 28),
                    )
                    lt, rt = _line(o.get("left"), 24), _line(o.get("right"), 24)
                    if len(cmp) == 2 and lt and rt:
                        g = f"{lt} vs {rt}"
                    if not t or _CTA.search(f"{t} {s} {g}"):
                        continue
                    angle = str(o.get("angle") or "")
                    got.append({"title": t, "sub": s, "tag": g or game, "angle": angle})
            except Exception as e:
                log.warning("could not write screen ideas: %s", e)
        names = [str(x) for x in ctx.get("names") or []]
        spare = (
            [
                {
                    "title": " *vs* ".join(cmp)[:46],
                    "sub": "Same genre. Who does it better?",
                    "tag": " vs ".join(cmp)[:28],
                    "angle": "contrast",
                },
                {
                    "title": "Which one *feels* better?",
                    "sub": "Let's find out",
                    "tag": " vs ".join(cmp)[:28],
                    "angle": "question",
                },
            ]
            if len(cmp) == 2
            else []
        )
        spare += [
            {"title": _line(ctx.get("hook") or ctx.get("title"), 46), "sub": game, "tag": game,
             "angle": "observation"},
            {"title": f"{names[0]} shows *no mercy*" if names else "No room for *mistakes*",
             "sub": game or "Watch the second hit", "tag": game, "angle": "statement"},
            {"title": "Can you survive *this*?", "sub": "One mistake and it's over", "tag": game,
             "angle": "question"},
            {"title": "Watch the *second* hit", "sub": game, "tag": game, "angle": "observation"},
        ]  # fmt: skip
        return (got + [s for s in spare if s["title"]])[: max(n, len(got))]

    @staticmethod
    def _assign(
        order: tuple[str, ...], ideas: list[dict[str, str]]
    ) -> list[tuple[str, dict[str, str]]]:
        """Each design gets the idea written for its angle; the rest fill in, in order."""
        left = list(ideas)
        out: list[tuple[str, dict[str, str]]] = []
        for style in order:
            if not left:
                break
            want = ANGLE.get(style, style)
            pick = next((i for i in left if i.get("angle") == want), left[0])
            left.remove(pick)
            out.append((style, pick))
        return out

    # --- make ----------------------------------------------------------------------------

    def _stills(self, ctx: dict[str, Any], kind: str, stem: str, count: int) -> list[Path]:
        """Frames of the Short for this batch, kept sharp: the designs show them."""
        times = ctx.get("stills" if kind == "start" else "end_stills") or []
        if self._sample is None or not ctx.get("source_uri") or not times:
            return []
        try:
            jpegs = self._sample(str(ctx["source_uri"]), [max(float(t), 0.0) for t in times])
        except Exception as e:
            log.warning("no footage still for the screen: %s", e)
            return []
        self._dir.mkdir(parents=True, exist_ok=True)
        out = []
        for i, j in enumerate(jpegs[: max(count, 1)]):
            p = self._dir / f"{stem}{i}.bg.jpg"
            p.write_bytes(j)
            out.append(p)
        return out

    def _other(self, ctx: dict[str, Any], stem: str) -> Path | None:
        if self._sample is None or not ctx.get("other_uri"):
            return None
        try:
            jpeg = self._sample(
                str(ctx["other_uri"]), [max(float(ctx.get("other_s") or 0.0), 0.0)]
            )[0]
        except Exception as e:
            log.warning("no frame of the second game: %s", e)
            return None
        p = self._dir / f"{stem}x.bg.jpg"
        p.write_bytes(jpeg)
        return p

    def probe_clip(self, path: str) -> dict[str, Any]:
        """Name and length of a video the user picked, to choose which part to use."""
        src = Path(path)
        if not src.is_file():
            raise NotFoundError("that video was moved or deleted")
        return {"path": str(src), "name": src.name, "duration_s": self._length(src)}

    def _length(self, src: Path) -> float:
        cmd = [self._tc.ffprobe, "-v", "error", "-show_entries", "format=duration",
               "-of", "csv=p=0", str(src)]  # fmt: skip
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
            return float(out.stdout.strip())
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            raise InvalidMediaError("SPHURA couldn't read that video") from e

    def add_clip(
        self, clip_id: str, kind: str, path: str, start_s: float, end_s: float
    ) -> dict[str, Any]:
        """Your own video as a start or end screen: the chosen part, fitted to the Short's
        frame on a blurred copy of itself, with its own sound."""
        if kind not in DURATION:
            raise InvalidMediaError("kind must be start or end")
        src = Path(path)
        total = self.probe_clip(path)["duration_s"]
        a = min(max(float(start_s), 0.0), max(total - 0.5, 0.0))
        b = min(max(float(end_s), a + 0.5), total, a + CLIP_MAX_S)
        sid = uuid.uuid4().hex[:10]
        self._dir.mkdir(parents=True, exist_ok=True)
        out, thumb = self._dir / f"{sid}.mp4", self._dir / f"{sid}.jpg"
        d = b - a
        fit = f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos"
        cover = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=24"
        graph = (
            f"[0:v]fps={FPS},split[a][b];[a]{cover},eq=brightness=-0.1[bg];[b]{fit}[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[v]"
        )
        cmd = [self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin",
               "-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", str(src),
               "-f", "lavfi", "-t", f"{d:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
               "-filter_complex", graph + AUDIO_PART,
               "-map", "[v]", "-map", "[a0]", "-shortest", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
               "-movflags", "+faststart", str(out)]  # fmt: skip
        if not self._run_clip(cmd, out):  # no sound in the file: use silence
            cmd[cmd.index("-filter_complex") + 1] = graph
            cmd[cmd.index("[a0]")] = "1:a"
            if not self._run_clip(cmd, out):
                raise InvalidMediaError("SPHURA couldn't use that video")
        mid = f"{d / 2:.2f}"
        self._run_clip([self._tc.ffmpeg, "-hide_banner", "-v", "error", "-y", "-nostdin",
                        "-ss", mid, "-i", str(out), "-frames:v", "1", "-vf", "scale=270:-2",
                        str(thumb)], thumb)  # fmt: skip
        item = {"id": sid, "clip_id": clip_id, "kind": kind, "style": "clip",
                "title": src.stem[:48], "sub": "", "tag": "", "theme": "crimson", "accent": None,
                "scale": 1.0, "duration_s": round(d, 1), "created": time.time(), "rev": 1,
                "clip": True}  # fmt: skip
        with self._lock:
            items = self._load()
            items[sid] = item
            self._save(items)
        return self.view(item)

    @staticmethod
    def _run_clip(cmd: list[str], out: Path) -> bool:
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=900, check=False,
                               stdin=subprocess.DEVNULL)  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            return False
        return p.returncode == 0 and out.is_file()

    def _render(self, item: dict[str, Any]) -> None:
        if item.get("clip"):
            return  # your own video is not redrawn
        with self._lock:
            mine = self._busy.setdefault(item["id"], threading.Lock())
        with mine:
            self._draw(item)

    def _draw(self, item: dict[str, Any]) -> None:
        bgs = [
            p
            for p in (self._dir / f"{item['id']}.bg.jpg", self._dir / f"{item['id']}.bg2.jpg")
            if p.is_file()
        ]
        render_screen(
            self._tc,
            item,
            self._dir,
            bgs,
            self._dir / f"{item['id']}.mp4",
            self._dir / f"{item['id']}.jpg",
        )
        (self._dir / f"{item['id']}.ass").unlink(missing_ok=True)

    def generate(self, clip_id: str, kind: str, n: int = 4) -> list[dict[str, Any]]:
        if kind not in DURATION:
            raise InvalidMediaError("kind must be start or end")
        ctx = self._context(clip_id)
        compare = len([c for c in ctx.get("compare") or [] if c]) == 2
        order = (
            END_ORDER if kind == "end" else (("versus", *START_ORDER) if compare else START_ORDER)
        )
        n = min(max(n, 3), len(order))
        ideas = self._assign(order[:n], self._ideas(ctx, kind, n))
        self._dir.mkdir(parents=True, exist_ok=True)
        stem = f"b{uuid.uuid4().hex[:6]}"
        stills = self._stills(ctx, kind, stem, n)
        other = self._other(ctx, stem) if compare and kind == "start" else None
        made: list[dict[str, Any]] = []
        for k, (style, idea) in enumerate(ideas):
            sid = uuid.uuid4().hex[:10]
            made.append({"id": sid, "clip_id": clip_id, "kind": kind, "style": style,
                         "title": idea["title"], "sub": idea.get("sub", ""),
                         "tag": idea.get("tag", ""), "theme": DEFAULT_THEME[style],
                         "accent": None, "scale": 1.0, "duration_s": DURATION[kind][0],
                         "created": time.time() + k / 1000, "rev": 1})  # fmt: skip
            if stills:
                (self._dir / f"{sid}.bg.jpg").write_bytes(
                    stills[(k + (1 if style == "versus" else 0)) % len(stills)].read_bytes()
                )
            if other is not None and style == "versus":
                (self._dir / f"{sid}.bg2.jpg").write_bytes(other.read_bytes())
        for p in [*stills, *([other] if other else [])]:
            p.unlink(missing_ok=True)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(self._render, made))
        with self._lock:
            items = self._load()
            items.update({m["id"]: m for m in made})
            mine = sorted(
                (
                    i
                    for i in items.values()
                    if i["clip_id"] == clip_id and i["kind"] == kind and not i.get("clip")
                ),
                key=lambda i: i["created"],
            )
            drop = mine[:-KEEP] if len(mine) > KEEP else []
            for d in drop:
                items.pop(d["id"], None)
            self._save(items)
        for d in drop:
            for ext in ("mp4", "jpg", "bg.jpg", "bg2.jpg"):
                (self._dir / f"{d['id']}.{ext}").unlink(missing_ok=True)
        return [self.view(m) for m in made]

    def update(self, screen_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            mine = self._busy.setdefault(screen_id, threading.Lock())
        with mine:
            return self._update(screen_id, patch)

    def _update(self, screen_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        item = dict(self.get(screen_id))
        if item.get("clip"):  # your own video: only its name can change
            if "title" in patch:
                item["title"] = _line(patch["title"], 48)
                with self._lock:
                    items = self._load()
                    items[screen_id] = item
                    self._save(items)
            return self.view(item)
        for k in _TEXT:
            if k in patch:
                item[k] = _line(patch[k], 60 if k != "title" else 48)
        if item["kind"] == "start" and _CTA.search(" ".join(str(item.get(k, "")) for k in _TEXT)):
            raise InvalidMediaError("the Subscribe message belongs on the end screen only")
        if patch.get("style") in (END_STYLES if item["kind"] == "end" else START_STYLES):
            item["style"] = patch["style"]
        if patch.get("theme") in THEME_NAMES:
            item["theme"] = patch["theme"]
        if "accent" in patch:
            a = str(patch["accent"] or "").lstrip("#")
            item["accent"] = a.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", a) else None
        if "scale" in patch:
            item["scale"] = round(min(max(float(patch["scale"]), 0.6), 1.5), 2)
        if "duration_s" in patch:
            _, lo, hi = DURATION[item["kind"]]
            item["duration_s"] = round(min(max(float(patch["duration_s"]), lo), hi), 1)
        item["rev"] = int(item.get("rev", 0)) + 1
        self._draw(item)
        with self._lock:
            items = self._load()
            items[screen_id] = item
            self._save(items)
        return self.view(item)


def sanitize(raw: dict[str, Any] | None, svc: ScreenService) -> dict[str, Any]:
    """The screens set on a Short, checked: each id must be a made screen of the right kind
    with its video still there. The file's path is kept so the renderer needs no lookup."""
    out: dict[str, Any] = {}
    for slot in ("start", "end"):
        s = (raw or {}).get(slot)
        if not isinstance(s, dict):
            continue
        try:
            item = svc.get(str(s.get("id") or ""))
            video = svc.path(item["id"], "video")
        except NotFoundError:
            continue
        if item["kind"] != slot:
            continue
        out[slot] = {
            "id": item["id"],
            "path": str(video),
            "duration_s": item["duration_s"],
            "title": str(item.get("title", "")).replace("*", ""),
            # Its revision: a screen restyled after the export makes that export out of date
            "rev": int(item.get("rev", 0)),
        }
    return out
