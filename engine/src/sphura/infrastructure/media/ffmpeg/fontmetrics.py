"""Advance widths read straight from a TrueType file (cmap format 4 + hmtx), so screen titles
are sized to the real glyphs of the bundled fonts instead of a guessed average width."""

from __future__ import annotations

import struct
from functools import lru_cache
from pathlib import Path


class Metrics:
    def __init__(self, path: Path) -> None:
        data = path.read_bytes()
        n = struct.unpack(">H", data[4:6])[0]
        tables = {}
        for i in range(n):
            tag, _, off, ln = struct.unpack(">4sIII", data[12 + i * 16 : 28 + i * 16])
            tables[tag.decode("latin-1")] = (off, ln)
        head = tables["head"][0]
        self.em = struct.unpack(">H", data[head + 18 : head + 20])[0]
        hhea = tables["hhea"][0]
        asc, desc = struct.unpack(">hh", data[hhea + 4 : hhea + 8])
        # libass sets \\fs to the ascender-to-descender height, not to the em
        self.em = (asc - desc) or self.em
        n_hm = struct.unpack(">H", data[hhea + 34 : hhea + 36])[0]
        hmtx = tables["hmtx"][0]
        adv = [struct.unpack(">H", data[hmtx + 4 * i : hmtx + 4 * i + 2])[0] for i in range(n_hm)]
        self._cmap = self._read_cmap(data, tables["cmap"][0])
        self._adv = adv
        self._avg = sum(adv) / max(len(adv), 1)

    @staticmethod
    def _read_cmap(data: bytes, base: int) -> dict[int, int]:
        count = struct.unpack(">H", data[base + 2 : base + 4])[0]
        for i in range(count):
            pid, _, off = struct.unpack(">HHI", data[base + 4 + i * 8 : base + 12 + i * 8])
            sub = base + off
            if pid in (0, 3) and struct.unpack(">H", data[sub : sub + 2])[0] == 4:
                seg = struct.unpack(">H", data[sub + 6 : sub + 8])[0] // 2
                ends = struct.unpack(f">{seg}H", data[sub + 14 : sub + 14 + seg * 2])
                p = sub + 16 + seg * 2
                starts = struct.unpack(f">{seg}H", data[p : p + seg * 2])
                deltas = struct.unpack(f">{seg}h", data[p + seg * 2 : p + seg * 4])
                ro_at = p + seg * 4
                ros = struct.unpack(f">{seg}H", data[ro_at : ro_at + seg * 2])
                out: dict[int, int] = {}
                for k in range(seg):
                    for c in range(starts[k], min(ends[k], 0x24FF) + 1):
                        if ros[k] == 0:
                            g = (c + deltas[k]) & 0xFFFF
                        else:
                            at = ro_at + k * 2 + ros[k] + (c - starts[k]) * 2
                            g = struct.unpack(">H", data[at : at + 2])[0]
                            g = (g + deltas[k]) & 0xFFFF if g else 0
                        if g:
                            out[c] = g
                return out
        return {}

    def width(self, text: str, size: float) -> float:
        """Width in pixels of `text` at libass font size `size` (no tracking)."""
        last = len(self._adv) - 1
        units = sum(
            self._adv[min(self._cmap[ord(ch)], last)] if ord(ch) in self._cmap else self._avg
            for ch in text
        )
        return float(units * size / self.em)


@lru_cache(maxsize=8)
def metrics(path: str) -> Metrics | None:
    try:
        return Metrics(Path(path))
    except (OSError, KeyError, struct.error, IndexError):
        return None
