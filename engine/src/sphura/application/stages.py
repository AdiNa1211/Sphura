"""Where each recording shows the game and the streamer, found once and kept.

The fight, death and banner readers were tuned on one layout. `StageEyes` shows them any other
layout as if it were that one, so none of them needs to know."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from sphura.pipeline import stage_layout
from sphura.pipeline.stage_layout import FULL, SAMPLES, SIZE, USUAL, StageLayout
from sphura.ports.media import FrameBatch, MediaDecoder
from sphura.ports.repositories import MediaAssetRepository
from sphura.ports.storage import StorageProvider

log = logging.getLogger(__name__)


class StageEyes:
    """A decoder that moves the game area to where the readers expect it."""

    def __init__(self, decoder: MediaDecoder, layout: StageLayout) -> None:
        self._d, self._g = decoder, layout.game

    def iter_proxy_frames(
        self,
        uri: str,
        start_s: float,
        duration_s: float,
        fps: float,
        width: int,
        height: int,
        batch: int,
    ) -> Iterator[FrameBatch]:
        x, y, w, h = self._g
        top, rows = round(USUAL[1] * height), round(USUAL[3] * height)
        for b in self._d.iter_crop_frames(
            uri, start_s, duration_s, fps, (w, h, x, y), width, rows, batch
        ):
            game = np.frombuffer(b.rgb, np.uint8).reshape(-1, rows, width, 3)
            out = np.zeros((len(game), height, width, 3), np.uint8)
            out[:, top : top + rows] = game
            yield FrameBatch(b.timestamps_s, width, height, out.tobytes())

    def iter_crop_frames(
        self,
        uri: str,
        start_s: float,
        duration_s: float,
        fps: float,
        crop: tuple[float, float, float, float],
        width: int,
        height: int,
        batch: int,
    ) -> Iterator[FrameBatch]:
        cw, ch, cx, cy = crop
        x, y, w, h = self._g
        k = h / USUAL[3]
        y0, y1 = y + (cy - USUAL[1]) * k, y + (cy + ch - USUAL[1]) * k
        a, b = max(y0, 0.0), min(y1, 1.0)
        yield from self._d.iter_crop_frames(
            uri, start_s, duration_s, fps, (cw * w, b - a, x + cx * w, a), width, height, batch
        )


    def iter_key_frames(
        self,
        uri: str,
        duration_s: float,
        fps: float,
        crop: tuple[float, float, float, float],
        width: int,
        height: int,
        batch: int,
    ) -> Iterator[FrameBatch]:
        """Whole frames only (what the readers ask for), laid out the usual way."""
        x, y, w, h = self._g
        top, rows = round(USUAL[1] * height), round(USUAL[3] * height)
        for b in self._d.iter_key_frames(uri, duration_s, fps, (w, h, x, y), width, rows, batch):
            game = np.frombuffer(b.rgb, np.uint8).reshape(-1, rows, width, 3)
            out = np.zeros((len(game), height, width, 3), np.uint8)
            out[:, top : top + rows] = game
            yield FrameBatch(b.timestamps_s, width, height, out.tobytes())


class StageService:
    def __init__(
        self, assets: MediaAssetRepository, storage: StorageProvider, decoder: MediaDecoder
    ) -> None:
        self._assets, self._storage, self._decoder = assets, storage, decoder
        self._memo: dict[str, StageLayout] = {}
        self._lock = threading.Lock()

    def known(self, asset_id: str) -> StageLayout | None:
        """The layout when it was read before; never decodes."""
        if asset_id in self._memo:
            return self._memo[asset_id]
        asset = self._assets.get(asset_id)
        if asset is None or asset.media_info is None or not asset.media_info.video:
            return FULL
        v = asset.media_info.primary_video
        if v.display_height <= v.display_width:
            return FULL
        try:
            saved = json.loads(self._file(asset.project_id).read_text(encoding="utf-8"))[asset_id]
            self._memo[asset_id] = StageLayout.from_dict(saved)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return self._memo[asset_id]

    def of(self, asset_id: str) -> StageLayout:
        """The layout of a recording; the first time it takes some seconds of decoding."""
        found = self.known(asset_id)
        if found is not None:
            return found
        with self._lock:
            found = self.known(asset_id)
            return found if found is not None else self._read(asset_id)

    def _file(self, project_id: str) -> Any:
        return self._storage.artifact_path(project_id, "analysis", "stage.json")

    def _read(self, asset_id: str) -> StageLayout:
        asset = self._assets.get(asset_id)
        assert asset is not None and asset.media_info is not None
        dur, (w, h) = asset.media_info.duration_s, SIZE

        def one(t: float) -> Any:
            for b in self._decoder.iter_proxy_frames(asset.source_uri, t, 0.3, 4.0, w, h, 1):
                return np.frombuffer(b.rgb, np.uint8).reshape(-1, h, w, 3)[0]
            return None

        times = [dur * (0.04 + 0.92 * i / (SAMPLES - 1)) for i in range(SAMPLES)]
        with ThreadPoolExecutor(3) as pool:
            frames = [f for f in pool.map(one, times) if f is not None]
        layout = stage_layout.find(np.stack(frames)) if frames else FULL
        self._memo[asset_id] = layout
        path = self._file(asset.project_id)
        try:
            old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({**old, asset_id: layout.to_dict()}), encoding="utf-8")
        except (OSError, ValueError):
            log.exception("the layout of %s couldn't be saved", asset_id)
        return layout

    def eyes(self, asset_id: str) -> MediaDecoder:
        """The decoder the readers use for this recording."""
        layout = self.of(asset_id)
        return self._decoder if layout.usual or layout == FULL else StageEyes(self._decoder, layout)

    def canvas(self, asset_id: str) -> dict[str, Any] | None:
        """A re-layout for Shorts that fits this recording; None: the usual one does."""
        layout = self.of(asset_id)
        return None if layout.usual or layout == FULL else stage_layout.canvas(layout)
