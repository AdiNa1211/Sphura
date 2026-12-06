"""YouTube publishing through the official YouTube Data API v3 with OAuth 2.0 (desktop
loopback flow with PKCE). Uploads use the resumable protocol, so a dropped connection or a
restart continues from the last byte YouTube confirmed instead of starting again."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import os
import re
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sphura.domain.errors import SphuraError

log = logging.getLogger(__name__)

AUTH_URL = os.environ.get("SPHURA_GOOGLE_AUTH_URL", "https://accounts.google.com/o/oauth2/v2/auth")
TOKEN_URL = os.environ.get("SPHURA_GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
REVOKE_URL = os.environ.get("SPHURA_GOOGLE_REVOKE_URL", "https://oauth2.googleapis.com/revoke")
API = os.environ.get("SPHURA_YOUTUBE_API_BASE", "https://www.googleapis.com/youtube/v3/")
UPLOAD = os.environ.get(
    "SPHURA_YOUTUBE_UPLOAD_BASE", "https://www.googleapis.com/upload/youtube/v3/"
)
# force-ssl covers upload, thumbnails, playlists and reading the channel. SPHURA never
# calls videos.update or videos.delete, so an existing video is never changed.
SCOPES = ["https://www.googleapis.com/auth/youtube.force-ssl"]
# Optional, asked only after the user turns analytics on: read-only reports for the user's
# own videos (views, watch time, retention). Never changes or deletes anything.
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
ANALYTICS_API = os.environ.get(
    "SPHURA_YT_ANALYTICS_BASE", "https://youtubeanalytics.googleapis.com/v2/"
)
BLOCK = 256 * 1024
# Quota units (developers.google.com/youtube/v3/determine_quota_cost, Nov 2026):
# videos.insert has its own bucket of 100 calls a day; the rest share 10,000 units.
COST = {"list": 1, "thumbnail": 50, "playlist_item": 50}


class YouTubeError(SphuraError):
    def __init__(self, message: str, reason: str = "", status: int = 0) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


class AuthExpired(YouTubeError):
    """The sign-in was revoked, expired or lacks a permission: connect again."""


class Stopped(Exception):
    pass


FRIENDLY = {
    "quotaExceeded": "YouTube's daily API quota for your Google Cloud project is used up. "
    "It resets at midnight Pacific time.",
    "uploadLimitExceeded": "YouTube says this channel has reached its upload limit for now. "
    "Try again later.",
    "forbidden": "YouTube refused this request for the connected channel.",
    "insufficientPermissions": "The YouTube sign-in is missing a permission. Connect again.",
    "youtubeSignupRequired": "This Google account has no YouTube channel yet.",
    "invalidTitle": "YouTube rejected the title.",
    "invalidDescription": "YouTube rejected the description.",
    "invalidTags": "YouTube rejected the tags.",
    "invalidCategoryId": "That category can't be used for uploads.",
    "invalidPublishAt": "The scheduled time isn't valid.",
    "playlistNotFound": "The playlist wasn't found on the channel.",
    "videoNotFound": "YouTube can't find that video.",
}


def _error(code: int, body: bytes) -> YouTubeError:
    reason, message = "", ""
    try:
        err = json.loads(body or b"{}").get("error", {})
        if isinstance(err, str):  # OAuth token endpoint: {"error": "invalid_grant", ...}
            reason, message = err, json.loads(body).get("error_description", err)
        else:
            reason = (err.get("errors") or [{}])[0].get("reason", "") or err.get("status", "")
            message = err.get("message", "")
    except (ValueError, AttributeError):
        message = body[:200].decode("utf-8", "replace")
    text = FRIENDLY.get(reason) or message or f"YouTube returned HTTP {code}"
    if reason in ("invalid_grant", "insufficientPermissions", "authError") or code == 401:
        return AuthExpired(
            text if reason == "insufficientPermissions" else
            "The YouTube sign-in expired or was removed. Connect your channel again.",
            reason, code,
        )  # fmt: skip
    return YouTubeError(text, reason, code)


def iso_duration(text: str) -> float:
    """PT1H2M3S -> 3723.0; 0 when missing (live streams, processing)."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", text or "")
    if not m:
        return 0.0
    d, h, mi, se = (float(x) if x else 0.0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


def auth_url(client_id: str, redirect: str, state: str, challenge: str,
             scopes: list[str] | None = None) -> str:  # fmt: skip
    q = {
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(scopes or SCOPES), "state": state, "access_type": "offline",
        "prompt": "consent", "code_challenge": challenge, "code_challenge_method": "S256",
        "include_granted_scopes": "true",
    }  # fmt: skip
    return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"


def _post_form(url: str, form: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(url, urllib.parse.urlencode(form).encode(), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return dict(json.loads(r.read() or b"{}"))
    except urllib.error.HTTPError as e:
        raise _error(e.code, e.read()) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise YouTubeError(f"Couldn't reach Google: {e}", "network") from None


def exchange_code(
    client: dict[str, str], code: str, redirect: str, verifier: str
) -> dict[str, Any]:
    return _post_form(TOKEN_URL, {
        "code": code, "client_id": client["client_id"], "client_secret": client["client_secret"],
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier,
    })  # fmt: skip


def revoke(token: str) -> None:
    try:
        _post_form(REVOKE_URL, {"token": token})
    except YouTubeError as e:
        log.info("revoking the YouTube token failed: %s", e)


class Tokens:
    """Access token kept fresh from the refresh token; save() persists any change."""

    def __init__(self, client: dict[str, str], data: dict[str, Any],
                 save: Callable[[dict[str, Any]], None]) -> None:  # fmt: skip
        self._client = client
        self.data = data
        self._save = save
        self._lock = threading.Lock()

    def access(self, force: bool = False) -> str:
        with self._lock:
            if (
                not force
                and self.data.get("access_token")
                and time.time() < self.data.get("expires_at", 0) - 120
            ):
                return str(self.data["access_token"])
            if not self.data.get("refresh_token"):
                raise AuthExpired("Connect your YouTube channel first.", "no_token")
            r = _post_form(TOKEN_URL, {
                "client_id": self._client["client_id"],
                "client_secret": self._client["client_secret"],
                "refresh_token": self.data["refresh_token"], "grant_type": "refresh_token",
            })  # fmt: skip
            self.data["access_token"] = r["access_token"]
            self.data["expires_at"] = time.time() + int(r.get("expires_in", 3600))
            if r.get("refresh_token"):
                self.data["refresh_token"] = r["refresh_token"]
            self._save(self.data)
            return str(self.data["access_token"])


class YouTubeClient:
    def __init__(self, tokens: Tokens, spend: Callable[[str, int], None]) -> None:
        self._t = tokens
        self._spend = spend  # (bucket, units) for the local quota estimate

    # ---------- plain calls ----------

    def _call(self, method: str, url: str, body: Any = None, data: bytes | None = None,
              ctype: str = "application/json", cost: int = 1, bucket: str = "units",
              retry_auth: bool = True) -> dict[str, Any]:  # fmt: skip
        payload = (
            data if data is not None else (json.dumps(body).encode() if body is not None else None)
        )
        req = urllib.request.Request(url, payload, method=method)
        req.add_header("Authorization", f"Bearer {self._t.access()}")
        if payload is not None:
            req.add_header("Content-Type", ctype)
        self._spend(bucket, cost)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return dict(json.loads(raw)) if raw else {}
        except urllib.error.HTTPError as e:
            err = _error(e.code, e.read())
            if isinstance(err, AuthExpired) and e.code == 401 and retry_auth:
                self._t.access(force=True)  # an access token can die early; refresh once
                return self._call(method, url, body, data, ctype, cost, bucket, False)
            raise err from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise YouTubeError(f"Couldn't reach YouTube: {e}", "network") from None

    def _get(self, path: str, params: dict[str, str], cost: int = 1) -> dict[str, Any]:
        return self._call("GET", f"{API}{path}?{urllib.parse.urlencode(params)}", cost=cost)

    def report(self, params: dict[str, str]) -> dict[str, Any]:
        """One YouTube Analytics report for the signed-in channel."""
        q = {"ids": "channel==MINE", **params}
        return self._call("GET", f"{ANALYTICS_API}reports?{urllib.parse.urlencode(q)}")

    def channel(self) -> dict[str, Any]:
        items = self._get("channels", {"part": "snippet,status", "mine": "true"}).get("items", [])
        if not items:
            raise YouTubeError(FRIENDLY["youtubeSignupRequired"], "youtubeSignupRequired")
        c = items[0]
        sn = c.get("snippet", {})
        return {
            "id": c["id"], "title": sn.get("title", ""), "country": sn.get("country") or "",
            "thumbnail": ((sn.get("thumbnails") or {}).get("default") or {}).get("url", ""),
            "long_uploads": (c.get("status") or {}).get("longUploadsStatus", ""),
            "made_for_kids": (c.get("status") or {}).get("madeForKids"),
        }  # fmt: skip

    def playlists(self) -> list[dict[str, str]]:
        out, token = [], ""
        for _ in range(10):  # 500 playlists is plenty
            q = {"part": "snippet,status", "mine": "true", "maxResults": "50"}
            if token:
                q["pageToken"] = token
            data = self._get("playlists", q)
            out += [{"id": p["id"], "title": p["snippet"]["title"],
                     "privacy": (p.get("status") or {}).get("privacyStatus", "")}
                    for p in data.get("items", [])]  # fmt: skip
            token = data.get("nextPageToken", "")
            if not token:
                break
        return out

    def categories(self, region: str) -> list[dict[str, str]]:
        data = self._get("videoCategories", {"part": "snippet", "regionCode": region or "US"})
        return [{"id": c["id"], "title": c["snippet"]["title"]} for c in data.get("items", [])
                if c["snippet"].get("assignable")]  # fmt: skip

    def languages(self) -> list[dict[str, str]]:
        data = self._get("i18nLanguages", {"part": "snippet", "hl": "en"})
        return [
            {"id": i["snippet"]["hl"], "name": i["snippet"]["name"]} for i in data.get("items", [])
        ]

    def uploads_playlist(self) -> str:
        q = {"part": "contentDetails", "mine": "true"}
        items = self._get("channels", q).get("items", [])
        if not items:
            raise YouTubeError(FRIENDLY["youtubeSignupRequired"], "youtubeSignupRequired")
        return str(items[0]["contentDetails"]["relatedPlaylists"]["uploads"])

    def my_videos(self, playlist: str, page_token: str = "") -> dict[str, Any]:
        """One page (50) of the channel's uploads, newest first: 2 quota units."""
        q = {"part": "snippet,contentDetails,status", "playlistId": playlist, "maxResults": "50"}
        if page_token:
            q["pageToken"] = page_token
        data = self._get("playlistItems", q)
        ids = [i["contentDetails"]["videoId"] for i in data.get("items", [])]
        details: dict[str, dict[str, Any]] = {}
        if ids:
            q = {"part": "contentDetails,statistics,status", "id": ",".join(ids)}
            details = {v["id"]: v for v in self._get("videos", q).get("items", [])}
        out = []
        for it in data.get("items", []):
            sn, vid = it.get("snippet", {}), it["contentDetails"]["videoId"]
            d = details.get(vid, {})
            thumbs = sn.get("thumbnails") or {}
            dur = iso_duration((d.get("contentDetails") or {}).get("duration", ""))
            title = sn.get("title", "")
            out.append({
                "id": vid, "title": title,
                "published_at": (it["contentDetails"].get("videoPublishedAt")
                                 or sn.get("publishedAt")),
                "thumbnail": ((thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")),
                "duration_s": dur,
                "views": int((d.get("statistics") or {}).get("viewCount", 0) or 0),
                "privacy": (d.get("status") or it.get("status") or {}).get("privacyStatus", ""),
                # The API doesn't say whether a video is a Short: a hint, not a fact
                "short_guess": bool(dur and dur <= 180 and "#short" in title.lower()),
            })  # fmt: skip
        return {"items": out, "next": data.get("nextPageToken", ""),
                "total": (data.get("pageInfo") or {}).get("totalResults")}  # fmt: skip

    def video(self, video_id: str) -> dict[str, Any] | None:
        q = {"part": "status,processingDetails,snippet", "id": video_id}
        items = self._get("videos", q).get("items", [])
        return items[0] if items else None

    def stats(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(ids), 50):
            q = {"part": "statistics,status", "id": ",".join(ids[i : i + 50])}
            for v in self._get("videos", q).get("items", []):
                out[v["id"]] = {
                    **v.get("statistics", {}),
                    "privacy": (v.get("status") or {}).get("privacyStatus", ""),
                }
        return out

    def set_thumbnail(self, video_id: str, image: Path) -> None:
        ctype = "image/png" if image.suffix.lower() == ".png" else "image/jpeg"
        url = f"{UPLOAD}thumbnails/set?{urllib.parse.urlencode({'videoId': video_id})}"
        self._call("POST", url, data=image.read_bytes(), ctype=ctype, cost=COST["thumbnail"])

    def add_to_playlist(self, playlist_id: str, video_id: str) -> None:
        body = {
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        }
        self._call("POST", f"{API}playlistItems?part=snippet", body, cost=COST["playlist_item"])

    # ---------- resumable upload ----------

    def start_upload(self, meta: dict[str, Any], size: int, notify: bool) -> str:
        """Opens an upload session (no video exists until the last byte arrives)."""
        q = {"uploadType": "resumable", "part": "snippet,status",
             "notifySubscribers": "true" if notify else "false"}  # fmt: skip
        req = urllib.request.Request(
            f"{UPLOAD}videos?{urllib.parse.urlencode(q)}", json.dumps(meta).encode(), method="POST"
        )
        req.add_header("Authorization", f"Bearer {self._t.access()}")
        req.add_header("Content-Type", "application/json; charset=UTF-8")
        req.add_header("X-Upload-Content-Length", str(size))
        req.add_header("X-Upload-Content-Type", "video/*")
        self._spend("uploads", 1)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                loc = r.headers.get("Location")
        except urllib.error.HTTPError as e:
            raise _error(e.code, e.read()) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise YouTubeError(f"Couldn't reach YouTube: {e}", "network") from None
        if not loc:
            raise YouTubeError("YouTube didn't open an upload session", "no_session")
        return str(loc)

    def _conn(self, url: str) -> tuple[http.client.HTTPConnection, str]:
        u = urllib.parse.urlsplit(url)
        path = u.path + (f"?{u.query}" if u.query else "")
        if u.scheme == "https":
            return http.client.HTTPSConnection(
                u.netloc, timeout=60, context=ssl.create_default_context()
            ), path
        return http.client.HTTPConnection(u.netloc, timeout=60), path

    def offset(self, session: str, size: int) -> int | dict[str, Any]:
        """Bytes YouTube already has, or the finished video when the upload is complete.
        -1 means the session is gone (expired after about a week): start a new one."""
        conn, path = self._conn(session)
        try:
            conn.request("PUT", path, b"", {"Authorization": f"Bearer {self._t.access()}",
                                            "Content-Range": f"bytes */{size}",
                                            "Content-Length": "0"})  # fmt: skip
            r = conn.getresponse()
            body = r.read()
            if r.status in (200, 201):
                return dict(json.loads(body))
            if r.status == 308:
                rng = r.getheader("Range")  # bytes=0-12345
                return int(rng.rsplit("-", 1)[1]) + 1 if rng else 0
            if r.status in (404, 410):
                return -1
            raise _error(r.status, body)
        except (OSError, http.client.HTTPException) as e:
            raise YouTubeError(f"Couldn't reach YouTube: {e}", "network") from None
        finally:
            conn.close()

    def send(
        self,
        session: str,
        path: Path,
        start: int,
        size: int,
        progress: Callable[[int], None],
        stop: threading.Event,
    ) -> dict[str, Any] | int:
        """Streams the rest of the file from `start`. Returns the video when YouTube has
        it all, else the confirmed offset (after a 308)."""  # fmt: skip
        conn, upath = self._conn(session)
        try:
            conn.putrequest("PUT", upath, skip_accept_encoding=True)
            conn.putheader("Authorization", f"Bearer {self._t.access()}")
            conn.putheader("Content-Length", str(size - start))
            conn.putheader("Content-Range", f"bytes {start}-{size - 1}/{size}")
            conn.putheader("Content-Type", "video/*")
            conn.endheaders()
            sent = start
            with path.open("rb") as f:
                f.seek(start)
                while block := f.read(BLOCK):
                    if stop.is_set():
                        raise Stopped()
                    conn.send(block)
                    sent += len(block)
                    progress(sent)
            r = conn.getresponse()
            body = r.read()
            if r.status in (200, 201):
                return dict(json.loads(body))
            if r.status == 308:
                rng = r.getheader("Range")
                return int(rng.rsplit("-", 1)[1]) + 1 if rng else 0
            raise _error(r.status, body)
        except (TimeoutError, OSError, http.client.HTTPException) as e:
            raise YouTubeError(f"The connection dropped: {e}", "network") from None
        finally:
            conn.close()
