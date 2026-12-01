"""Lore Studio scripts: written from an idea, checked against the sources, edited by the
creator and approved before anything is voiced. Stored as JSON next to the lore cache, with
a snapshot of the idea, scenes and sources, so a new discovery run can't change them."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sphura.domain.errors import NotFoundError, SphuraError
from sphura.pipeline import lore_script as LS
from sphura.ports.ai import LLMProvider, LLMRequest

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _parse(text: str) -> dict[str, Any]:
    from sphura.application.lore import _json

    return _json(text)


class LoreScriptService:
    def __init__(self, repo: Any, llm: LLMProvider | None, root: Path, voiceover: Any = None,
                 clips: Any = None, clip_repo: Any = None, assets: Any = None,
                 queries: Any = None) -> None:  # fmt: skip
        self._repo = repo  # SqliteLoreRepository
        self._llm = llm
        self._root = root
        self._lock = threading.Lock()
        self._vo = voiceover
        self._clips = clips  # ClipService
        self._clip_repo = clip_repo
        self._assets = assets
        self._queries = queries
        self._making: set[str] = set()  # scripts whose Short is being made right now

    # ---------- storage ----------

    def _path(self, sid: str) -> Path:
        if not sid.isalnum():
            raise NotFoundError("script not found")
        return self._root / f"{sid}.json"

    def get(self, sid: str) -> dict[str, Any]:
        p = self._path(sid)
        if not p.is_file():
            raise NotFoundError("script not found")
        s: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
        return self._view(s)

    def _save(self, s: dict[str, Any]) -> dict[str, Any]:
        self._root.mkdir(parents=True, exist_ok=True)
        s["updated_at"] = _now()
        tmp = self._path(s["id"]).with_suffix(".tmp")
        tmp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._path(s["id"]))
        return self._view(s)

    def _view(self, s: dict[str, Any]) -> dict[str, Any]:
        segs = s.get("segments") or []
        text = " ".join(x["text"] for x in segs)
        open_ = [x["id"] for x in segs if x["check"]["status"] != "ok" and not x.get("keep")]
        sh = s.get("short")
        if sh and sh.get("status") == "working" and s["id"] not in self._making:
            s["short"] = {
                **sh,
                "status": "failed",
                "error": "Stopped when SPHURA closed: make it again",
            }
        return {
            **s,
            "words": LS.words(text),
            "seconds": LS.seconds(text),
            "open_issues": open_,
            "can_approve": bool(segs) and not open_ and s.get("status") != "writing",
        }

    def list(self, game: str) -> list[dict[str, Any]]:
        out = []
        for p in sorted(self._root.glob("*.json"), key=lambda p: -p.stat().st_mtime):
            try:
                s = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if s.get("game") == game:
                v = self._view(s)
                out.append(
                    {
                        k: v[k]
                        for k in (
                            "id",
                            "title",
                            "style",
                            "status",
                            "seconds",
                            "open_issues",
                            "updated_at",
                            "idea_id",
                        )
                    }
                )
        return out

    def delete(self, sid: str) -> None:
        self._path(sid).unlink(missing_ok=True)

    # ---------- writing ----------

    def create(self, game: str, idea_id: str, style: str) -> dict[str, Any]:
        if self._llm is None:
            raise SphuraError("Start Ollama, then restart SPHURA, to write scripts")
        if style not in LS.STYLES:
            raise SphuraError("unknown script style")
        idea = next((i for i in self._repo.ideas(game) if i["id"] == idea_id), None)
        if idea is None:
            raise NotFoundError("That idea is gone: discovery has run again since")
        scenes = self._repo.scenes_by_id(idea["scenes"])
        passages = self._repo.passages_by_id(idea["passages"])
        s = {
            "id": uuid.uuid4().hex,
            "game": game,
            "idea_id": idea_id,
            "title": idea["title"],
            "style": style,
            "status": "writing",
            "target_s": LS.target_seconds(idea),
            "idea": {**idea, "game": game},
            "scenes": scenes,
            "passages": passages,
            "segments": [],
            "created_at": _now(),
            "error": None,
        }
        self._save(s)
        threading.Thread(target=self._write, args=(s,), daemon=True, name="lore-script").start()
        return self._view(s)

    def restyle(self, sid: str, style: str) -> dict[str, Any]:
        """The whole script again in another style; your edited lines are replaced too."""
        if style not in LS.STYLES:
            raise SphuraError("unknown script style")
        s = self._raw(sid)
        s.update(style=style, status="writing", error=None, approved_at=None)
        self._save(s)
        threading.Thread(target=self._write, args=(s,), daemon=True, name="lore-script").start()
        return self._view(s)

    def _raw(self, sid: str) -> dict[str, Any]:
        p = self._path(sid)
        if not p.is_file():
            raise NotFoundError("script not found")
        s: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
        if s.get("status") == "writing":
            raise SphuraError("The script is still being written")
        return s

    def _write(self, s: dict[str, Any]) -> None:
        assert self._llm is not None
        try:
            prompt = LS.script_prompt(
                s["idea"], s["passages"], s["scenes"], s["style"], s["target_s"]
            )
            with self._lock:  # one Gemma request at a time from here
                raw = _parse(
                    self._llm.complete(
                        LLMRequest(LS.SCRIPT_SYSTEM, prompt, [], LS.SCRIPT_SCHEMA, 2200)
                    ).text
                )
            segs = LS.validate_script(raw, s["idea"], s["passages"], s["scenes"])
            if not segs:
                raise SphuraError("The AI didn't return a usable script. Try again.")
            if t := LS.short(raw.get("title"), 80):
                s["title"] = t
            s["segments"] = segs
            self._verify(s)
            s.update(status="draft", error=None)
        except Exception as e:
            log.exception("lore script failed")
            s.update(status="failed", error=str(e) or type(e).__name__)
        self._save(s)

    def _verify(self, s: dict[str, Any], only_changed: bool = False) -> None:
        """Second pass: each cited line is checked against its own sources. A re-check
        only looks at lines changed since the last one."""
        assert self._llm is not None
        for x in s["segments"]:
            if not only_changed or x["check"]["status"] in ("edited", "unchecked"):
                x["check"] = LS.rule_check(x, s["passages"], s["scenes"])
        todo = [x for x in s["segments"] if x["check"]["status"] == "unchecked"]
        if not todo:
            return
        prompt = LS.verify_prompt(todo, s["passages"], s["scenes"])
        with self._lock:
            data = _parse(
                self._llm.complete(
                    LLMRequest(LS.VERIFY_SYSTEM, prompt, [], LS.VERIFY_SCHEMA, 1500)
                ).text
            )
        LS.apply_verdicts(todo, data)

    # ---------- editing and review ----------

    def update(self, sid: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Title, style label or lines from the editor. Changed lines become yours and need a
        new check; anything changed after approval goes back to draft."""
        s = self._raw(sid)
        if "title" in patch:
            s["title"] = LS.short(patch["title"], 100) or s["title"]
        if "segments" in patch:
            old = {x["id"]: x for x in s["segments"]}
            segs = []
            for x in patch["segments"][:40]:
                text = LS.short(x.get("text"), 400)
                if not text:
                    continue
                sid_ = str(x.get("id") or f"u{uuid.uuid4().hex[:6]}")
                kind = x.get("kind") if x.get("kind") in LS.KINDS else "fact"
                srcs = [p for p in x.get("sources") or [] if p in s["passages"]]
                scs = [c for c in x.get("scenes") or [] if c in s["scenes"]]
                seg = {
                    "id": sid_,
                    "text": text,
                    "kind": kind,
                    "sources": srcs,
                    "scenes": scs,
                    "owner": old.get(sid_, {}).get("owner", "user"),
                    "keep": bool(x.get("keep")),
                }
                prev = old.get(sid_)
                same = prev is not None and (prev["text"], prev["kind"], prev["sources"]) == (
                    text,
                    kind,
                    srcs,
                )
                if same and prev is not None:
                    seg["check"] = prev["check"]
                else:
                    seg["owner"] = "user"
                    seg["check"] = LS.rule_check(seg, s["passages"], s["scenes"])
                    if seg["check"]["status"] == "unchecked":
                        seg["check"] = {"status": "edited", "note": "Changed: press Check again"}
                    seg["keep"] = False
                segs.append(seg)
            s["segments"] = segs
        if s.get("status") == "approved":
            s.update(status="draft", approved_at=None)
        return self._save(s)

    def recheck(self, sid: str) -> dict[str, Any]:
        s = self._raw(sid)
        if self._llm is None:
            raise SphuraError("Start Ollama, then restart SPHURA, to check scripts")
        self._verify(s, only_changed=True)
        return self._save(s)

    def rewrite_line(self, sid: str, line_id: str, hint: str = "") -> dict[str, Any]:
        s = self._raw(sid)
        if self._llm is None:
            raise SphuraError("Start Ollama, then restart SPHURA, to rewrite lines")
        seg = next((x for x in s["segments"] if x["id"] == line_id), None)
        if seg is None:
            raise NotFoundError("line not found")
        prompt = LS.rewrite_prompt(seg, s["passages"], s["style"], LS.short(hint, 200))
        with self._lock:
            data = _parse(
                self._llm.complete(
                    LLMRequest(LS.SCRIPT_SYSTEM, prompt, [], LS.REWRITE_SCHEMA, 400)
                ).text
            )
        text = LS.short(data.get("text"), 400)
        if not text:
            raise SphuraError("The AI didn't return a line. Try again.")
        seg.update(text=text, keep=False)
        seg["check"] = LS.rule_check(seg, s["passages"], s["scenes"])
        if seg["check"]["status"] == "unchecked":
            one = [seg]
            with self._lock:
                data = _parse(
                    self._llm.complete(
                        LLMRequest(
                            LS.VERIFY_SYSTEM,
                            LS.verify_prompt(one, s["passages"], s["scenes"]),
                            [],
                            LS.VERIFY_SCHEMA,
                            400,
                        )
                    ).text
                )
            LS.apply_verdicts(one, data)
        if s.get("status") == "approved":
            s.update(status="draft", approved_at=None)
        return self._save(s)

    def approve(self, sid: str) -> dict[str, Any]:
        """The review gate: every line checked OK, or kept by you after reading it."""
        s = self._raw(sid)
        v = self._view(s)
        if not v["can_approve"]:
            raise SphuraError(
                "Some lines still need your review: fix them, or tick “Keep it” "
                "after checking them yourself"
            )
        s.update(status="approved", approved_at=_now())
        return self._save(s)

    # ---------- Phase 3: the Short ----------

    def make_short(self, sid: str, voice: str) -> dict[str, Any]:
        """Voices the approved script, cuts the footage to it and renders a 9:16 Short.
        Making it again replaces the same Short, so edits to the script carry over."""
        s = self._raw(sid)
        if s.get("status") != "approved":
            raise SphuraError("Approve the script first")
        if (s.get("short") or {}).get("status") == "working":
            raise SphuraError("The Short is already being made")
        voices = {v["id"] for v in self._vo.status()["voices"] if v["ready"]}
        if voice not in voices:
            raise SphuraError("That voice isn't installed")
        s["short"] = {**(s.get("short") or {}), "status": "working", "voice": voice,
                      "step": "Voicing the narration", "error": None, "warnings": []}  # fmt: skip
        self._making.add(sid)
        self._save(s)
        threading.Thread(
            target=self._short, args=(s, voice), daemon=True, name="lore-short"
        ).start()
        return self._view(s)

    def _step(self, s: dict[str, Any], text: str) -> None:
        s["short"]["step"] = text
        self._save(s)

    def _short(self, s: dict[str, Any], voice: str) -> None:
        try:
            s["short"].update(self._cut(s, voice), status="ready", step="")
        except Exception as e:
            log.exception("lore short failed")
            s["short"].update(status="failed", error=str(e) or type(e).__name__)
        self._making.discard(s["id"])
        self._save(s)

    def _cut(self, s: dict[str, Any], voice: str) -> dict[str, Any]:
        from sphura.application.clips import shorts_folder
        from sphura.domain.models import AspectRatio, Clip, TextOverlay, TimeRange
        from sphura.pipeline.fx_context import TOGGLES

        segs, scenes = s["segments"], s["scenes"]
        aid = LS.main_asset(segs, scenes)
        asset = self._assets.get(aid) if aid else None
        if aid is None or asset is None or asset.media_info is None:
            raise SphuraError("The video these scenes come from isn't in SPHURA any more")
        pid = next(sc["project_id"] for sc in scenes.values() if sc["asset_id"] == aid)
        src_s = float(asset.media_info.duration_s)
        spans = [LS.quote_span(x, scenes, aid) if x["kind"] == "quote" else None for x in segs]
        said = [{"kind": "fact", "text": x["text"]} for x, sp in zip(segs, spans, strict=True)
                if sp is None]  # fmt: skip
        durs = iter(self._vo.durations(said, voice, s["game"]))
        dur_per = [None if sp is not None else next(durs) for sp in spans]
        self._step(s, "Cutting the footage")
        cut = LS.cut_short(segs, spans, dur_per, scenes, self._repo.scenes(asset_id=aid), aid,
                           src_s)  # fmt: skip
        if not cut["parts"]:
            raise SphuraError("No footage could be matched to the script")
        old_id = (s.get("short") or {}).get("clip_id")
        clip = self._clip_repo.get(old_id) if old_id else None
        if clip is None or clip.asset_id != aid:
            clip = Clip(project_id=pid, asset_id=aid, title=s["title"], segments=[],
                        aspect=AspectRatio.VERTICAL, candidate_id=f"lore:{s['id']}")  # fmt: skip
        clip.title = s["title"]
        clip.segments = [TimeRange(p["start_s"], p["end_s"]) for p in cut["parts"]]
        # Game sound low under the narrator, full when a quote is heard from the game
        clip.segment_audio = [{"gain_db": 0.0 if p["game"] else -9.0, "mute": False}
                              for p in cut["parts"]]  # fmt: skip
        clip.effects, clip.captions, clip.crop_path = [], [], []
        first = cut["starts"][0] + 2.5 if cut["starts"] else 3.0
        clip.overlays = [TextOverlay(s["title"], 0.1, round(min(3.0, first), 2), "hook")]
        t = 0.0
        for p in cut["parts"]:
            d = p["end_s"] - p["start_s"]
            if p["game"]:
                clip.overlays.append(TextOverlay(segs[p["line"]]["text"], round(t, 2),
                                                 round(t + d, 2), "plain", y=0.62))  # fmt: skip
            t += d
        name = self._queries.project(pid).name
        # Narration-led: no punch-ins, shakes or cold open unless switched on in the editor
        fx_off = clip.publish.get("fx_off") if clip.publish.get("lore_script") else sorted(TOGGLES)
        clip.publish = {**_copy(s), "export_dir": str(shorts_folder(name) / "lore"),
                        "lore_script": s["id"], "fx_off": fx_off}  # fmt: skip
        self._clip_repo.save(clip)
        self._step(s, "Laying the narration")
        self._vo.apply(clip, voice, said, starts=cut["starts"])
        warns = list(cut["warnings"])
        try:
            self._clips.set_music(clip.id, "auto")
        except Exception as e:
            warns.append(f"No music added: {e}")
        self._step(s, "Rendering")
        job = self._clips.rerender(clip.id)
        return {"clip_id": clip.id, "project_id": pid, "job_id": job.id, "warnings": warns,
                "seconds": cut["duration_s"], "made_at": _now()}  # fmt: skip


def _copy(s: dict[str, Any]) -> dict[str, Any]:
    """Title, description with source credits (CC BY-SA asks for them) and hashtags."""
    seen, credits = set(), []
    for p in s["passages"].values():
        if p.get("url") and p["url"] not in seen:
            seen.add(p["url"])
            credits.append(f"{p['site']}: {p['page']} ({p['url']}) {p.get('license', '')}".strip())
    game = {"gow": "#GodOfWar #GodOfWarRagnarok", "pbz": "#PhantomBladeZero"}.get(s["game"], "")
    desc = s["idea"].get("pitch", "")
    if any(x["kind"] == "theory" for x in s["segments"]):
        desc += "\n\nParts of this are fan theories, not confirmed lore."
    if credits:
        desc += "\n\nSources:\n" + "\n".join(credits[:8])
    return {
        "title": s["title"][:100],
        "description": desc.strip(),
        "hashtags": f"{game} #Lore #Shorts".strip(),
        "edited": True,
    }
