"""Finds a video's HUD once (cached) and tells the captions where to sit so they stay off
it, looking only at the part of the picture the finished Short shows."""

from __future__ import annotations

import json
import logging

from sphura.domain.models import AspectRatio, Clip
from sphura.infrastructure.media.ffmpeg.gray import GrayFrameSampler
from sphura.pipeline.hud import CAPTION_Y, Hud, caption_y, detect
from sphura.ports.repositories import MediaAssetRepository
from sphura.ports.storage import StorageProvider

log = logging.getLogger(__name__)
HUD_VERSION = 1  # bump when the detector changes, so cached masks are redone
SAMPLES, SIZE = 28, (192, 108)
SHOWN = {AspectRatio.VERTICAL: 9 / 16, AspectRatio.PORTRAIT: 3 / 4}  # width / height of the Short


class HudService:
    def __init__(
        self, assets: MediaAssetRepository, storage: StorageProvider, gray: GrayFrameSampler
    ) -> None:
        self._assets, self._storage, self._gray = assets, storage, gray

    def hud(self, project_id: str, asset_id: str) -> Hud | None:
        side = self._storage.artifact_path(project_id, "analysis", f"hud_{asset_id}.json")
        try:
            d = json.loads(side.read_text(encoding="utf-8"))
            if d.get("version") == HUD_VERSION:
                return Hud.from_dict(d["hud"]) if d.get("hud") else None
        except (OSError, ValueError, KeyError):
            pass
        asset = self._assets.get(asset_id)
        if asset is None or asset.media_info is None:
            return None
        dur = asset.media_info.duration_s
        times = [dur * (0.03 + 0.94 * i / (SAMPLES - 1)) for i in range(SAMPLES)]
        found = detect(self._gray.frames(asset.source_uri, times, *SIZE))
        side.write_text(
            json.dumps({"version": HUD_VERSION, "hud": found.to_dict() if found else None}),
            encoding="utf-8",
        )
        return found

    def caption_y(self, clip: Clip) -> float:
        """Vertical spot for dialogue captions (share of the frame, top to bottom)."""
        if clip.style == "meme":  # its caption bar has its own layout
            return CAPTION_Y[0]
        try:
            hud = self.hud(clip.project_id, clip.asset_id)
            asset = self._assets.get(clip.asset_id)
            if hud is None or asset is None or asset.media_info is None:
                return CAPTION_Y[0]
            v = asset.media_info.primary_video
            frac = min(1.0, SHOWN.get(clip.aspect, 99.0) / (v.width / v.height))
            cx = [k.cx for k in clip.crop_path] or [0.5]
            x0, x1 = max(0.0, min(cx) - frac / 2), min(1.0, max(cx) + frac / 2)
            return caption_y(hud, x0, x1)
        except Exception:
            log.exception("could not place captions around the HUD")
            return CAPTION_Y[0]
