from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sphura.api.ui import ShortsRequest, WorkflowRequest
from sphura.application.clips import ClipService, final_key
from sphura.application.workflow import WorkflowService, best_fit_style, best_fit_want
from sphura.domain.errors import SphuraError
from sphura.domain.models import (
    AIJudgement,
    Clip,
    HighlightCandidate,
    HighlightCategory,
    HighlightTier,
    Job,
    JobType,
    ReviewItem,
    ReviewStatus,
    TimeRange,
    Workflow,
    WorkflowStage,
    WorkflowStatus,
    utcnow,
)
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase
from sphura.infrastructure.persistence.sqlite.repositories import SqliteJobRepository
from sphura.infrastructure.persistence.sqlite.reviews import (
    SqliteReviewRepository,
    SqliteWorkflowRepository,
)
from sphura.pipeline.ranking import RankedHighlight

PROJECT = "proj-1"


@pytest.fixture()
def db(tmp_path: Path) -> SqliteDatabase:
    database = SqliteDatabase(tmp_path / "sphura.db")
    database.conn.execute(
        "INSERT INTO projects (id, name, mode, status, created_at) VALUES (?, ?, ?, ?, ?)",
        (PROJECT, "Test stream", "auto", "ready", utcnow().isoformat()),
    )
    database.conn.execute(
        "INSERT INTO media_assets (id, project_id, source_uri, storage_kind, container, "
        "size_bytes, fingerprint, original_name, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "asset-1",
            PROJECT,
            "D:/stream.mp4",
            "local_path",
            "mp4",
            10,
            "fp-1",
            "stream.mp4",
            utcnow().isoformat(),
        ),
    )
    database.conn.execute(
        "INSERT INTO clips (id, project_id, asset_id, title, edl, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "clip-1",
            PROJECT,
            "asset-1",
            "Clip one",
            "{}",
            utcnow().isoformat(),
            utcnow().isoformat(),
        ),
    )
    return database


def clip(clip_id: str = "clip-1", *, version: int = 1, candidate_id: str = "cand-1") -> Clip:
    return Clip(
        id=clip_id,
        project_id=PROJECT,
        asset_id="asset-1",
        title="Clip one",
        candidate_id=candidate_id,
        segments=[TimeRange(0.0, 10.0)],
        version=version,
    )


def ranked(
    cid: str,
    *,
    peak: float = 30.0,
    score: float = 0.8,
    tier: HighlightTier | None = HighlightTier.STRONG,
    n: int = 1,
    formats: tuple[str, ...] = (),
    tags: tuple[str, ...] = (),
    category: HighlightCategory | None = None,
    dialogue: bool = False,
) -> RankedHighlight:
    """A ranked moment for the selection fakes. Without format/tag/category signals the
    moment has no judgement, which `best_fit_style` treats as "no rule matched". Moments
    in one test pass distinct peaks: windows this close together are the same footage."""
    verdict: AIJudgement | None = None
    if formats or tags or category is not None or dialogue:
        verdict = AIJudgement(
            provider="test/local",
            is_highlight=True,
            category=category,
            quality=8,
            standalone=True,
            what_happens="the moment plays out",
            reason="it holds a viewer",
            title=f"Moment {cid}",
            hook="watch this",
            confidence=0.9,
            formats=formats,
            tags=tags,
            dialogue_matters=dialogue,
        )
    candidate = HighlightCandidate(
        project_id=PROJECT,
        asset_id="asset-1",
        range=TimeRange(peak - 30.0, peak + 30.0),
        peak_s=peak,
        signal_score=0.9,
        peak_score=1.0,
        judgement=verdict,
        id=cid,
    )
    return RankedHighlight(rank=n, candidate=candidate, score=score, tier=tier)


class FakeQueries:
    def project(self, project_id: str) -> SimpleNamespace:
        return SimpleNamespace(id=project_id, name="Test stream")

    def clips(self, project_id: str) -> list[tuple[Clip, None]]:
        return []


class FakeClipRepo:
    def __init__(self, outputs: dict[str, str] | None = None) -> None:
        self.outputs = outputs or {}

    def output_of(self, clip_id: str) -> str | None:
        return self.outputs.get(clip_id)


