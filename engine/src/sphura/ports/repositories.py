from __future__ import annotations

from datetime import datetime
from typing import Protocol

from sphura.domain.models import (
    Clip,
    HighlightCandidate,
    Job,
    JobStatus,
    JobType,
    MediaAsset,
    Project,
    ReviewItem,
    ReviewStatus,
    Workflow,
    WorkflowStatus,
)
from sphura.pipeline.preferences import Rating


class ProjectRepository(Protocol):
    def add(self, project: Project) -> None: ...
    def get(self, project_id: str) -> Project | None: ...
    def list(self, limit: int = 100) -> list[Project]: ...
    def update(self, project: Project) -> None: ...


class MediaAssetRepository(Protocol):
    def add(self, asset: MediaAsset) -> None: ...
    def get(self, asset_id: str) -> MediaAsset | None: ...
    def list_for_project(self, project_id: str) -> list[MediaAsset]: ...
    def find_by_fingerprint(self, fingerprint: str) -> list[MediaAsset]: ...
    def update(self, asset: MediaAsset) -> None: ...


class JobRepository(Protocol):
    def add(self, job: Job) -> None: ...
    def get(self, job_id: str) -> Job | None: ...
    def list_for_project(self, project_id: str) -> list[Job]: ...
    def recent(self, since: datetime) -> list[Job]: ...
    def update(self, job: Job) -> None: ...

    def claim_next(self, previews_only: bool = False, exports_only: bool = False) -> Job | None:
        """Atomically move the oldest queued job to RUNNING and return it.
        previews_only: only editor preview renders (the reserved preview worker).
        exports_only: only finished-video renders (the reserved export worker)."""
        ...

    def stop_interrupted(self, types: tuple[JobType, ...]) -> int:
        """Mark unfinished jobs of these types CANCELLED; finished steps stay for a resume."""
        ...

    def requeue_stale(self, older_than_s: float) -> int:
        """Return RUNNING jobs with no heartbeat (crashed worker) to QUEUED."""
        ...

    def heartbeat(self, job_id: str) -> None: ...

    def update_progress(self, job_id: str, stage: str | None, progress: float) -> None:
        """Touches only stage/progress/heartbeat so it can't overwrite a concurrent cancel."""
        ...

    def try_cancel(self, job_id: str) -> bool:
        """Mark a non-terminal job CANCELLED. Returns False if already finished."""
        ...

    def status_of(self, job_id: str) -> JobStatus | None: ...


class CandidateRepository(Protocol):
    def replace_for_asset(
        self, asset_id: str, candidates: list[HighlightCandidate]
    ) -> dict[str, int]:
        """Atomically swap the asset's candidates for a fresh analysis result. Clips follow
        their moment when the match is unique; returns how many were mapped/ambiguous/gone."""
        ...

    def list_for_project(self, project_id: str) -> list[HighlightCandidate]: ...


class ClipRepository(Protocol):
    def save(self, clip: Clip) -> None:
        """Insert or update (bumps updated_at; keeps any render info)."""
        ...

    def get(self, clip_id: str) -> Clip | None: ...
    def list_for_project(self, project_id: str) -> list[Clip]: ...
    def find_by_candidate(
        self,
        candidate_id: str,
        style: str | None = None,
        fmt: str | None = None,
        plan: str | None = None,
    ) -> Clip | None:
        """Most recent clip for that moment (in that style, when given)."""
        ...

    def shelf(self, project_id: str | None = None) -> list[tuple[Clip, str | None, str]]:
        """Every clip, newest first: (clip, rendered file, created at)."""
        ...

    def with_text(self, text: str) -> list[Clip]:
        """Clips whose edit list mentions `text` (an id): a cheap pre-filter."""
        ...

    def set_output(self, clip_id: str, path: str) -> None: ...

    def delete(self, clip_id: str) -> None: ...

    def delete_except(self, project_id: str, candidate_ids: set[str]) -> int:
        """Remove clips whose moment no longer exists (from an older analysis run)."""
        ...

    def output_of(self, clip_id: str) -> str | None: ...


class WorkflowRepository(Protocol):
    def add(self, workflow: Workflow) -> None: ...
    def get(self, workflow_id: str) -> Workflow | None: ...
    def update(self, workflow: Workflow) -> None: ...
    def processing_for_project(self, project_id: str) -> Workflow | None:
        """The run currently driving analysis/selection, if any."""
        ...

    def list_recent(self, limit: int = 50) -> list[Workflow]: ...
    def list_processing(self, limit: int = 50) -> list[Workflow]: ...

    def transition(
        self,
        workflow_id: str,
        expected: WorkflowStatus | tuple[WorkflowStatus, ...],
        **changes: object,
    ) -> bool:
        """Apply changes only if the row is still in one of `expected` states."""
        ...


class ReviewRepository(Protocol):
    def add(self, item: ReviewItem) -> None: ...
    def get(self, item_id: str) -> ReviewItem | None: ...
    def get_by_clip(self, clip_id: str) -> ReviewItem | None: ...
    def update(self, item: ReviewItem) -> None: ...
    def list(
        self,
        project_id: str | None = None,
        statuses: set[ReviewStatus] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ReviewItem]: ...
    def counts(self, project_id: str | None = None) -> dict[ReviewStatus, int]: ...
    def transition(
        self,
        item_id: str,
        expected: ReviewStatus | tuple[ReviewStatus, ...],
        **changes: object,
    ) -> bool:
        """Apply changes only if the row is still in one of `expected` states."""
        ...


class FeedbackRepository(Protocol):
    def rate(self, project_id: str, rating: Rating) -> None:
        """Insert or replace the rating for that moment."""
        ...

    def all(self) -> list[Rating]: ...

    def set_override(self, trait: str, likes: bool | None) -> None:
        """likes=None forgets the override."""
        ...

    def overrides(self) -> dict[str, bool]: ...
