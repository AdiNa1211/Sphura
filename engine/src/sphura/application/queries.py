from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

from sphura.domain.errors import NotFoundError
from sphura.domain.models import (
    Clip,
    EditingMode,
    HighlightCandidate,
    Job,
    MediaAsset,
    Project,
)
from sphura.domain.transcript import Transcript
from sphura.pipeline.gameid import GameProfile, learn_names, profile_for
from sphura.pipeline.preferences import TasteModel, learn
from sphura.pipeline.ranking import RankedHighlight, rank
from sphura.pipeline.stages import read_text_any
from sphura.pipeline.stories import Story, canonical_names, unfinished_fights, with_names
from sphura.pipeline.stories import link as link_stories
from sphura.pipeline.timeline import SignalTimeline
from sphura.pipeline.trending import detect_game
from sphura.ports.repositories import (
    CandidateRepository,
    ClipRepository,
    FeedbackRepository,
    JobRepository,
    MediaAssetRepository,
    ProjectRepository,
)
from sphura.ports.storage import StorageProvider


class QueryService:
    def __init__(
        self,
        projects: ProjectRepository,
        assets: MediaAssetRepository,
        jobs: JobRepository,
        storage: StorageProvider,
        candidates: CandidateRepository,
        clips: ClipRepository | None = None,
        feedback: FeedbackRepository | None = None,
    ) -> None:
        self._projects = projects
        self._assets = assets
        self._jobs = jobs
        self._storage = storage
        self._candidates = candidates
        self._clips = clips
        self._feedback = feedback
        # Set by the container: deaths, boss bars and parries already found in a project
        self.events_stats: Callable[[str], dict[str, float]] | None = None
        self._profiles: dict[str, tuple[tuple[object, ...], GameProfile]] = {}

    def list_projects(self, limit: int = 100) -> list[Project]:
        return self._projects.list(limit)

    def project(self, project_id: str) -> Project:
        p = self._projects.get(project_id)
        if p is None:
            raise NotFoundError(f"project {project_id} not found")
        return p

    def assets(self, project_id: str) -> list[MediaAsset]:
        self.project(project_id)
        return self._assets.list_for_project(project_id)

    def jobs(self, project_id: str) -> list[Job]:
        self.project(project_id)
        return self._jobs.list_for_project(project_id)

    def recent_jobs(self, since: datetime) -> list[Job]:
        return self._jobs.recent(since)

    def job(self, job_id: str) -> Job:
        j = self._jobs.get(job_id)
        if j is None:
            raise NotFoundError(f"job {job_id} not found")
        return j

    def transcript(self, project_id: str) -> Transcript:
        self.project(project_id)
        path = self._storage.artifact_path(project_id, "analysis", "transcript.json")
        if not path.is_file():
            raise NotFoundError("no transcript yet; run analyze first")
        return Transcript.from_dict(json.loads(read_text_any(path)))

    def transcript_version(self, project_id: str) -> int:
        """Version of the transcription that made the saved transcript (0: none/unknown)."""
        path = self._storage.artifact_path(project_id, "analysis", "manifest.json")
        try:
            entry = json.loads(path.read_text(encoding="utf-8")).get("transcribe") or {}
            return int(entry.get("outputs", {}).get("version", 0))
        except (OSError, ValueError, AttributeError):
            return 0

    def signals(self, project_id: str) -> SignalTimeline:
        self.project(project_id)
        path = self._storage.artifact_path(project_id, "analysis", "signals.npz")
        if not path.is_file():
            raise NotFoundError("no signals yet; run analyze first")
        return SignalTimeline.load(path)

    def highlights(
        self, project_id: str, mode: EditingMode | None = None, limit: int | None = None
    ) -> list[RankedHighlight]:
        project = self.project(project_id)
        found = self.candidates(project_id)
        if not found:
            raise NotFoundError("no highlights yet; run analyze first")
        # Plan 5.8: the project's game (or, for a game SPHURA has no entry for, its genre)
        # gets small ranking defaults
        game = self._profile(project, found).key
        return rank(found, mode or project.mode, limit, self.taste(), game)

    def game_profile(self, project_id: str) -> GameProfile:
        """Which game this is and what kind of game: from the titles, what the AI judge saw
        and the events in the picture. Works for any game; unclear means no defaults."""
        project = self.project(project_id)
        return self._profile(project, self.candidates(project_id) if self._has(project_id) else [])

    def set_game(self, project_id: str, name: str | None, genre: str | None) -> GameProfile:
        """The person corrects the guess; kept beside the analysis."""
        self.project(project_id)
        old = self._saved_game(project_id)
        same = bool(name) and name == old.get("name")  # still the renamed game, not a correction
        self._save_game(project_id, name or "", genre or "", same and bool(old.get("group")))
        return self.game_profile(project_id)

    def rename_game(self, streams: list[str], own: list[str], name: str) -> None:
        """Name a whole game: every stream of it, "" for the automatic name. `own` are the
        streams put there by hand; the others pass the name on to new streams of their game."""
        for project_id in streams:
            self.project(project_id)  # all of them exist, or nothing is renamed
        for project_id in streams:
            genre = str(self._saved_game(project_id).get("genre") or "")
            self._save_game(project_id, name, genre, bool(name) and project_id not in own)

    def game_names(self) -> dict[str, dict[str, object]]:
        """The names given by hand: per project, and whether it was the whole game's rename."""
        found = {p.id: self._saved_game(p.id) for p in self._projects.list(200)}
        return {i: {"name": str(g["name"]), "group": bool(g.get("group"))}
                for i, g in found.items() if g.get("name")}  # fmt: skip

    def auto_game(self, project_id: str) -> str:
        """The game's name as the titles tell it, whatever was typed by hand. "" when no other
        stream shares it: then it is only this stream's title, not a game."""
        title = self.project(project_id).name
        names = learn_names([title, *(p.name for p in self._projects.list(200))])
        return names[title] if list(names.values()).count(names[title]) > 1 else ""

    def _saved_game(self, project_id: str) -> dict[str, object]:
        path = self._storage.artifact_path(project_id, "analysis", "game.json")
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return saved if isinstance(saved, dict) else {}

    def _save_game(self, project_id: str, name: str, genre: str, group: bool) -> None:
        path = self._storage.artifact_path(project_id, "analysis", "game.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        saved = {"name": name, "genre": genre, **({"group": True} if group else {})}
        path.write_text(json.dumps(saved), encoding="utf-8")
        self._profiles.pop(project_id, None)

    def _has(self, project_id: str) -> bool:
        return bool(self._candidates.list_for_project(project_id))

    def _profile(self, project: Project, found: list[HighlightCandidate]) -> GameProfile:
        path = self._storage.artifact_path(project.id, "analysis", "game.json")
        try:
            stamp: object = path.stat().st_mtime_ns
        except OSError:
            stamp = 0
        stats = self.events_stats(project.id) if self.events_stats else {}
        sig = (project.name, len(found), stamp, tuple(sorted(stats.items())))
        if (hit := self._profiles.get(project.id)) and hit[0] == sig:
            return hit[1]
        try:
            over = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            over = {}
        library = [p.name for p in self._projects.list(200) if p.id != project.id]
        prof = profile_for(project.name, library, found, stats, detect_game(project.name) or "",
                           {k: v for k, v in over.items() if isinstance(v, str) and v})  # fmt: skip
        self._profiles[project.id] = (sig, prof)
        return prof

    def candidates(self, project_id: str) -> list[HighlightCandidate]:
        """Stored moments with names spelled the same way across the whole video."""
        found = self._candidates.list_for_project(project_id)
        canon = canonical_names(found)
        found = [with_names(c, canon) for c in found]
        unfinished_fights(found)
        return found

    def stories(self, project_id: str) -> list[Story]:
        """Neighbouring moments that make one story (setup, escalation, payoff)."""
        self.project(project_id)
        return link_stories(self.candidates(project_id))

    def clips(self, project_id: str) -> list[tuple[Clip, str | None]]:
        """Clips in rank order with their rendered file path, if any."""
        self.project(project_id)
        if self._clips is None:
            return []
        current = {c.id for c in self._candidates.list_for_project(project_id)}
        # Lore Shorts have no candidate ("lore:<script>"), so keep them explicitly
        found = [
            c
            for c in self._clips.list_for_project(project_id)
            if c.candidate_id in current or (c.candidate_id or "").startswith("lore:")
        ]
        found.sort(key=lambda c: c.rank or 10**6)
        return [(c, self._clips.output_of(c.id)) for c in found]

    def all_clips(self, project_id: str) -> list[tuple[Clip, str | None]]:
        """Every stored clip of the project, current or not, with its rendered file."""
        if self._clips is None:
            return []
        return [(c, self._clips.output_of(c.id)) for c in self._clips.list_for_project(project_id)]

    def clip(self, clip_id: str) -> Clip:
        c = self._clips.get(clip_id) if self._clips else None
        if c is None:
            raise NotFoundError("clip not found")
        return c

    def clip_titles(self, clip_ids: list[str]) -> dict[str, str]:
        if self._clips is None:
            return {}
        fast = getattr(self._clips, "titles", None)
        if fast is not None:
            return dict(fast(clip_ids))
        return {i: c.title for i in clip_ids if (c := self._clips.get(i))}

    def clip_output(self, clip_id: str) -> str | None:
        return self._clips.output_of(clip_id) if self._clips else None

    def taste(self) -> TasteModel | None:
        if self._feedback is None:
            return None
        model = learn(self._feedback.all(), self._feedback.overrides())
        return model if model.weights or model.direct else None

    def taste_summary(self) -> TasteModel:
        if self._feedback is None:
            return TasteModel()
        return learn(self._feedback.all(), self._feedback.overrides())