class FakeClips:
    def __init__(self, generated: list[Clip] | None = None) -> None:
        self.generated = generated or []
        self.generate_calls: list[dict[str, object]] = []
        self.select_calls: list[dict[str, object]] = []
        self.selected: list[RankedHighlight] = [ranked("cand-1")]
        self.select_error: Exception | None = None
        self.fail_styles: set[str] = set()
        self.renders: list[tuple[str, str | None]] = []
        self.fail: set[str] = set()
        self.plan_clips: list[Clip] = []

    def select(
        self, project_id: str, top: int = 4, include_maybe: bool = False
    ) -> list[RankedHighlight]:
        self.select_calls.append(
            {"project_id": project_id, "top": top, "include_maybe": include_maybe}
        )
        if self.select_error is not None:
            raise self.select_error
        return list(self.selected[: max(top, 0)])

    def select_explained(
        self, project_id: str, top: int = 4, include_maybe: bool = False
    ) -> tuple[list[RankedHighlight], dict[str, str]]:
        chosen = self.select(project_id, top, include_maybe)
        return chosen, {
            r.candidate.id: f"{r.tier.value if r.tier else 'listed'} {r.score:.2f}"
            for r in chosen
        }

    def generate(self, *args: object, **kwargs: object) -> list[Clip]:
        self.generate_calls.append({"args": args, "kwargs": kwargs})
        style = str(args[7]) if len(args) > 7 else ""
        if style in self.fail_styles:
            raise SphuraError(f"cannot plan {style} Shorts")
        only = kwargs.get("only")
        if isinstance(only, list):
            wanted = set(only)
            return [c for c in self.generated if c.candidate_id in wanted]
        return list(self.generated)

    def plans(self, project_id: str, game: str) -> list[object]:
        return []

    def make_plan(self, *args: object, **kwargs: object) -> Clip:
        return self.plan_clips.pop(0)

    def render(self, clips: list[Clip], export_dir: Path | None = None) -> list[Job]:
        jobs = []
        for item in clips:
            if item.id in self.fail:
                raise SphuraError("render could not be queued")
            self.renders.append((item.id, str(export_dir) if export_dir else None))
            jobs.append(
                Job(
                    type=JobType.RENDER,
                    project_id=item.project_id,
                    payload={"clip_id": item.id},
                    id=f"render-{item.id}",
                )
            )
        return jobs


@pytest.fixture()
def repos(
    db: SqliteDatabase,
) -> tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository]:
    return (
        SqliteWorkflowRepository(db),
        SqliteReviewRepository(db),
        SqliteJobRepository(db),
    )


def service(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
    clips: FakeClips,
    clip_repo: FakeClipRepo,
) -> WorkflowService:
    workflows, reviews, jobs = repos
    return WorkflowService(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        FakeQueries(),  # type: ignore[arg-type]
        jobs,
        workflows,
        reviews,
        clips,  # type: ignore[arg-type]
        clip_repo,  # type: ignore[arg-type]
        interval_s=0.1,
    )


def stored_run(repos: tuple[object, object, object], **changes: object) -> Workflow:
    workflows = repos[0]
    values: dict[str, object] = {
        "project_id": PROJECT,
        "source_path": "D:/stream.mp4",
        "stage": WorkflowStage.SELECTING,
    }
    values.update(changes)
    run = Workflow(**values)  # type: ignore[arg-type]
    workflows.add(run)  # type: ignore[attr-defined]
    return run


def test_new_clip_is_queued_and_review_row_is_processing(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    generated = clip()
    clips = FakeClips([generated])
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos)

    svc.reconcile_once()

    assert clips.renders and clips.renders[0][0] == "clip-1"
    item = reviews.get_by_clip("clip-1")
    assert item is not None
    assert item.status is ReviewStatus.PROCESSING
    assert item.render_job_id == "render-clip-1"
    loaded = repos[0].get(run.id)
    assert loaded is not None and loaded.status is WorkflowStatus.REVIEW


