"""The Director's service: read a clip's direction, review its draft, make a revision.

A revision is a new clip, never an overwrite: the original and everything the user did to it
stay as they were. Nothing here renders; the review reads the draft that already exists."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from sphura.application.clips import ClipService
from sphura.application.shortcheck import ShortCheckService
from sphura.domain.errors import NotFoundError, SphuraError
from sphura.domain.models import Clip
from sphura.pipeline import direction, grammar, otio, review, soundplan, taste
from sphura.ports.repositories import ClipRepository, MediaAssetRepository


class DirectorService:
    def __init__(
        self,
        clips: ClipService,
        check: ShortCheckService,
        repo: ClipRepository,
        assets: MediaAssetRepository,
    ) -> None:
        self._clips = clips
        self._check = check
        self._repo = repo
        self._assets = assets

    def stats(self, project_id: str) -> dict[str, list[int]]:
        """Per treatment: [kept, removed] over every directed clip of the project."""
        parts = [
            taste.observe(c.publish["direction"], c.effects)
            for c in self._repo.list_for_project(project_id)
            if c.publish.get("direction")
        ]
        return taste.merge(parts)

    def budget(self, project_id: str) -> int:
        return taste.budget(self.stats(project_id), grammar.BUDGET_PER_10S)

    def otio(self, clip_id: str) -> dict[str, Any]:
        clip = self._clips.get(clip_id)
        asset = self._assets.get(clip.asset_id)
        info = asset.media_info if asset else None
        if asset is None or info is None or not info.video:
            raise NotFoundError("source video details missing")
        return otio.export(clip, asset.source_uri, info.primary_video.fps)

    def get(self, clip_id: str) -> dict[str, Any]:
        clip = self._clips.get(clip_id)
        d = clip.publish.get("direction")
        if not d:
            raise NotFoundError("this Short was not directed by the Creative Studio")
        return {"clip_id": clip_id, **d}

    @staticmethod
    def _bounds(clip: Clip, sp: Any) -> list[tuple[float, float]]:
        out, body = [], 0.0
        for s in sp.shots:
            a = clip.to_output_time(body)
            body += s.b - s.a
            out.append((a, clip.to_output_time(body)))
        return out

    @staticmethod
    def _to_src(clip: Clip, sp: Any) -> Any:
        starts, body = [], 0.0
        for s in sp.shots:
            starts.append(body)
            body += s.b - s.a

        def f(i: int, t_out: float) -> float:
            lo, hi = starts[i], starts[i] + sp.shots[i].b - sp.shots[i].a
            for _ in range(24):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if clip.to_output_time(mid) < t_out else (lo, mid)
            return float(sp.shots[i].a + (lo - starts[i]))

        return f

    def review(self, clip_id: str) -> dict[str, Any]:
        clip = self._clips.get(clip_id)
        raw = clip.publish.get("direction")
        if not raw:
            raise NotFoundError("this Short was not directed by the Creative Studio")
        sp = direction.screenplay_of(raw["screenplay"])
        a = self._check.assess(clip_id)
        if not a.get("measured"):
            return {"reviewed": False, "note": "render a preview first", "findings": []}
        fs = review.findings(a["measures"], self._bounds(clip, sp), sp)
        return {"reviewed": True, "readiness": a["readiness"],
                "findings": [f.to_dict() for f in fs]}  # fmt: skip

    def revise(self, clip_id: str) -> dict[str, Any]:
        clip = self._clips.get(clip_id)
        raw = clip.publish.get("direction")
        if not raw:
            raise NotFoundError("this Short was not directed by the Creative Studio")
        if int(raw.get("revision", 0)) >= review.MAX_REVISIONS:
            raise SphuraError("this edit was already revised twice; pick the best version")
        sp = direction.screenplay_of(raw["screenplay"])
        r = self.review(clip_id)
        if not r["reviewed"]:
            return {"revised": False, **r}
        fs = [review.Finding(**f) for f in r["findings"]]
        if not any(f.fixable for f in fs):
            return {"revised": False, "note": "nothing to fix", **r}
        new, done, left = review.revise(
            sp, fs, self._bounds(clip, sp), self._to_src(clip, sp),
            direction.locked_shots(clip.effects),
        )  # fmt: skip
        why = grammar.refuse(new)
        if why:
            return {"revised": False, "refused": why, "findings": r["findings"]}
        notes = grammar.treat(new)
        soundplan.plan(new)
        d = direction.build(new, raw.get("game", ""), notes)
        d.revision, d.parent = int(raw.get("revision", 0)) + 1, clip_id
        d.review = {"done": done, "left": left, "from": r["findings"]}
        made = self._clips.studio_short(
            clip.project_id, clip.asset_id, new, raw.get("game", ""), asdict(d)
        )
        return {"revised": True, "clip_id": made.id, "done": done, "left": left}
