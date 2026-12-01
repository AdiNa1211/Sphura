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
    def __init__(self, repo: Any, llm: LLMProvider | None, root: Path) -> None:
        self._repo = repo  # SqliteLoreRepository
        self._llm = llm
        self._root = root
        self._lock = threading.Lock()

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