def test_fresh_output_is_reused_instead_of_rendered_again(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
    tmp_path: Path,
) -> None:
    _workflows, reviews, _jobs = repos
    generated = clip()
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video")
    path.with_name(path.name + ".key").write_text(json.dumps({"key": final_key(generated)}))
    clips = FakeClips([generated])
    svc = service(repos, clips, FakeClipRepo({"clip-1": str(path)}))
    stored_run(repos)

    svc.reconcile_once()

    assert clips.renders == []
    item = reviews.get_by_clip("clip-1")
    assert item is not None
    assert item.status is ReviewStatus.READY
    assert item.export_path == str(path)


def test_rejected_clip_is_not_rendered_or_resurrected(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    reviews.add(
        ReviewItem(
            project_id=PROJECT,
            clip_id="clip-1",
            title="Clip one",
            style="meme",
            status=ReviewStatus.REJECTED,
            approved_version=1,
        )
    )
    clips = FakeClips([clip()])
    svc = service(repos, clips, FakeClipRepo())
    stored_run(repos)

    svc.reconcile_once()

    assert clips.renders == []
    item = reviews.get_by_clip("clip-1")
    assert item is not None and item.status is ReviewStatus.REJECTED


def test_edit_after_approval_invalidates_approval(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    reviews.add(
        ReviewItem(
            project_id=PROJECT,
            clip_id="clip-1",
            title="Clip one",
            style="meme",
            status=ReviewStatus.APPROVED,
            clip_version=1,
            approved_version=1,
            approved_at=utcnow(),
        )
    )
    clips = FakeClips([clip(version=2)])
    svc = service(repos, clips, FakeClipRepo())
    stored_run(repos)

    svc.reconcile_once()

    item = reviews.get_by_clip("clip-1")
    assert item is not None
    assert item.status is ReviewStatus.PROCESSING
    assert item.approved_version is None
    assert item.approved_at is None
    assert clips.renders


def test_active_render_is_reused_instead_of_duplicated(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, jobs = repos
    jobs.add(
        Job(
            type=JobType.RENDER,
            project_id=PROJECT,
            payload={"clip_id": "clip-1"},
            id="render-active",
        )
    )
    clips = FakeClips([clip()])
    svc = service(repos, clips, FakeClipRepo())
    stored_run(repos)

    svc.reconcile_once()

    assert clips.renders == []
    item = reviews.get_by_clip("clip-1")
    assert item is not None
    assert item.render_job_id == "render-active"
    assert item.status is ReviewStatus.PROCESSING


def test_partial_failure_keeps_successful_clip(
    db: SqliteDatabase,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    failing = clip("clip-1")
    working = clip("clip-2")
    # clip-2 has no row; the FK is only needed for clips that are saved as review items.
    db.conn.execute(
        "INSERT INTO clips (id, project_id, asset_id, title, edl, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "clip-2",
            PROJECT,
            "asset-1",
            "Clip two",
            "{}",
            utcnow().isoformat(),
            utcnow().isoformat(),
        ),
    )
    clips = FakeClips([failing, working])
    clips.fail.add("clip-1")
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos)

    svc.reconcile_once()

    failed = reviews.get_by_clip("clip-1")
    ready = reviews.get_by_clip("clip-2")
    assert failed is not None and failed.status is ReviewStatus.FAILED
    assert ready is not None and ready.status is ReviewStatus.PROCESSING
    loaded = repos[0].get(run.id)
    assert loaded is not None and loaded.status is WorkflowStatus.REVIEW


def test_no_plans_marks_workflow_failed(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    clips = FakeClips([])
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos)

    svc.reconcile_once()

    loaded = repos[0].get(run.id)
    assert loaded is not None
    assert loaded.status is WorkflowStatus.FAILED
    assert loaded.error == "no Shorts worth making"


# --- Phase 4: unique moments, one best-fit style each (plan 5.7) ------------------

ALL_STYLES = ["hype", "meme", "cinematic"]


@pytest.mark.parametrize(
    ("signals", "styles", "expected"),
    [
        ({"formats": ("story",)}, ALL_STYLES, "cinematic"),
        ({"formats": ("lore",)}, ALL_STYLES, "cinematic"),
        ({"dialogue": True}, ALL_STYLES, "cinematic"),
        ({"category": HighlightCategory.CINEMATIC}, ALL_STYLES, "cinematic"),
        ({"formats": ("combat",)}, ALL_STYLES, "hype"),
        ({"formats": ("boss",)}, ALL_STYLES, "hype"),
        ({"category": HighlightCategory.ACTION}, ALL_STYLES, "hype"),
        ({"category": HighlightCategory.FUNNY}, ALL_STYLES, "meme"),
        ({"formats": ("unexpected",)}, ALL_STYLES, "meme"),
        ({"tags": ("rare",)}, ALL_STYLES, "meme"),
        # story wins over a meme-ish format: one moment, one style
        ({"formats": ("story", "unexpected")}, ALL_STYLES, "cinematic"),
        # no rule matched: the first requested style, never an unrequested one
        ({"formats": ("discovery",)}, ["meme", "cinematic"], "meme"),
        ({"formats": ("boss",)}, ["meme", "cinematic"], "meme"),
        ({"formats": ("boss",)}, ["cinematic", "meme"], "cinematic"),
        ({}, ["meme", "cinematic"], "meme"),
    ],
)
def test_best_fit_style_maps_a_moment_to_one_style(
    signals: dict[str, object], styles: list[str], expected: str
) -> None:
    candidate = ranked("cand-1", **signals).candidate  # type: ignore[arg-type]
    assert best_fit_style(candidate, styles) == expected


def test_best_fit_want_says_when_no_rule_matches() -> None:
    assert best_fit_want(ranked("cand-1").candidate) == ""
    assert best_fit_want(ranked("cand-2", formats=("discovery",)).candidate) == ""
    assert best_fit_want(ranked("cand-3", formats=("story",)).candidate) == "cinematic"
    assert best_fit_want(ranked("cand-4", category=HighlightCategory.FUNNY).candidate) == "meme"


def test_a_run_picks_top_moments_once_and_cuts_each_in_one_style(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    clips = FakeClips([clip("clip-1"), clip("clip-2", candidate_id="cand-2")])
    clips.selected = [
        ranked("cand-1", formats=("story",)),  # -> cinematic
        ranked("cand-2", formats=("combat",)),  # -> hype
    ]
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 4, "styles": ALL_STYLES})

    pairs = svc._short_clips(run, "Test stream", "", run.options)

    # one selection for the whole run, with `top` as the run's total
    assert clips.select_calls == [{"project_id": PROJECT, "top": 4, "include_maybe": False}]
    # one generate call per style actually used, each moment in exactly one group
    assert {c["args"][7]: set(c["kwargs"]["only"]) for c in clips.generate_calls} == {
        "cinematic": {"cand-1"},
        "hype": {"cand-2"},
    }
    assert [path.name for _clip, path in pairs] == ["cinematic", "hype"]


def test_a_moment_is_cut_once_not_once_per_style(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    clips = FakeClips([clip()])
    clips.selected = [ranked("cand-1", formats=("story", "unexpected"))]
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 4, "styles": ["meme", "cinematic"]})

    pairs = svc._short_clips(run, "Test stream", "", run.options)

    assert len(pairs) == 1
    assert len(clips.generate_calls) == 1
    assert clips.generate_calls[0]["args"][7] == "cinematic"
    assert clips.generate_calls[0]["kwargs"]["only"] == ["cand-1"]


