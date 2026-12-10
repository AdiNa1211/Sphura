"""Publish finished Shorts and highlight reels to the connected YouTube channel.

Only the user starts an upload, after a confirmation in the UI; the server also refuses a
request without `confirmed`. Uploads run one at a time in the background with the resumable
protocol. SPHURA creates new videos only: it never updates or deletes one on YouTube.
"""

from __future__ import annotations

import contextlib
import json
import logging
import secrets
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sphura.application.clips import final_fresh
from sphura.domain.errors import ConflictError, NotFoundError, SphuraError
from sphura.domain.models import JobStatus
from sphura.infrastructure.persistence.sqlite.publish import (
    ACTIVE,
    Publish,
    SqlitePublishRepository,
)
from sphura.infrastructure.youtube import client as yt
from sphura.infrastructure.youtube.secure import delete_secret, read_secret, write_secret

log = logging.getLogger(__name__)

SHORT_MAX_S = 180.0  # square or vertical and up to 3 minutes: YouTube files it as a Short
UPLOADS_PER_DAY = 100  # videos.insert bucket, default allocation
UNITS_PER_DAY = 10_000  # everything else
LONG_UPLOAD_S = 15 * 60  # channels without phone verification stop at 15 minutes
RETRY_WAITS = (2, 5, 10, 20, 40, 60, 60, 60)
PRIVACY = ("public", "unlisted", "private")
THUMB_MAX = 50 * 1024**2
THUMB_VERSION = "2"  # bump when the covers are made differently
THUMB_LABELS = {
    "title0": "Best moment with title", "frame0": "Best moment", "title1": "Moment 2 with title",
    "frame1": "Moment 2", "frame2": "Moment 3",
}  # fmt: skip


def pacific_day(now: datetime | None = None) -> str:
    """YouTube quotas reset at midnight Pacific time (DST: 2nd Sunday of March to the
    1st Sunday of November), computed here so no time-zone database is needed."""
    now = now or datetime.now(UTC)
    y = now.year

    def sunday(month: int, nth: int) -> datetime:
        d = date(y, month, 1)
        d += timedelta(days=(6 - d.weekday()) % 7 + 7 * (nth - 1))
        return datetime(d.year, d.month, d.day, tzinfo=UTC)

    dst = sunday(3, 2) + timedelta(hours=10) <= now < sunday(11, 1) + timedelta(hours=9)
    return (now - timedelta(hours=7 if dst else 8)).date().isoformat()


def tags_length(tags: list[str]) -> int:
    """YouTube counts commas between tags, and quotes around tags with spaces."""
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


def clean_tags(raw: list[str] | str) -> list[str]:
    items = raw.replace("#", ",").split(",") if isinstance(raw, str) else raw
    out: list[str] = []
    for t in items:
        t = str(t).strip().lstrip("#").replace("<", "").replace(">", "").strip()
        if t and t.lower() not in {o.lower() for o in out}:
            out.append(t[:100])
    return out


def _scr(pub: dict[str, Any], kind: str) -> float:
    return float((pub.get("screens") or {}).get(kind, {}).get("duration_s") or 0.0)


