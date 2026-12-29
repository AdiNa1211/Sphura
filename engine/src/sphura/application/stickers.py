"""Stickers and meme images for the editor: browse free catalogs, keep the ones you use in a
local library, add your own. A Short stores only a library id; the renderer reads the file."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sphura.domain.errors import InvalidMediaError, NotFoundError

log = logging.getLogger(__name__)

EMOJI_DATA = "https://cdn.jsdelivr.net/npm/emojibase-data@15.3.2/en/compact.json"
EMOJI_IMG = "https://cdn.jsdelivr.net/gh/googlefonts/noto-emoji@main/png/512/emoji_u{}.png"
EMOJI_ALT = (
    "https://raw.githubusercontent.com/googlefonts/noto-emoji/main/png/512/emoji_u{}.png",
    "https://cdn.jsdelivr.net/npm/emoji-datasource-google@15.1.2/img/google/64/{}.png",
)  # backups, tried in order if the first image host fails
MEME_DATA = "https://api.imgflip.com/get_memes"
HOSTS = {
    "cdn.jsdelivr.net",
    "raw.githubusercontent.com",
    "i.imgflip.com",
    "api.imgflip.com",
}  # the only places a sticker may be fetched from
MAX_BYTES = 8 * 1024 * 1024
CACHE_S = 24 * 3600
PAGE = 60
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"))


def _kind(data: bytes) -> str | None:
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return next((ext for magic, ext in _MAGIC if data.startswith(magic)), None)


def _get(url: str, limit: int = MAX_BYTES) -> bytes:
    host = urlparse(url).hostname or ""
    if urlparse(url).scheme != "https" or host not in HOSTS:
        raise InvalidMediaError("stickers can only come from the built-in catalogs")
    req = urllib.request.Request(url, headers={"user-agent": "SPHURA"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data: bytes = r.read(limit + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        log.warning("sticker fetch failed: %s", e)
        raise InvalidMediaError("could not reach the sticker catalog: check your internet") from e
    if len(data) > limit:
        raise InvalidMediaError("that image is too large")
    return data


class StickerService:
    def __init__(self, data_dir: Path) -> None:
        self._dir = data_dir / "stickers"
        self._index = self._dir / "library.json"
        self._brand = data_dir / "brand"
        self._lock = threading.Lock()

    # --- channel logo --------------------------------------------------------------------

    def logo(self) -> Path | None:
        """The channel logo drawn on every face-camera banner, when one is set."""
        return next(iter(sorted(self._brand.glob("logo.*"))), None)

    def set_logo(self, data: bytes) -> None:
        ext = _kind(data) if len(data) <= MAX_BYTES else None
        if ext is None:
            raise InvalidMediaError("the logo must be a PNG, JPG, GIF or WebP image up to 8 MB")
        self._brand.mkdir(parents=True, exist_ok=True)
        new = self._brand / f"logo.{ext}"
        new.write_bytes(data)
        for old in self._brand.glob("logo.*"):
            if old != new:
                old.unlink()

    # --- library -------------------------------------------------------------------------

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            out: dict[str, dict[str, Any]] = json.loads(self._index.read_text(encoding="utf-8"))
            return out
        except (OSError, ValueError):
            return {}

    def library(self) -> list[dict[str, Any]]:
        items = self._load()
        return [
            {"id": k, **v, "url": f"/v1/stickers/{k}/file"}
            for k, v in sorted(items.items(), key=lambda kv: -kv[1].get("added", 0))
            if (self._dir / v["file"]).is_file()
        ]

    def path(self, sticker_id: str) -> Path:
        meta = self._load().get(sticker_id)
        if not meta or not (self._dir / meta["file"]).is_file():
            raise NotFoundError("sticker not found")
        return self._dir / str(meta["file"])

    def _add(self, data: bytes, name: str, group: str) -> dict[str, Any]:
        ext = _kind(data)
        if ext is None:
            raise InvalidMediaError("that is not a PNG, JPG, GIF or WebP image")
        sid = hashlib.sha1(data).hexdigest()[:12]
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            (self._dir / f"{sid}.{ext}").write_bytes(data)
            items = self._load()
            items.setdefault(sid, {"file": f"{sid}.{ext}", "added": time.time()})
            items[sid].update({"name": name[:60] or "Sticker", "group": group})
            self._index.write_text(json.dumps(items), encoding="utf-8")
            meta = items[sid]
        return {"id": sid, **meta, "url": f"/v1/stickers/{sid}/file"}

    def upload(self, name: str, data: bytes) -> dict[str, Any]:
        if len(data) > MAX_BYTES:
            raise InvalidMediaError("that image is too large")
        return self._add(data, Path(name).stem, "mine")

    def import_url(self, url: str, name: str, group: str) -> dict[str, Any]:
        """Downloads a catalog image into the library (once); returns its library entry."""
        for sid, meta in self._load().items():
            if meta.get("source") == url and (self._dir / meta["file"]).is_file():
                return {"id": sid, **meta, "url": f"/v1/stickers/{sid}/file"}
        item = self._add(_get(url), name, group)
        with self._lock:
            items = self._load()
            if item["id"] in items:
                items[item["id"]]["source"] = url
                self._index.write_text(json.dumps(items), encoding="utf-8")
        return item

    def remove(self, sticker_id: str) -> None:
        with self._lock:
            items = self._load()
            meta = items.pop(sticker_id, None)
            if meta:
                (self._dir / meta["file"]).unlink(missing_ok=True)
                self._index.write_text(json.dumps(items), encoding="utf-8")

    # --- catalogs ------------------------------------------------------------------------

    def _cached(self, name: str, url: str) -> Any:
        f = self._dir / f"_{name}.json"
        try:
            if time.time() - f.stat().st_mtime < CACHE_S:
                return json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        try:
            data = json.loads(_get(url, 20 * 1024 * 1024))
        except ValueError as e:
            raise InvalidMediaError("the sticker catalog sent something unexpected") from e
        except InvalidMediaError:
            if f.is_file():  # offline: the last copy is better than nothing
                return json.loads(f.read_text(encoding="utf-8"))
            raise
        self._dir.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data), encoding="utf-8")
        return data

    def browse(self, source: str, q: str = "", page: int = 0) -> dict[str, Any]:
        q = q.strip().lower()
        if source == "emoji":
            rows = [
                {"name": e.get("label") or e.get("annotation", ""), "url": EMOJI_IMG.format(
                    "_".join(h for h in str(e["hexcode"]).lower().split("-") if h != "fe0f")),
                 "alt": [EMOJI_ALT[0].format(
                     "_".join(h for h in str(e["hexcode"]).lower().split("-") if h != "fe0f")),
                     EMOJI_ALT[1].format(str(e["hexcode"]).lower())],
                 "group": "emoji", "text": e.get("emoji", "")}
                for e in self._cached("emoji", EMOJI_DATA)
                if e.get("hexcode") and e.get("group") is not None
                and (not q or q in str(e.get("label", "")).lower()
                     or any(q in str(t).lower() for t in e.get("tags") or []))
            ]  # fmt: skip
        elif source == "memes":
            memes = self._cached("memes", MEME_DATA).get("data", {}).get("memes", [])
            rows = [{"name": m["name"], "url": m["url"], "group": "meme"}
                    for m in memes if not q or q in m["name"].lower()]  # fmt: skip
        else:
            raise InvalidMediaError("unknown sticker source")
        a = max(0, page) * PAGE
        return {"items": rows[a : a + PAGE], "more": len(rows) > a + PAGE, "total": len(rows)}


def sanitize(raw: list[dict[str, Any]] | None, lib: StickerService) -> list[dict[str, Any]]:
    """The stickers placed on a Short, checked: each needs a library image; the file's path
    is kept with it so the renderer needs no lookup."""
    out: list[dict[str, Any]] = []
    for s in raw or []:
        try:
            p = lib.path(str(s.get("sticker_id") or ""))
            a, b = float(s["start_s"]), float(s["end_s"])
            item = {
                "sticker_id": str(s["sticker_id"]), "path": str(p),
                "start_s": round(max(a, 0.0), 3), "end_s": round(max(b, a + 0.1), 3),
                "x": min(max(float(s.get("x", 0.5)), 0.0), 1.0),
                "y": min(max(float(s.get("y", 0.5)), 0.0), 1.0),
                "w": min(max(float(s.get("w", 0.3)), 0.03), 1.5),
                "rot": min(max(float(s.get("rot", 0.0)), -180.0), 180.0),
                "opacity": min(max(float(s.get("opacity", 1.0)), 0.05), 1.0),
                "name": re.sub(r"\s+", " ", str(s.get("name") or ""))[:60],
            }  # fmt: skip
        except (KeyError, TypeError, ValueError, NotFoundError):
            continue
        out.append(item)
    return out[:30]
