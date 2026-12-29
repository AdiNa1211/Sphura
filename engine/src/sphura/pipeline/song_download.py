"""Download a catalog song from its source into the music folder (NCS only)."""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from pathlib import Path

from sphura.domain.errors import SphuraError
from sphura.pipeline.song_catalog import Song

MAX_BYTES = 60_000_000
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SPHURA"


def _is_audio(head: bytes) -> bool:
    return head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)


def file_name(song: Song) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "", song.name).strip(" .") + ".mp3"


def download(song: Song, folder: Path) -> Path:
    """Save the song's MP3 into folder and return its path. Existing files are kept."""
    if song.source != "NCS":
        raise SphuraError(f"{song.source} songs can't be downloaded here: use Get it")
    dest = folder / file_name(song)
    if dest.is_file() and dest.stat().st_size > 100_000:
        return dest
    slug = song.url.rstrip("/").rsplit("/", 1)[-1]
    req = urllib.request.Request(f"https://ncs.io/api/download/{slug}", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SphuraError(f"NCS download failed ({e}). Use Get it and download by hand.") from e
    if len(data) > MAX_BYTES or not _is_audio(data[:4]):
        raise SphuraError("NCS didn't send an MP3 (download limit?). Use Get it instead.")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(dest)
    return dest