def file_key(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


class PublishService:
    def __init__(self, repo: SqlitePublishRepository, data_dir: Path, clips: Any,
                 clip_repo: Any, reels: Any, probe: Any, sample: Any,
                 thumbs: Any = None) -> None:  # fmt: skip
        self._repo = repo
        self._dir = data_dir / "youtube"
        self._clips = clips  # ClipService: AI copy
        self._clip_repo = clip_repo
        self._reels = reels
        self._probe = probe
        self._sample = sample  # (uri, times, width) -> jpeg bytes
        self._maker = thumbs  # ThumbMaker: best moments and title covers
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._closing = threading.Event()
        self._live: dict[str, dict[str, Any]] = {}  # running upload: stop event, speed samples
        self._flows: dict[str, tuple[str, str, float]] = {}  # oauth state -> verifier, redirect
        self._worker: threading.Thread | None = None
        self._tokens: yt.Tokens | None = None

    # ---------- lifecycle ----------

    def start(self) -> None:
        for p in self._repo.interrupted():  # a restart resumes from YouTube's confirmed byte
            if p.status == "exporting":  # the export job resumes in the render queue
                continue
            self._repo.update(p, status="finishing" if p.video_id else "queued", step="")
        self._closing.clear()
        self._worker = threading.Thread(target=self._run, daemon=True, name="publish")
        self._worker.start()

    def stop(self) -> None:
        self._closing.set()
        with self._lock:
            for live in self._live.values():
                live["shutdown"] = True
                live["stop"].set()
        self._wake.set()

    # ---------- local state ----------

    def _state(self) -> dict[str, Any]:
        try:
            return dict(json.loads((self._dir / "state.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}

    def _save_state(self, s: dict[str, Any]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._dir / "state.tmp"
        tmp.write_text(json.dumps(s), encoding="utf-8")
        tmp.replace(self._dir / "state.json")

    def _spend(self, bucket: str, units: int) -> None:
        with self._lock:
            s = self._state()
            q = s.get("quota") or {}
            if q.get("day") != pacific_day():
                q = {"day": pacific_day(), "uploads": 0, "units": 0}
            q[bucket] = q.get(bucket, 0) + units
            s["quota"] = q
            self._save_state(s)

    def quota(self) -> dict[str, Any]:
        q = self._state().get("quota") or {}
        if q.get("day") != pacific_day():
            q = {"day": pacific_day(), "uploads": 0, "units": 0}
        return {
            **q,
            "uploads_max": UPLOADS_PER_DAY,
            "units_max": UNITS_PER_DAY,
            "note": "Estimated from SPHURA's own calls; resets at midnight Pacific time",
        }

    def _client_cfg(self) -> dict[str, str] | None:
        raw = read_secret(self._dir / "client.bin")
        return dict(json.loads(raw)) if raw else None

    def _auth(self) -> dict[str, Any] | None:
        try:
            raw = read_secret(self._dir / "auth.bin")
        except OSError:
            return None
        return dict(json.loads(raw)) if raw else None

    def _save_auth(self, data: dict[str, Any]) -> None:
        write_secret(self._dir / "auth.bin", json.dumps(data).encode())

    def _yt(self) -> yt.YouTubeClient:
        cfg, auth = self._client_cfg(), self._auth()
        if not cfg:
            raise SphuraError("Add your Google OAuth client first (YouTube publishing setup).")
        if not auth or not auth.get("refresh_token"):
            raise yt.AuthExpired("Connect your YouTube channel first.", "no_token")
        with self._lock:
            if (
                self._tokens is None
                or self._tokens.data.get("refresh_token") != auth["refresh_token"]
            ):
                self._tokens = yt.Tokens(cfg, auth, self._save_auth)
            return yt.YouTubeClient(self._tokens, self._spend)

    def _expired(self, e: yt.AuthExpired) -> None:
        with self._lock:
            auth = self._auth() or {}
            auth["expired"] = str(e)
            self._save_auth(auth)

    # ---------- connection ----------

    def status(self) -> dict[str, Any]:
        cfg, auth = self._client_cfg(), self._auth() or {}
        return {
            "client": bool(cfg),
            "client_id": (cfg or {}).get("client_id", "")[:12] + "…" if cfg else "",
            "connected": bool(auth.get("refresh_token")),
            "expired": auth.get("expired"),
            "channel": auth.get("channel"),
            "quota": self.quota(),
        }

    def set_client(self, text: str) -> dict[str, Any]:
        """The OAuth client JSON downloaded from Google Cloud (application type: Desktop app)."""
        try:
            data = json.loads(text)
        except ValueError:
            raise SphuraError("That isn't the JSON file Google gives for an OAuth client") from None
        c = data.get("installed") if isinstance(data, dict) else None
        if not c and isinstance(data, dict) and data.get("web"):
            raise SphuraError("This is a 'Web application' client. Create one of type "
                              "'Desktop app' instead.")  # fmt: skip
        if not c or not c.get("client_id") or not c.get("client_secret"):
            raise SphuraError("The file has no Desktop app client id and secret")
        old = self._client_cfg()
        write_secret(
            self._dir / "client.bin",
            json.dumps({"client_id": c["client_id"], "client_secret": c["client_secret"]}).encode(),
        )
        if old and old.get("client_id") != c["client_id"]:
            delete_secret(self._dir / "auth.bin")  # tokens belong to the old client
            self._tokens = None
        return self.status()

    def analytics_enabled(self) -> bool:
        return (self._dir / "analytics.on").is_file()

    def set_analytics(self, on: bool) -> None:
        """Turning it on only adds the read-only analytics permission the next time the
        channel is connected; nothing changes for an existing sign-in."""
        flag = self._dir / "analytics.on"
        if on:
            self._dir.mkdir(parents=True, exist_ok=True)
            flag.write_text("1", encoding="utf-8")
        elif flag.is_file():
            flag.unlink()

    def analytics_granted(self) -> bool:
        return yt.ANALYTICS_SCOPE in str((self._auth() or {}).get("scope", "")).split()

    def finished(self) -> list[Publish]:
        return [p for p in self._repo.all() if p.status == "done" and p.video_id]

    def store_meta(self, p: Publish, meta: dict[str, Any]) -> None:
        self._repo.update(p, meta=meta)

    def client(self) -> yt.YouTubeClient:
        return self._yt()

    def connect(self, redirect: str) -> str:
        cfg = self._client_cfg()
        if not cfg:
            raise SphuraError("Add your Google OAuth client first")
        verifier, challenge = yt.pkce()
        state = secrets.token_urlsafe(24)
        with self._lock:
            now = time.time()
            self._flows = {k: v for k, v in self._flows.items() if now - v[2] < 900}
            self._flows[state] = (verifier, redirect, now)
        scopes = [*yt.SCOPES, yt.ANALYTICS_SCOPE] if self.analytics_enabled() else yt.SCOPES
        return yt.auth_url(cfg["client_id"], redirect, state, challenge, scopes)

    def callback(self, state: str, code: str | None, error: str | None) -> dict[str, Any]:
        with self._lock:
            flow = self._flows.pop(state, None)
        if flow is None:
            raise SphuraError(
                "This sign-in link is old or was already used. Start again in SPHURA."
            )
        if error or not code:
            raise SphuraError("Google sign-in was cancelled" if error == "access_denied"
                              else f"Google sign-in failed: {error or 'no code'}")  # fmt: skip
        cfg = self._client_cfg()
        if not cfg:
            raise SphuraError("The OAuth client was removed meanwhile")
        tok = yt.exchange_code(cfg, code, flow[1], flow[0])
        granted = set(str(tok.get("scope", "")).split())
        missing = [s for s in yt.SCOPES if s not in granted]
        old = self._auth() or {}
        data = {
            "refresh_token": tok.get("refresh_token") or old.get("refresh_token"),
            "access_token": tok["access_token"],
            "expires_at": time.time() + int(tok.get("expires_in", 3600)),
            "scope": tok.get("scope", ""),
        }
        self._save_auth(data)
        self._tokens = None
        if missing:
            raise SphuraError("YouTube access wasn't granted. On Google's screen, tick the "
                              "YouTube permission and try again.")  # fmt: skip
        data["channel"] = self._yt().channel()
        self._save_auth({**(self._auth() or {}), "channel": data["channel"]})
        return self.status()

    def disconnect(self) -> dict[str, Any]:
        with self._lock:  # uploads in progress stop; Retry continues them after reconnecting
            for live in self._live.values():
                live["reason"] = (
                    "Stopped because YouTube was disconnected. Connect again, then Retry."
                )
                live["stop"].set()
        auth = self._auth() or {}
        if auth.get("refresh_token"):
            yt.revoke(auth["refresh_token"])
        delete_secret(self._dir / "auth.bin")
        self._tokens = None
        return self.status()

    def _cached(self, key: str, ttl_s: float, fetch: Any) -> Any:
        s = self._state()
        hit = (s.get("cache") or {}).get(key)
        if hit and time.time() - hit["t"] < ttl_s:
            return hit["v"]
        v = fetch()
        with self._lock:
            s = self._state()
            s.setdefault("cache", {})[key] = {"t": time.time(), "v": v}
            self._save_state(s)
        return v

    def options(self, refresh: bool = False) -> dict[str, Any]:
        """Playlists, upload categories and languages for the connected channel."""
        c = self._yt()
        auth = self._auth() or {}
        ch = auth.get("channel") or {}
        region = ch.get("country") or "US"
        try:
            return {
                "playlists": self._cached(f"pl:{ch.get('id')}", 0 if refresh else 600, c.playlists),
                "categories": self._cached(
                    f"cat:{region}", 86400 * 7, lambda: c.categories(region)
                ),
                "languages": self._cached("lang", 86400 * 30, c.languages),
                "last": self._state().get("last") or {},
            }
        except yt.AuthExpired as e:
            self._expired(e)
            raise

    def my_videos(self, page: str = "", refresh: bool = False) -> dict[str, Any]:
        """The connected channel's own uploads, 50 a page; the first page is cached 10 min."""
        c = self._yt()
        ch = (self._auth() or {}).get("channel") or {}
        try:
            pl = self._cached(f"up:{ch.get('id')}", 86400 * 30, c.uploads_playlist)
            if page:
                return c.my_videos(pl, page)
            return dict(self._cached(f"vids:{ch.get('id')}", 0 if refresh else 600,
                                     lambda: c.my_videos(pl)))  # fmt: skip
        except yt.AuthExpired as e:
            self._expired(e)
            raise

    def published_ids(self) -> set[str]:
        return {p.video_id for p in self._repo.all() if p.video_id}

    # ---------- preparing ----------

    def _source(self, kind: str, sid: str) -> dict[str, Any]:
        if kind == "clip":
            clip = self._clip_repo.get(sid)
            if clip is None:
                raise NotFoundError("Short not found")
            out = self._clip_repo.output_of(sid)
            pub = clip.publish
            voice = any(e["type"] == "voiceover" and e.get("lines") for e in clip.effects)
            tags = clean_tags(str(pub.get("hashtags", "")))
            if pub.get("game"):
                tags = clean_tags([str(pub["game"]), *tags])
            desc = str(pub.get("description", "")).strip()
            if pub.get("hashtags") and str(pub["hashtags"]) not in desc:
                desc = f"{desc}\n\n{pub['hashtags']}".strip()
            return {
                "file": out, "title": str(pub.get("youtube_title") or clip.title),
                "description": desc, "tags": tags, "ai_voice": voice,
                "fresh": final_fresh(clip, Path(out)) if out else False,
                "name": clip.title, "peak": None, "thumb": None,
                "screens": (_scr(pub, "start"), _scr(pub, "end")),
            }  # fmt: skip
        if kind == "reel":
            reel = self._reels.get(sid)
            out = reel.get("output") or {}
            txt = Path(out["path"]).with_suffix(".txt") if out.get("path") else None
            desc = (
                txt.read_text(encoding="utf-8")
                if txt and txt.is_file()
                else out.get("description", "")
            )
            return {
                "file": out.get("path"), "title": str(out.get("title") or reel.get("title", "")),
                "description": desc.strip(), "tags": clean_tags(str(out.get("hashtags", ""))),
                "ai_voice": False, "fresh": True, "name": reel.get("title", "Highlight reel"),
                "thumb": out.get("thumbnail"), "screens": (0.0, 0.0),
            }  # fmt: skip
        raise SphuraError("unknown kind")

    def prepare(self, kind: str, sid: str) -> dict[str, Any]:
        src = self._source(kind, sid)
        path = Path(src["file"]) if src["file"] else None
        if path is None or not path.is_file():
            raise SphuraError(
                "Export it first: there's no finished video file to publish yet."
                if kind == "clip"
                else "The reel's video file is missing. Generate the reel again."
            )
        info = self._probe.probe(str(path))
        v = info.primary_video
        w, h, dur = v.display_width, v.display_height, float(info.duration_s)
        short = dur <= SHORT_MAX_S and h >= w
        thumbs = self._thumbs(
            kind, sid, path, dur, w, h, src.get("thumb"), src["title"], src["screens"]
        )
        st = self.status()
        prev = [self._view(p) for p in self._repo.of_source(kind, sid)]
        warnings = []
        if src["fresh"] is not True:
            warnings.append("You edited this Short after its last export (or SPHURA can't "
                            "tell). Publishing exports it again first, with your start and "
                            "end screens, and uploads that file.")  # fmt: skip
        long_ok = ((st.get("channel") or {}).get("long_uploads") or "") == "allowed"
        if dur > LONG_UPLOAD_S and not long_ok:
            warnings.append("Videos over 15 minutes need a verified channel (phone "
                            "verification in YouTube). The upload may be refused.")  # fmt: skip
        key = file_key(path)
        done = next((p for p in prev if p["status"] == "done" and p["file_key"] == key), None)
        return {
            "kind": kind, "source_id": sid, "file": str(path), "file_key": key,
            "size_bytes": path.stat().st_size, "duration_s": round(dur, 2), "width": w,
            "height": h, "is_short": short, "short_reason": _short_reason(dur, w, h),
            "title": src["title"][:100], "description": src["description"],
            "tags": src["tags"], "ai_voice": src["ai_voice"], "fresh": src["fresh"],
            "name": src["name"], "thumbnails": thumbs, "previous": prev,
            "already": done, "warnings": warnings, "connection": st,
        }  # fmt: skip

    def _thumbs(self, kind: str, sid: str, path: Path, dur: float, w: int, h: int,
                given: str | None, title: str = "",
                skip: tuple[float, float] = (0.0, 0.0)) -> list[dict[str, str]]:  # fmt: skip
        folder = self._dir / "thumbs"
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        if given and Path(given).is_file():
            out.append({"id": "given", "label": "Made with the reel", "path": given})
        stamp = folder / f"{kind}_{sid}.key"
        key = f"{file_key(path)}|{title}|{skip}|{THUMB_VERSION}"
        if not stamp.is_file() or stamp.read_text() != key or not self._thumb_files(kind, sid):
            with contextlib.suppress(Exception):  # covers are a convenience; upload one instead
                self._make_covers(kind, sid, path, dur, w >= h, title, folder, skip)
                stamp.write_text(key)
        for t in self._thumbs_known(kind, sid):
            if t["id"] in THUMB_LABELS:
                out.append({**t, "label": THUMB_LABELS[t["id"]]})
        return out

    def _thumb_files(self, kind: str, sid: str) -> list[dict[str, str]]:
        return [t for t in self._thumbs_known(kind, sid) if t["id"] in THUMB_LABELS]

    def _make_covers(self, kind: str, sid: str, path: Path, dur: float, wide: bool,
                     title: str, folder: Path, skip: tuple[float, float]) -> None:  # fmt: skip
        for old in folder.glob(f"{kind}_{sid}_*.jpg"):
            old.unlink(missing_ok=True)
        if self._maker is None:
            times = [dur * f for f in (0.3, 0.5, 0.7)]
            for i, jpg in enumerate(self._sample(str(path), times, 1280 if wide else 720)):
                (folder / f"{kind}_{sid}_{i}.jpg").write_bytes(jpg)
            return
        picks = self._maker.pick(str(path), dur, not wide, 3, skip)
        work = folder / ".work"
        for i, t in enumerate(picks):  # best moments, lifted
            self._maker.render(str(path), t, folder / f"{kind}_{sid}_{i}.jpg", work, not wide)
        for i, (t, acc) in enumerate(zip(picks[:2], ("F26B21", "F2B84B"), strict=False)):
            if title.strip():  # the same moments with the title set big
                self._maker.render(str(path), t, folder / f"{kind}_{sid}_t{i}.jpg", work,
                                   not wide, title, acc)  # fmt: skip

    def thumb_path(self, kind: str, sid: str, tid: str) -> Path:
        if tid.startswith("custom_"):
            p = self._dir / "thumbs" / f"{Path(tid).name}"
            if p.is_file():
                return p
        for t in self._thumbs_known(kind, sid):
            if t["id"] == tid:
                return Path(t["path"])
        raise NotFoundError("thumbnail not found")

    def _thumbs_known(self, kind: str, sid: str) -> list[dict[str, str]]:
        folder = self._dir / "thumbs"
        out = []
        for tid in THUMB_LABELS:  # frame0 -> <kind>_<id>_0.jpg, title0 -> <kind>_<id>_t0.jpg
            n = tid[5:] if tid.startswith("frame") else "t" + tid[5:]
            out.append({"id": tid, "path": str(folder / f"{kind}_{sid}_{n}.jpg")})
        if kind == "reel":
            with contextlib.suppress(Exception):
                t = (self._reels.get(sid).get("output") or {}).get("thumbnail")
                if t:
                    out.append({"id": "given", "path": t})
        return [t for t in out if Path(t["path"]).is_file()]

    def save_thumb(self, data: bytes) -> dict[str, str]:
        if len(data) > THUMB_MAX:
            raise SphuraError("Thumbnails can be up to 50 MB")
        ext = (
            ".png"
            if data[:8] == b"\x89PNG\r\n\x1a\n"
            else ".jpg"
            if data[:3] == b"\xff\xd8\xff"
            else ""
        )
        if not ext:
            raise SphuraError("Use a JPEG or PNG image")
        folder = self._dir / "thumbs"
        folder.mkdir(parents=True, exist_ok=True)
        tid = f"custom_{secrets.token_hex(6)}{ext}"
        (folder / tid).write_bytes(data)
        return {"id": tid, "label": "Your image", "path": str(folder / tid)}

    def suggest(self, kind: str, sid: str) -> dict[str, Any]:
        """Fresh AI copy for a Short (the same writer as the editor's "Write new copy")."""
        if kind != "clip":
            src = self._source(kind, sid)
            return {"title": src["title"], "description": src["description"], "tags": src["tags"]}
        p = self._clips.propose_copy(sid)["proposed"]
        tags = clean_tags(str(p.get("hashtags", "")))
        desc = str(p.get("description", "")).strip()
        if p.get("hashtags"):
            desc = f"{desc}\n\n{p['hashtags']}".strip()
        return {"title": str(p.get("youtube_title", ""))[:100], "description": desc, "tags": tags}

    # ---------- publishing ----------

    def publish(self, req: dict[str, Any]) -> dict[str, Any]:
        if req.get("confirmed") is not True:
            raise SphuraError("Publishing needs your confirmation")
        st = self.status()
        if not st["connected"] or st["expired"]:
            raise SphuraError("Connect your YouTube channel first")
        kind, sid = str(req.get("kind")), str(req.get("source_id"))
        src = self._source(kind, sid)
        path = Path(src["file"]) if src["file"] else None
        # A Short whose export is older than its edit is exported again first: uploading the
        # old file loses what changed since (start and end screens are only in exports)
        stale = kind == "clip" and (src["fresh"] is not True or path is None or not path.is_file())
        if not stale and (path is None or not path.is_file()):
            raise SphuraError("The exported video file is missing. Export it again.")
        key = file_key(path) if path is not None and path.is_file() else ""
        if not stale and req.get("file_key") and req["file_key"] != key:
            raise ConflictError("The exported file changed since you opened this panel. "
                                "Close it and open Publish again.")  # fmt: skip
        mine = self._repo.of_source(kind, sid)
        if any(p.status in ACTIVE for p in mine):
            raise ConflictError("This video is already being published")
        done = next((p for p in mine if p.status == "done" and p.file_key == key), None)
        if done and not stale and not req.get("allow_repeat"):
            raise ConflictError("This exact file is already on YouTube. Tick 'Upload it again "
                                "as a new video' to publish a second copy.")  # fmt: skip
        if self.quota()["uploads"] >= UPLOADS_PER_DAY:
            raise SphuraError("Today's upload quota (100 uploads) is used up. It resets at "
                              "midnight Pacific time.")  # fmt: skip
        meta = self._meta(req)
        thumb = None
        if req.get("thumbnail"):
            thumb = str(self.thumb_path(kind, sid, str(req["thumbnail"])))
        known = self._thumbs_known(kind, sid)
        preview = thumb or (known[0]["path"] if known else None)  # for the history list
        ch = st["channel"] or {}
        export_job = self._clips.rerender(sid).id if stale else None
        p = Publish(
            kind=kind, source_id=sid, file_path=str(path or ""), file_key=key,
            title=meta["body"]["snippet"]["title"],
            size_bytes=path.stat().st_size if key and path is not None else 0,
            status="exporting" if export_job else "queued",
            step="Exporting your latest edit" if export_job else "",
            meta={**meta, "thumbnail": thumb, "preview": preview,
                  "playlist_id": req.get("playlist_id") or None,
                  "playlist_title": req.get("playlist_title") or "",
                  "is_short": bool(req.get("is_short")), "export_job": export_job},
            channel_id=ch.get("id", ""), channel_title=ch.get("title", ""),
        )  # fmt: skip
        self._repo.add(p)
        with self._lock:
            s = self._state()
            s["last"] = {
                k: req.get(k)
                for k in (
                    "category_id",
                    "made_for_kids",
                    "language",
                    "audio_language",
                    "privacy",
                    "notify",
                )
            }
            self._save_state(s)
        self._wake.set()
        return self._view(p)

    def _meta(self, req: dict[str, Any]) -> dict[str, Any]:
        title = str(req.get("title", "")).strip()
        desc = str(req.get("description", "")).strip()
        if not title:
            raise SphuraError("Add a title")
        if len(title) > 100:
            raise SphuraError("Titles can be up to 100 characters")
        if any(c in title + desc for c in "<>"):
            raise SphuraError("YouTube doesn't allow < or > in titles and descriptions")
        if len(desc.encode()) > 5000:
            raise SphuraError("Descriptions can be up to 5,000 bytes")
        tags = clean_tags(req.get("tags") or [])
        if tags_length(tags) > 500:
            raise SphuraError("Tags can be up to 500 characters in total")
        privacy = str(req.get("privacy", ""))
        if privacy not in PRIVACY:
            raise SphuraError("Choose Public, Unlisted or Private")
        kids = req.get("made_for_kids")
        if not isinstance(kids, bool):
            raise SphuraError("Choose whether the video is made for kids")
        status: dict[str, Any] = {"privacyStatus": privacy, "selfDeclaredMadeForKids": kids,
                                  "containsSyntheticMedia": bool(req.get("synthetic")),
                                  "embeddable": True}  # fmt: skip
        when = None
        if req.get("publish_at"):
            try:
                when = datetime.fromisoformat(str(req["publish_at"]).replace("Z", "+00:00"))
            except ValueError:
                raise SphuraError("The scheduled time isn't valid") from None
            if when.tzinfo is None:
                raise SphuraError("The scheduled time needs a time zone")
            if when < datetime.now(UTC) + timedelta(minutes=10):
                raise SphuraError("Schedule at least 10 minutes ahead")
            # YouTube keeps a scheduled video private until its time comes
            status["privacyStatus"] = "private"
            status["publishAt"] = when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        snippet: dict[str, Any] = {"title": title, "description": desc, "tags": tags,
                                   "categoryId": str(req.get("category_id") or "20")}  # fmt: skip
        if req.get("language"):
            snippet["defaultLanguage"] = str(req["language"])
        if req.get("audio_language"):
            snippet["defaultAudioLanguage"] = str(req["audio_language"])
        return {
            "body": {"snippet": snippet, "status": status},
            "notify": req.get("notify", True) is not False,
            "visibility": privacy,
            "publish_at": status.get("publishAt"),
        }

    def cancel(self, pid: str) -> dict[str, Any]:
        p = self._get(pid)
        if p.video_id:
            raise ConflictError("It's already on YouTube, so it can't be cancelled here. "
                                "Remove it in YouTube Studio if you need to.")  # fmt: skip
        with self._lock:
            live = self._live.get(pid)
            if live:
                live["stop"].set()
            elif p.status in ("queued", "failed", "exporting"):
                self._repo.update(p, status="cancelled", step="", session_uri=None)
        return self._view(self._get(pid))

    def retry(self, pid: str) -> dict[str, Any]:
        p = self._get(pid)
        if p.status not in ("failed", "cancelled"):
            raise ConflictError("Only failed or cancelled uploads can be retried")
        if not p.video_id:
            path = Path(p.file_path)
            if not path.is_file() or file_key(path) != p.file_key:
                raise ConflictError("The exported file changed or moved since. Open Publish "
                                    "again to upload the current version.")  # fmt: skip
            self._repo.update(
                p,
                status="queued",
                error=None,
                step="",
                session_uri=p.session_uri if p.status == "failed" else None,
            )
        else:  # the video exists: only the thumbnail and playlist steps run again
            self._repo.update(p, status="finishing", error=None, step="")
        self._wake.set()
        return self._view(self._get(pid))

    def history(self) -> list[dict[str, Any]]:
        return [self._view(p) for p in self._repo.all()]

    def refresh_stats(self) -> list[dict[str, Any]]:
        done = [p for p in self._repo.all() if p.status == "done" and p.video_id]
        if done:
            try:
                stats = self._yt().stats([p.video_id for p in done if p.video_id])
            except yt.AuthExpired as e:
                self._expired(e)
                raise
            now = datetime.now(UTC).isoformat()
            for p in done:
                s = stats.get(p.video_id or "")
                self._repo.update(
                    p, stats={**s, "at": now} if s else {**p.stats, "gone": True, "at": now}
                )
        return self.history()

    def _get(self, pid: str) -> Publish:
        p = self._repo.get(pid)
        if p is None:
            raise NotFoundError("upload not found")
        return p

    def _view(self, p: Publish) -> dict[str, Any]:
        d = p.to_dict()
        d.pop("session_uri", None)
        d["url"] = (
            (
                f"https://www.youtube.com/shorts/{p.video_id}"
                if p.meta.get("is_short")
                else f"https://www.youtube.com/watch?v={p.video_id}"
            )
            if p.video_id
            else None
        )
        d["studio_url"] = (
            f"https://studio.youtube.com/video/{p.video_id}/edit" if p.video_id else None
        )
        d["can_cancel"] = not p.video_id and p.status in ("exporting", "queued", "uploading",
                                                          "failed")  # fmt: skip
        d["can_retry"] = p.status in ("failed", "cancelled")
        live = self._live.get(p.id)
        if live:
            d["speed_bps"], d["eta_s"] = live.get("speed"), live.get("eta")
        d["thumbnail"] = p.meta.get("thumbnail") or p.meta.get("preview")
        return d

    # ---------- worker ----------

    def _run(self) -> None:
        while not self._closing.is_set():
            self._wake.wait(5)
            self._wake.clear()
            while not self._closing.is_set():
                todo = [p for p in self._repo.all()
                        if p.status in ("exporting", "queued", "finishing")]  # fmt: skip
                if not todo:
                    break
                p = min(todo, key=lambda x: x.created_at)
                try:
                    self._work(p)
                except Exception as e:  # never kill the worker
                    log.exception("publish %s failed", p.id)
                    self._repo.update(p, status="failed", error=str(e) or type(e).__name__, step="")

    def _work(self, p: Publish) -> None:
        live = {"stop": threading.Event(), "samples": [], "shutdown": False}
        with self._lock:
            self._live[p.id] = live
        try:
            if p.status == "exporting" and not self._await_export(p, live):
                return
            if not p.video_id:
                video = self._upload(p, live)
                if video is None:
                    return
                self._repo.update(p, video_id=video["id"], status="processing",
                                  step="YouTube is processing the video", progress=1.0,
                                  published_at=datetime.now(UTC).isoformat())  # fmt: skip
            self._finish(p, live)
        except yt.AuthExpired as e:
            self._expired(e)
            self._repo.update(p, status="failed", step="", error=str(e))
        except yt.YouTubeError as e:
            self._repo.update(p, status="failed", step="", error=str(e))
        finally:
            with self._lock:
                self._live.pop(p.id, None)

    def _await_export(self, p: Publish, live: dict[str, Any]) -> bool:
        """Waits for the export started by publish(); then uploads exactly that file, after
        checking it is the Short as it is now (screens, cuts, text). False: stopped."""
        job_id = str(p.meta.get("export_job") or "")
        while True:
            if live["stop"].wait(2) or self._closing.is_set():
                if not live["shutdown"]:
                    self._repo.update(p, status="cancelled", step="")
                return False
            try:
                job = self._clips.job(job_id)
            except NotFoundError:
                self._repo.update(p, status="failed", step="", error="The export was lost. "
                                  "Export the Short, then publish again.")  # fmt: skip
                return False
            if job.status == JobStatus.SUCCEEDED:
                break
            if job.status in (JobStatus.FAILED, JobStatus.CANCELLED):
                why = job.error or ("cancelled" if job.status == JobStatus.CANCELLED else "")
                self._repo.update(p, status="failed", step="",
                                  error=f"The export didn't finish: {why}".strip(": "))  # fmt: skip
                return False
            pct = round(job.progress * 100)
            self._repo.update(p, step=f"Exporting your latest edit · {pct}%", progress=0.0)
        clip = self._clip_repo.get(p.source_id)
        out = self._clip_repo.output_of(p.source_id) if clip else None
        path = Path(out) if out else None
        if (
            clip is None
            or path is None
            or not path.is_file()
            or final_fresh(clip, path) is not True
        ):
            self._repo.update(p, status="failed", step="", error="The Short changed while it "
                              "was exporting. Open Publish again.")  # fmt: skip
            return False
        self._repo.update(p, status="queued", step="", file_path=str(path),
                          file_key=file_key(path), size_bytes=path.stat().st_size)  # fmt: skip
        return True

    def _upload(self, p: Publish, live: dict[str, Any]) -> dict[str, Any] | None:
        path = Path(p.file_path)
        if not path.is_file() or file_key(path) != p.file_key:
            raise yt.YouTubeError("The exported file changed or moved since you chose to "
                                  "publish it. Open Publish again.")  # fmt: skip
        c = self._yt()
        size = path.stat().st_size
        self._repo.update(p, status="uploading", step="Starting the upload", error=None)
        fails = 0
        last = [0.0]
        while True:
            try:
                if not p.session_uri:
                    uri = c.start_upload(p.meta["body"], size, p.meta.get("notify", True))
                    self._repo.update(p, session_uri=uri, sent_bytes=0)
                    at: int | dict[str, Any] = 0
                else:
                    at = c.offset(p.session_uri, size)
                    if at == -1:  # the session expired: nothing reached YouTube as a video
                        self._repo.update(p, session_uri=None, sent_bytes=0, progress=0.0)
                        continue
                if isinstance(at, dict):
                    return at
                self._repo.update(p, sent_bytes=at, progress=round(at / size, 4), step="")

                def progress(sent: int) -> None:
                    now = time.monotonic()
                    s = live["samples"]
                    s.append((now, sent))
                    while len(s) > 2 and now - s[0][0] > 8:
                        s.pop(0)
                    if len(s) > 1 and s[-1][0] > s[0][0]:
                        live["speed"] = (s[-1][1] - s[0][1]) / (s[-1][0] - s[0][0])
                        live["eta"] = (size - sent) / live["speed"] if live["speed"] > 0 else None
                    if now - last[0] > 1:
                        last[0] = now
                        self._repo.update(p, sent_bytes=sent, progress=round(sent / size, 4))

                res = c.send(p.session_uri or "", path, at, size, progress, live["stop"])
                if isinstance(res, dict):
                    return res
                fails = 0  # a 308 after a full send: loop asks for the offset again
            except yt.Stopped:
                if live["shutdown"]:
                    self._repo.update(p, step="Paused: continues when SPHURA starts again")
                elif live.get("reason"):
                    self._repo.update(p, status="failed", step="", error=live["reason"])
                else:
                    self._repo.update(p, status="cancelled", step="", session_uri=None)
                return None
            except yt.AuthExpired:
                raise
            except yt.YouTubeError as e:
                transient = e.reason == "network" or e.status >= 500 or e.status == 429
                if not transient or fails >= len(RETRY_WAITS):
                    raise
                wait = RETRY_WAITS[fails]
                fails += 1
                self._repo.update(p, step=f"Connection problem, retrying in {wait} s ({fails} of "
                                          f"{len(RETRY_WAITS)})")  # fmt: skip
                if live["stop"].wait(wait):
                    if live["shutdown"]:
                        return None
                    if live.get("reason"):
                        self._repo.update(p, status="failed", step="", error=live["reason"])
                    else:
                        self._repo.update(p, status="cancelled", step="", session_uri=None)
                    return None

    def _finish(self, p: Publish, live: dict[str, Any]) -> None:
        """Thumbnail and playlist after the upload. A problem here is a warning: the video
        is already on YouTube, so the upload itself never counts as failed."""
        c = self._yt()
        warnings = [
            w for w in p.warnings if not w.startswith("Thumbnail") and not w.startswith("Playlist")
        ]
        self._repo.update(p, status="finishing", step="Waiting for YouTube to process it")
        video = None
        for _ in range(60):  # up to ~10 minutes; Shorts take a custom thumbnail only after
            video = c.video(p.video_id or "")
            if video is None:
                break
            proc = (video.get("processingDetails") or {}).get("processingStatus")
            up = (video.get("status") or {}).get("uploadStatus")
            if up in ("rejected", "failed", "deleted") or proc in (
                "succeeded",
                "failed",
                "terminated",
            ):
                break
            if live["stop"].wait(10):
                return
        if video is None:
            warnings.append("YouTube can't find the video any more. It may have been removed.")
        else:
            vs = video.get("status") or {}
            if vs.get("uploadStatus") in ("rejected", "failed"):
                why = vs.get("rejectionReason") or vs.get("failureReason") or "no reason given"
                warnings.append(f"YouTube {vs['uploadStatus']} the video: {why}")
            want = p.meta.get("visibility")
            got = vs.get("privacyStatus")
            if not p.meta.get("publish_at") and want and got and got != want:
                warnings.append(f"YouTube set it to {got} instead of {want}. Check the "
                                "video in YouTube Studio.")  # fmt: skip
        if p.meta.get("thumbnail") and not p.meta.get("thumb_done") and video is not None:
            self._repo.update(p, step="Setting the thumbnail")
            try:
                c.set_thumbnail(p.video_id or "", Path(p.meta["thumbnail"]))
                self._repo.update(p, meta={**p.meta, "thumb_done": True})
            except yt.AuthExpired:
                raise
            except (yt.YouTubeError, OSError) as e:
                msg = str(e)
                if getattr(e, "status", 0) == 403:
                    msg = ("this channel can't use custom thumbnails yet (verify it with a "
                           "phone number in YouTube)")  # fmt: skip
                warnings.append(f"Thumbnail not set: {msg}")
        if p.meta.get("playlist_id") and not p.meta.get("playlist_done") and video is not None:
            self._repo.update(p, step="Adding to the playlist")
            try:  # done once only: a retry must not add the video to the playlist twice
                c.add_to_playlist(p.meta["playlist_id"], p.video_id or "")
                self._repo.update(p, meta={**p.meta, "playlist_done": True})
            except yt.AuthExpired:
                raise
            except yt.YouTubeError as e:
                warnings.append(f"Playlist not updated: {e}")
        self._repo.update(p, status="done", step="", warnings=warnings, error=None)


def _short_reason(dur: float, w: int, h: int) -> str:
    if h < w:
        return "Landscape, so YouTube treats it as a regular video"
    if dur > SHORT_MAX_S:
        return "Longer than 3 minutes, so YouTube treats it as a regular video"
    return "Vertical or square and up to 3 minutes: YouTube files it as a Short"