def test_a_weak_pool_yields_fewer_clips_than_top(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    clips = FakeClips([clip()])
    clips.selected = [ranked("cand-1")]
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 4, "styles": ["meme", "cinematic"]})

    pairs = svc._short_clips(run, "Test stream", "", run.options)

    # `top` is a maximum: one moment worth cutting means one Short, not four
    assert len(pairs) == 1
    assert len(clips.generate_calls) == 1


def test_include_maybe_reaches_selection(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    clips = FakeClips([clip()])
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 2, "include_maybe": True})

    svc._short_clips(run, "Test stream", "", run.options)

    assert clips.select_calls == [{"project_id": PROJECT, "top": 2, "include_maybe": True}]


def test_the_flag_restores_one_generate_call_per_style(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plan section 10: with SPHURA_SELECTION_V2=0 the workflow cuts back to the
    pre-plan path - no unique pick, no best fit, every style cuts its own top moments."""
    monkeypatch.setenv("SPHURA_SELECTION_V2", "0")
    clips = FakeClips([clip("clip-1"), clip("clip-2", candidate_id="cand-2")])
    clips.selected = [
        ranked("cand-1", formats=("story",)),
        ranked("cand-2", formats=("combat",)),
    ]
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 4, "styles": ["meme", "cinematic"]})

    pairs = svc._short_clips(run, "Test stream", "", run.options)

    assert clips.select_calls == []  # no unique pick
    assert [c["args"][7] for c in clips.generate_calls] == ["meme", "cinematic"]
    assert all("only" not in c["kwargs"] for c in clips.generate_calls)  # no grouping
    assert len(pairs) == 4  # every generated clip, once per style call


def test_the_default_run_offers_every_style_to_best_fit(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    """With no styles requested the workflow default puts every style on the table, so
    a boss moment gets hype instead of falling back to the first style (plan 5.7)."""
    clips = FakeClips([clip()])
    clips.selected = [ranked("cand-1", formats=("boss",))]
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 4})

    pairs = svc._short_clips(run, "Test stream", "", run.options)

    assert clips.generate_calls[0]["args"][7] == "hype"
    assert len(pairs) == 1


def test_the_workflow_request_offers_every_style_but_the_manual_one_does_not() -> None:
    """The API copy of the same decision (plan 5.7 amendment): automated runs default
    to every style so best-fit can pick hype; the manual /shorts default is unchanged."""
    assert WorkflowRequest(path="x").styles == ["hype", "meme", "cinematic"]
    assert ShortsRequest().styles == ["meme", "cinematic"]


def test_one_style_failing_does_not_lose_the_other_styles(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    clips = FakeClips([clip("clip-1"), clip("clip-2", candidate_id="cand-2")])
    clips.selected = [
        ranked("cand-1", formats=("story",)),
        ranked("cand-2", formats=("combat",)),
    ]
    clips.fail_styles = {"cinematic"}
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 4, "styles": ALL_STYLES})

    pairs = svc._short_clips(run, "Test stream", "", run.options)

    assert [path.name for _clip, path in pairs] == ["hype"]
    assert clips.generate_calls[-1]["kwargs"]["only"] == ["cand-2"]


def test_a_selection_failure_marks_the_run_failed(
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    clips = FakeClips([])
    clips.select_error = SphuraError("no highlights yet; run analyze first")
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos)

    svc.reconcile_once()

    loaded = repos[0].get(run.id)
    assert loaded is not None
    assert loaded.status is WorkflowStatus.FAILED
    assert loaded.error == "no Shorts worth making"


def test_reconcile_queues_at_most_top_unique_moments(
    db: SqliteDatabase,
    repos: tuple[SqliteWorkflowRepository, SqliteReviewRepository, SqliteJobRepository],
) -> None:
    _workflows, reviews, _jobs = repos
    # clip-2 needs a row: the review item references it (same FK as test_partial_failure)
    db.conn.execute(
        "INSERT INTO clips (id, project_id, asset_id, title, edl, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "clip-2",
            PROJECT,
            "asset-1",
            "Clip two",
            "{}",
            utcnow().isoformat(),
            utcnow().isoformat(),
        ),
    )
    clips = FakeClips(
        [
            clip("clip-1"),
            clip("clip-2", candidate_id="cand-2"),
            clip("clip-3", candidate_id="cand-3"),
        ]
    )
    clips.selected = [
        ranked("cand-1", formats=("story",)),  # -> cinematic
        ranked("cand-2", category=HighlightCategory.ACTION),  # -> hype -> first requested
        ranked("cand-3", category=HighlightCategory.FUNNY),  # -> meme
    ]
    svc = service(repos, clips, FakeClipRepo())
    run = stored_run(repos, options={"top": 2, "styles": ["meme", "cinematic"]})

    svc.reconcile_once()

    # top=2 means two unique moments in the Review Queue - not two per style
    assert {clip_id for clip_id, _path in clips.renders} == {"clip-1", "clip-2"}
    assert reviews.get_by_clip("clip-3") is None
    for clip_id in ("clip-1", "clip-2"):
        item = reviews.get_by_clip(clip_id)
        assert item is not None and item.status is ReviewStatus.PROCESSING
    loaded = repos[0].get(run.id)
    assert loaded is not None and loaded.status is WorkflowStatus.REVIEW


def _clip_service(
    rows: list[RankedHighlight], taste_model: SimpleNamespace | None = None
) -> ClipService:
    class _Queries:
        def highlights(
            self, project_id: str, mode: object = None, limit: object = None
        ) -> list[RankedHighlight]:
            return list(rows)

        def taste(self) -> SimpleNamespace | None:
            return taste_model

    return ClipService(
        queries=_Queries(),  # type: ignore[arg-type]
        clips=SimpleNamespace(),  # type: ignore[arg-type]
        queue=SimpleNamespace(),  # type: ignore[arg-type]
        assets=SimpleNamespace(),  # type: ignore[arg-type]
        storage=SimpleNamespace(),  # type: ignore[arg-type]
    )


def test_select_stops_at_the_quality_floor() -> None:
    rows = [
        ranked("cand-1", peak=60.0, score=0.9, formats=("story",)),
        ranked("cand-2", peak=1000.0, score=0.4, formats=("combat",)),  # below FLOOR
        ranked("cand-3", peak=2000.0, score=0.8, formats=("boss",)),
    ]

    picked = _clip_service(rows).select(PROJECT, top=4)

    assert [r.candidate.id for r in picked] == ["cand-1"]


def test_select_leaves_maybe_out_unless_asked() -> None:
    rows = [
        ranked("cand-1", peak=60.0, score=0.9),
        ranked("cand-2", peak=1000.0, score=0.85, tier=HighlightTier.MAYBE),
        ranked("cand-3", peak=2000.0, score=0.8),
    ]
    service_ = _clip_service(rows)

    assert [r.candidate.id for r in service_.select(PROJECT, top=4)] == ["cand-1", "cand-3"]
    assert [r.candidate.id for r in service_.select(PROJECT, top=4, include_maybe=True)] == [
        "cand-1",
        "cand-2",
        "cand-3",
    ]


def test_select_skips_moments_the_taste_model_rejected() -> None:
    rows = [
        ranked("cand-1", peak=60.0, score=0.9),
        ranked("cand-2", peak=1000.0, score=0.85),
    ]
    taste = SimpleNamespace(rejected=lambda c: c.id == "cand-2")

    picked = _clip_service(rows, taste).select(PROJECT, top=4)

    assert [r.candidate.id for r in picked] == ["cand-1"]


def test_select_caps_the_pool_at_top() -> None:
    rows = [
        ranked("cand-1", peak=60.0, score=0.9),
        ranked("cand-2", peak=1000.0, score=0.85),
    ]

    picked = _clip_service(rows).select(PROJECT, top=1)

    assert [r.candidate.id for r in picked] == ["cand-1"]


def test_select_explained_says_why_each_moment_was_left_out() -> None:
    rows = [
        ranked("cand-1", peak=60.0, score=0.9),
        ranked("cand-2", peak=1000.0, score=0.85, tier=HighlightTier.MAYBE,
               formats=("story",)),  # gates clear, only the tier rule kept it out
    ]

    picked, reasons = _clip_service(rows).select_explained(PROJECT, top=4)

    assert [r.candidate.id for r in picked] == ["cand-1"]
    assert reasons["cand-1"].startswith("STRONG 0.90")
    assert "tier cap" in reasons["cand-2"]  # plan 5.9: the gate, in its own words


def test_select_explained_names_a_rejected_moment_as_yours() -> None:
    rows = [
        ranked("cand-1", peak=60.0, score=0.9),
        ranked("cand-2", peak=1000.0, score=0.85),
    ]
    taste_model = SimpleNamespace(rejected=lambda c: c.id == "cand-2")

    picked, reasons = _clip_service(rows, taste_model).select_explained(PROJECT, top=4)

    assert [r.candidate.id for r in picked] == ["cand-1"]
    assert reasons["cand-2"] == "you rejected this moment in the Review Queue"
