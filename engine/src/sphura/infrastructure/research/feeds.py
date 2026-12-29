"""Public news and community feeds that report on trends of the platforms with no open data.

TikTok and Instagram offer no public trend feed, so what is happening there is read from the
press (Google News) and from Reddit. Each source stands alone: one that refuses is reported
as such and never stops the others."""

from __future__ import annotations

import logging
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

log = logging.getLogger(__name__)

UA = "windows:sphura:v1 (personal video editor)"
MAX_BYTES = 3_000_000
_NEWS = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="
SOURCES: dict[str, str] = {
    "TikTok (news)": _NEWS + urllib.parse.quote("tiktok trend explained when:7d"),
    "Instagram Reels (news)": _NEWS + urllib.parse.quote("instagram reels trend when:7d"),
    "Reddit OutOfTheLoop": "https://www.reddit.com/r/OutOfTheLoop/top/.rss?t=week",
    "Reddit TikTokCringe": "https://www.reddit.com/r/TikTokCringe/top/.rss?t=week",
}
_ATOM = "{http://www.w3.org/2005/Atom}"


def parse(data: bytes) -> list[dict[str, str]]:
    """Items of an RSS or Atom feed as {title, url, published}."""
    if b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data:
        raise ValueError("not a plain feed")
    root = ET.fromstring(data)
    out = []
    for it in root.iter("item"):
        out.append({"title": it.findtext("title") or "", "url": it.findtext("link") or "",
                    "published": it.findtext("pubDate") or ""})  # fmt: skip
    for it in root.iter(_ATOM + "entry"):
        link = it.find(_ATOM + "link")
        out.append({"title": it.findtext(_ATOM + "title") or "",
                    "url": link.get("href", "") if link is not None else "",
                    "published": it.findtext(_ATOM + "updated") or ""})  # fmt: skip
    return [x for x in out if x["title"] and x["url"].startswith("https://")]


def read(name: str) -> dict[str, Any]:
    """{"name", "ok", "error", "items"} of one source."""
    req = urllib.request.Request(SOURCES[name], headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            items = parse(r.read(MAX_BYTES))
        return {"name": name, "ok": True, "error": "", "items": items[:25]}
    except urllib.error.HTTPError as e:
        why = "it is limiting requests, try later" if e.code == 429 else f"it refused ({e.code})"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        why = f"couldn't reach it ({getattr(e, 'reason', e)})"
    except (ET.ParseError, ValueError):
        why = "it didn't send a feed"
    log.warning("trend source %s: %s", name, why)
    return {"name": name, "ok": False, "error": why, "items": []}
