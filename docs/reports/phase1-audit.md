# Phase 1 — Implementation-Readiness Audit
## Automating VOD → Shorts → Review Queue

**Status:** audit / design only. No application code has been changed.
**Baseline:** `D:\clipforge\analysis.md` (architecture baseline), re-verified against source on 2026-12-03.
**Verdict:** the requested workflow is feasible as a strictly additive layer. The existing ingest, analysis, ranking, planning, clip generation, rendering, export and publishing services can all be reused as-is. The missing pieces are a persistent workflow record, a persistent review-item record, a reconciler that survives restarts, and a Review Queue UI.

---

## Verification legend

| Tag | Meaning |
|---|---|
| **[V]** | Verified in source, with file/line reference |
| **[A]** | Assumption or inference; needs confirmation |
| **[R]** | Recommendation / design decision proposed by this audit |

All paths are relative to `D:\clipforge` unless absolute.

---

## 1. Non-negotiable constraints

These are treated as invariants for the implementation:

1. Do not change AI judging prompts, Gemma model selection, frame counts, JSON schema, Ollama concurrency, scoring, ranking, tiers, thresholds, or the analysis pipeline design.
2. Do not remove or bypass the manual Moments, Make Shorts, editor, export or publish flows.
3. Do not change `AnalysisService`/`AnalyzeHandler` stage behavior.
4. Reuse existing services; do not create a second ranking, clip builder, renderer or publisher.
5. Everything below is additive and feature-gated until explicitly approved.

**Verified constraint anchors**

- Judge and compare stages are called in `AnalyzeHandler` at `engine/src/sphura/application/analyze.py:150-151`; stage weights at `:26-32`. **[V]**
- Ranking is `rank(found, mode, limit, taste)` in `QueryService.highlights` at `engine/src/sphura/application/queries.py:101-108`. **[V]**
- Selection/planning is `ClipService.plans` → `beat_plans` at `engine/src/sphura/application/clips.py:257-262`; copywriting is inside `ClipService.generate`/`make_plan` (`clips.py:219-236`, `:303-316`). **[V]**
- Rendering is `ClipService.render` → `RenderHandler` (`clips.py:363-380`, `:1236-1381`). **[V]**
- Publishing is `PublishService.publish`, requiring `confirmed: true` (`engine/src/sphura/application/publish.py:481-483`). **[V]**

---

## 2. What actually happens today

### 2.1 Current execution path

```
UI "Process" (web/index.html:893-902)
  → POST /v1/ingest                    (api/app.py:123-133)
      → IngestService.ingest_local_file (application/ingest.py:101-158)
          → probe, fingerprint, dedupe by fingerprint
          → create Project + MediaAsset
          → enqueue CHECKSUM job
  → POST /v1/projects/{id}/analyze     (api/app.py:153-155)
      → AnalysisService.start          (application/analyze.py:48-61)
          → dedupe only queued/running ANALYZE
          → enqueue ANALYZE job
  → LocalJobQueue workers              (infrastructure/queue/local_queue.py)
      → AnalyzeHandler                 (application/analyze.py:71+)
          → extract → transcribe → signals → judge → compare
          → candidates.replace_for_asset
          → self.after(project_id)     (analyze.py:165-166)
      → AutoMakeService.after_analysis (application/automake.py:40-59)
          → if enabled: daemon thread
          → top plans not already made
          → make_plan(first variant) → render
  → RENDER jobs                        (application/clips.py:1236-1381)
      → internal renders/<name>.mp4
      → clips.output_path / rendered_at
      → .key freshness sidecar
      → copy to export_dir + .txt copy sidecar
  → Shorts tab                         (api/ui.py:680-717)
      → only clips whose output file exists
  → Publish panel                      (api/ui.py:1349-1388; application/publish.py)
      → prepare → publish (confirmed) → publishes row
```

### 2.2 Step-by-step semantics

| Step | Existing code | What it really does | Persistence / recovery |
|---|---|---|---|
| Import | `IngestService.ingest_local_file` (`ingest.py:101-158`) | Validates path, size, container, probes, computes fast fingerprint, reuses an existing project for the same fingerprint, otherwise creates `Project` + `MediaAsset` and enqueues `CHECKSUM`. | Project/asset persisted. Checksum job persisted. **[V]** |
| Analyze | `AnalysisService.start` (`analyze.py:48-61`) | Rejects only an existing **queued/running** `ANALYZE` for that project. A completed or failed analysis does not block a new one. | `ANALYZE` job persisted in `jobs`. Finished stages are skipped on re-run via the manifest (`AnalyzeHandler` docstring, `analyze.py:72`). **[V]** |
| Judge/compare | `AnalyzeHandler` (`analyze.py:146-163`) | Same pipeline. `after(project_id)` is called only after successful completion of all stages. | Candidates replaced atomically per asset by `replace_for_asset`. **[V]** |
| Rank | `QueryService.highlights` (`queries.py:101-108`) | `rank(...)` with project mode, limit and taste model. | Derived from candidates; no new state. **[V]** |
| Select moments | `ClipService.plans` (`clips.py:257-262`) for story/plan mode; `ClipService.generate(top, …)` (`clips.py:131-255`) for Make Shorts mode | `generate` filters taste-rejected moments and TOP/STRONG tiers unless `include_maybe`; `only` forces an explicit moment list. `plans` returns `Plan` objects (story + format + variant order + score). | Clips saved in `clips`; plans are recomputed each call. **[V]** |
| Build clip | `build_clip` / `make_plan` (`clips.py:177-253`, `:264-339`) | Creates editable EDL, effects, music, captions, copy. `generate` reuses an existing clip for the same `(candidate, style, format)` so manual edits survive. `make_plan` reuses the existing clip for the same `plan.key:variant`. | `clips.edl` JSON plus `version`, `updated_at`. **[V]** |
| Render | `ClipService.render` (`clips.py:363-380`) | Enqueues one `RENDER` job per clip. Stores `export_dir` in `publish` before enqueue. **Does not dedupe queued/running renders for the same clip.** | `jobs` row; clip EDL has export dir. **[V]** |
| Render worker | `RenderHandler._render` (`clips.py:1264-1381`) | Serializes renders per clip in-process, produces internal `renders/<name>.mp4`, sets `clips.output_path`, writes `.key`, optionally copies to `export_dir` and writes `.txt`. | `clips.output_path`/`rendered_at`; `.key` enables freshness checks. **[V]** |
| List Shorts | `GET /v1/projects/{id}/shorts` (`ui.py:680-717`) | Returns only clips whose `output_path` exists. Includes active render progress. Does **not** return queued/failed renders as items. | In-memory `batches` plus `jobs` query. **[V]** |
| Jobs tray | `GET /v1/jobs/recent` (`ui.py:947-969`) | Only jobs started/finished in the last 2 minutes, plus running/queued. Failed renders disappear from the tray after 2 minutes. | `jobs` table. **[V]** |
| Publish | `PublishService.prepare/publish` (`publish.py:360-538`) | `prepare` validates the exported file, probes it, builds metadata and warnings. `publish` needs explicit confirmation, checks channel, active duplicate uploads, exact-file duplicate and daily quota. | `publishes` row with status `queued/uploading/processing/finishing/done/failed/cancelled` (`migrations/0012_publish.sql`). **[V]** |

### 2.3 Existing automation precedent

`AutoMakeService` is the only existing post-analysis automation:

- Disabled by default, count 3, clamped 1–6 (`automake.py:18`, `:34-38`). **[V]**
- `after_analysis` starts a daemon thread only if enabled (`automake.py:40-43`). **[V]**
- `_make` computes already-made plan stories, takes `plans(...)` in their existing order, makes `plan.variants[0]`, renders to `stories/<format>` (`automake.py:45-58`). **[V]**
- All exceptions are caught and logged (`automake.py:58-59`); **nothing is persisted about the pending/failed work**, so a crash between analysis and render loses the automation for that project. **[V]**

This is the right behavioral precedent, but not a sufficient orchestrator.

---

## 3. Reuse inventory

| Capability | Existing unit | Reuse decision |
|---|---|---|
| Import + dedupe | `IngestService.ingest_local_file` | **Reuse unchanged.** Workflow calls it. `already_registered` is informational. |
| Analysis | `AnalysisService.start` / `AnalyzeHandler` | **Reuse unchanged.** Workflow records the returned job id and observes it. Do not add a second analysis path. |
| Ranking | `QueryService.highlights` / `rank(...)` | **Reuse unchanged.** Do not re-rank or add filters. |
| Moment selection (Make Shorts) | `ClipService.generate(top, styles, …)` | **Reuse unchanged** for the default "Make Shorts" automation. |
| Moment selection (stories/plans) | `ClipService.plans` + `make_plan` | **Reuse unchanged** for the AutoMake-style mode. |
| Clip construction | `build_clip` / `make_plan` | **Reuse unchanged.** |
| Copywriting | existing `write_copy` calls inside `generate`/`make_plan` | **Reuse unchanged.** Same LLM calls as the manual path; not a new AI feature. |
| Render | `ClipService.render` + `RenderHandler` | **Reuse unchanged.** Add only orchestrator-side dedupe. |
| Export | `RenderHandler` copy to `export_dir` + `.txt` | **Reuse unchanged.** Workflow passes the same `shorts_folder(...)` path the manual UI uses. |
| Freshness | `final_key` / `final_fresh` (`clips.py:1478-1497`) | **Reuse unchanged** for approval/export verification. |
| Publish | `PublishService.prepare/publish/cancel/retry/history` | **Reuse unchanged.** Review Queue links to it; it does not reimplement uploads. |
| Queue recovery | `LocalJobQueue.start` requeues all `RUNNING` at startup (`local_queue.py:85-89`) | **Reuse unchanged.** Reconciler maps requeued jobs back to workflow items. |
| Event bus | `EventBus.subscribe` (`ports/queue.py:34-41`) | **Reuse for wake-ups**, but never as the sole source of truth. Periodic reconciliation is required for restart recovery. |
| UI publishing panel | existing prepare/publish UI and endpoints | **Reuse unchanged**; add a deep link from Review Queue. |

---

## 4. Gaps that Phase 1 must close

| # | Gap | Evidence | Consequence today |
|---|---|---|---|
| G1 | No persistent workflow/run record | `jobs` has no parent/workflow id (`migrations/0001_initial.sql:25-40`); AutoMake state is only a JSON settings file and a daemon thread (`automake.py:21-25`, `:40-43`) | A crash between analysis success and clip/render creation loses the automation; no idempotency across restarts. |
| G2 | No review/approval state for clips | `clips` columns are only `id/project_id/asset_id/candidate_id/title/edl/version/output_path/rendered_at/created_at/updated_at` (`migrations/0003_clips.sql`); `publish["chosen"]` only selects a plan version (`clips.py:341-351`) | There is no concept of "ready for review", "approved" or "rejected". |
| G3 | In-memory batch state | `batches` dict in `api/ui.py:214` | Shorts planning/render status disappears on restart. |
| G4 | Shorts endpoint hides in-flight/failed items | `ui.py:683-685` skips clips without an existing file | A central queue cannot be built on this endpoint alone. |
| G5 | Failed renders are transient in the UI | `/v1/jobs/recent` only looks back 2 minutes (`ui.py:950`) | Failures become invisible unless the user opens project jobs or logs. |
| G6 | `AnalysisService.start` does not dedupe completed analysis | `analyze.py:51-53` only checks queued/running | Repeated one-action imports can trigger a second (mostly cached but still expensive) analysis. |
| G7 | `render()` does not dedupe per clip | `clips.py:363-380` enqueues unconditionally | Reconciler retries or double-clicks can queue duplicate renders. |
| G8 | `projects.status` is not maintained | Only model/repository references found; no update path to `ANALYZING/READY/FAILED` | Workflow must derive progress from `jobs` and `candidates`, not `project.status`. |
| G9 | No link from a publish row back to a review item | `publishes.kind/source_id` exists (`0012_publish.sql`), but no review table | "Published" cannot be shown centrally without a join on `(kind='clip', source_id=clip_id)`. |
| G10 | No automated test coverage for queue/workflow | `engine/tests` contains `test_editor.py`, `test_voice_intel.py`, `test_voice_intel2.py` only | New state machine needs its own tests; no existing harness to lean on. |

---

## 5. Target design (additive)

```
One-action request
  POST /v1/workflows
        │
        ▼
  WorkflowService.start()
        │  ingest (existing)
        │  create workflows row
        │  analysis: attach to active ANALYZE, skip if already successful,
        │            or enqueue via AnalysisService.start (existing)
        ▼
  WorkflowService reconciler thread (single instance, DB-backed)
        │  on ANALYZE success:
        │      selection policy:
        │        "shorts" → ClipService.generate(...) (existing Make Shorts)
        │        "plans"  → ClipService.plans + make_plan (existing AutoMake)
        │      for each clip: upsert review_items row (PROCESSING)
        │      ClipService.render(clips, shorts_folder(...)/...) (existing)
        │      record render_job_id
        │  while items active:
        │      map RENDER job result → READY (verify export path + freshness)
        │                failure      → FAILED
        │      map publishes done     → PUBLISHED
        │      detect edits/stale files → READY (invalidate approval)
        ▼
  Review Queue
    GET  /v1/review
    GET  /v1/review/{id}
    POST /v1/review/{id}/approve
    POST /v1/review/{id}/reject
    POST /v1/review/{id}/retry
    POST /v1/review/{id}/reopen
        │
        ▼
  Existing editor / existing publish panel
```

### 5.1 Why a dedicated reconciler instead of a new `JobType`

A new job type would run inside the same two worker threads used by analysis and rendering. Selection/copywriting can take seconds per clip, and the existing AutoMake precedent already uses a daemon thread. A DB-backed reconciler with its own thread:

- does not consume render/analysis worker slots;
- can resume after restart without needing a payload schema change to `jobs`;
- can observe both `jobs` and `publishes` and repair state;
- keeps `JobType` and `LocalJobQueue` untouched.

**Alternative considered and rejected for Phase 1:** adding `JobType.WORKFLOW`. It would give queue persistence for free, but complicates handler registration and can starve analysis/render. **[R]**

---

## 6. Review status model

### 6.1 Canonical statuses

`ReviewStatus` (new `StrEnum`) with exactly the required labels:

| Stored value | UI label | Meaning |
|---|---|---|
| `processing` | Processing | Analysis, moment selection, planning, render queued/running, or export verification in progress. |
| `ready` | Ready for review | A rendered file exists and is verified current; waiting for a decision. |
| `approved` | Approved | User approved; export/delivery is being finalised or needs a fresh render. |
| `rejected` | Rejected | User rejected; retained for audit and excluded from publish actions in the queue. |
| `exported` | Exported | Approved and a current export file is present in the export folder. |
| `published` | Published | A `publishes` row for this clip reached `done` with a YouTube video id. |
| `failed` | Failed | The current attempt failed; `error` and retry information are present. |

### 6.2 Transitions

```
processing ──render ok + file fresh──▶ ready
processing ──analysis/render/export error──▶ failed
ready ──approve──▶ approved
ready ──reject───▶ rejected
approved ──export verified──▶ exported
approved ──verification/render error──▶ failed
exported ──publish done──▶ published
exported ──publish failed──▶ exported   (upload failure is not a review failure)
published ──(terminal)──▶ published
rejected ──reopen──▶ ready
failed ──retry──▶ processing
any non-published ──clip deleted or moment re-analysis removed it──▶ failed
```

Rules:

1. **Approval is a decision, not proof the file is current.** The approve endpoint records `approved_at`, then verifies `final_fresh(clip, export_path)`; only then does it move to `exported`.
2. **Any timeline change invalidates approval.** `ClipService.apply_edit` increments `clip.version` (`clips.py:998`). If `clip.version` differs from the stored `approved_version`, the item returns to `ready` (or `processing` if a render is running) and `approved_at` is cleared. This is deliberate: approvals must not survive an edit.
3. **Copy-only changes.** `edit_text` changes `publish` but does not increment `version` (`clips.py:700-723`). Title/description changes do not make the video stale; on-screen text changes do (`final_fresh` includes overlays). The queue should refresh the displayed copy and show "edited after approval" but keep the approval; auto-publish is not part of Phase 1, so this is not safety-critical. **[R]**
4. **A rejected item is not deleted.** Its clip and export stay on disk; this preserves the existing editing/export behavior and allows reopening.
5. **Published is derived, not manually set.** It is driven by `publishes.status == "done"` and `video_id` for `(kind="clip", source_id=clip_id)`. A legacy publish from the Shorts tab will therefore also mark the item published; this is correct and does not add a guard to `PublishService`.

### 6.3 Workflow status (internal, separate from review status)

`workflows.status` is intentionally coarse:

- `processing` — the orchestrator is still driving analysis/selection/render enqueue.
- `review` — all selected clips have been handed to rendering; per-item states now carry the detail.
- `failed` — the orchestrator could not continue (analysis failed, no plans, or an unhandled selection error).
- `cancelled` — user cancelled the run before handoff.

`workflows.stage` carries the human-readable step (`ingesting`, `analyzing`, `selecting`, `rendering`, `review`, `failed`). Do not conflate this with review status.

---

## 7. Data model changes

### 7.1 New migration `0013_workflow.sql`

Next file after `0012_publish.sql`; migration runner sorts by numeric prefix and uses `PRAGMA user_version` (`db.py:50-59`). **[V]**

```sql
-- One row per one-action import/process run. Survives restarts and prevents duplicate work.
CREATE TABLE workflows (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_path    TEXT NOT NULL,
    status         TEXT NOT NULL,              -- processing | review | failed | cancelled
    stage          TEXT NOT NULL DEFAULT '',   -- ingesting | analyzing | selecting | rendering | review | failed
    selection      TEXT NOT NULL,              -- shorts | plans
    options        TEXT NOT NULL DEFAULT '{}', -- top, styles, lengths, game, count ...
    analyze_job_id TEXT,
    error          TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    finished_at    TEXT
);
CREATE INDEX idx_workflows_project ON workflows(project_id, created_at);
CREATE INDEX idx_workflows_status ON workflows(status, created_at);

-- One row per clip in the central Review Queue. clip_id is nullable so a re-analysis that
-- removes a candidate does not erase the review history; the row is marked failed instead.
CREATE TABLE review_items (
    id              TEXT PRIMARY KEY,
    workflow_id     TEXT REFERENCES workflows(id) ON DELETE SET NULL,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    clip_id         TEXT REFERENCES clips(id) ON DELETE SET NULL,
    candidate_id    TEXT,
    title           TEXT NOT NULL DEFAULT '',
    style           TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL,             -- processing | ready | approved | rejected | exported | published | failed
    stage           TEXT NOT NULL DEFAULT '',
    render_job_id   TEXT,
    export_path     TEXT,
    publish_id      TEXT,
    clip_version    INTEGER,
    approved_version INTEGER,
    error           TEXT,
    note            TEXT,
    approved_at     TEXT,
    rejected_at     TEXT,
    exported_at     TEXT,
    published_at    TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
-- One queue row per clip, across runs. A later workflow reuses/reopens the row.
CREATE UNIQUE INDEX idx_review_items_clip ON review_items(clip_id) WHERE clip_id IS NOT NULL;
CREATE INDEX idx_review_items_status ON review_items(status, created_at);
CREATE INDEX idx_review_items_project ON review_items(project_id, created_at);
```

Notes:

- `publish_id` is a convenience link. Reconciliation still joins on `(kind='clip', source_id=clip_id)` because `publishes` has no FK (`0012_publish.sql:3-27`). **[V]**
- `clip_id` uses `ON DELETE SET NULL`, not cascade, because `SqliteClipRepository.delete_except` hard-deletes clips whose candidates disappeared (`repositories.py:411-419`). Review history should not silently vanish; the reconciler marks the item `failed` with a clear error. **[V]**
- No changes to `jobs`, `clips`, `candidates` or `publishes` tables are required. Review state does **not** go into `clips.publish` because the queue must be queryable centrally without decoding every EDL JSON. **[R]**

### 7.2 Domain additions

- `domain/models.py`: `ReviewStatus(StrEnum)`, `ReviewItem` dataclass, `Workflow` dataclass (pure data, no IO).
- `ports/repositories.py`: `ReviewRepository` and `WorkflowRepository` protocols with `add/get/update/list/filter`.
- `infrastructure/persistence/sqlite/reviews.py`: repository implementations using `SqliteDatabase.tx()` for state changes.
- `application/workflow.py`: `WorkflowService` (start, reconcile, approve, reject, retry, reopen) and `ReviewService` queries, or one service with query methods. Prefer one `WorkflowService` plus a thin `ReviewService` read model if the file grows.

**Do not** add these concerns to `ClipService`. It must remain the editing/render service. The orchestrator calls it exactly as the UI does.

---

## 8. Orchestrator design

### 8.1 Start (`POST /v1/workflows`)

Request (proposed):

```json
{
  "path": "D:\\stream\\recording.mp4",
  "project_name": null,
  "mode": "auto",
  "selection": "shorts",
  "top": 4,
  "styles": ["meme", "cinematic"],
  "lengths": {},
  "game": null,
  "caption_bar": null,
  "plain": false
}
```

Flow:

1. Validate input.
2. Refuse a second active workflow for the same project (`processing` status) with `409`.
3. `IngestService.ingest_local_file(...)` — reuse.
4. Create `workflows` row with `status=processing`, `stage=ingesting`.
5. Decide analysis:
   - active `ANALYZE` (`queued/running`) for project → attach its id;
   - latest successful `ANALYZE` and `queries.candidates(project_id)` non-empty → skip to selection;
   - otherwise `AnalysisService.start(project_id)` — reuse; store job id.
6. Wake the reconciler.
7. Return `{workflow, project, analyze_job, already_registered}`.

The existing `POST /v1/ingest` and `POST /v1/projects/{id}/analyze` stay untouched. The UI's Process button can switch to `/v1/workflows` behind a feature flag; the old path remains available.

### 8.2 Selection policy

Two modes, both reusing existing entry points:

**`selection="shorts"` (default; matches the manual Make Shorts path)**

For each requested style, exactly as `make_shorts` does at `ui.py:335-346`:

```python
clips = engine.clips.generate(
    project_id, top, None, include_maybe, AspectRatio.VERTICAL,
    None, not plain, style, game, length_s, caption_bar,
)
jobs = engine.clips.render(clips, shorts_folder(project.name) / style)
```

This is the same ranking (`highlights`), same tier/taste filter, same copywriter and same renderer as manual Make Shorts. **[V]**

**`selection="plans"` (matches AutoMake)**

Exactly as `AutoMakeService._make` (`automake.py:45-58`):

```python
game = detect_game(project.name) or ""
made = {(c.publish.get("plan") or {}).get("story") for c, _ in queries.clips(project_id)}
out = shorts_folder(project.name) / "stories"
todo = [p for p in clips.plans(project_id, game) if p.key not in made]
for plan in todo[:count]:
    clip = clips.make_plan(project_id, plan, plan.variants[0], GAMES.get(game, {}).get("name"))
    clips.render([clip], out / plan.format)
```

No new scoring, ordering or filtering. **[V]**

**Decision D1:** which mode is the default for Phase 1? Recommendation: `shorts`, because the requested output is "existing Make Shorts" and it supports styles/lengths; keep `plans` as an option. If the user's intent is "the best stories, one version each", choose `plans`.

### 8.3 Review item creation

For every clip returned/enqueued:

- Upsert by `clip_id` (unique partial index). If a row exists:
  - reset it to `processing` only when this run actually re-renders it;
  - otherwise leave `ready/rejected/approved/exported/published` alone.
- Snapshot `title`, `style`, `candidate_id`, `clip_version`.
- Set `stage="queued"`.
- After `render` returns, store `render_job_id`.

Because `generate` reuses clips by `(candidate, style, format)` (`clips.py:178-182`) and `make_plan` reuses by `plan.key:variant` (`clips.py:278-292`), re-running the selection is idempotent at the clip level.

### 8.4 Reconciler loop

Single daemon thread, started in `LocalEngine.start()` and stopped in `stop()` alongside `queue`, `downloads`, `reels`, `publish` (`container.py:110-122`). **[V]**

Every tick (e.g. 2 s; no busy loop):

1. **Processing workflows**
   - `ANALYZE` queued/running → update `stage`.
   - `ANALYZE` failed/cancelled → `workflows.status=failed`, `error=job.error`.
   - `ANALYZE` succeeded → selection once (guarded by `workflows.stage` and DB transaction).
   - No active job and no candidates → `failed` with "no highlights were produced".
2. **Review items in `processing`**
   - If no `render_job_id`, find the latest `RENDER` job for `payload.clip_id`; if none and no active render, enqueue via `ClipService.render` only if the clip still exists. Record the job id.
   - Render succeeded → verify `job.result["exported"]` or `job.result["path"]` exists; run `final_fresh(clip, path)`; set `ready` if fresh, else `failed` with a clear "export is stale" error.
   - Render failed/cancelled → `failed` with the job error.
3. **Approved items**
   - Verify export path exists and `final_fresh` is true → `exported`, `exported_at=now`.
   - If stale/missing → re-render once, keep `approved` with `stage="re-rendering"`; if that fails → `failed`.
4. **Exported items**
   - Poll `PublishService.history()` or the repository for `(kind='clip', source_id=clip_id)`; if any `done` with `video_id` → `published`, set `publish_id`, `published_at`.
   - If a publish is active (`queued/uploading/processing/finishing`) → `stage="publishing"` (status stays `exported`).
   - If the latest publish is `failed` → keep `exported`, surface `publish_error` in the detail view; the user retries through the existing publish panel.
5. **All items (drift detection)**
   - `clip is None` → `failed` "the clip no longer exists".
   - `clip.version != approved_version` and status in (`approved`, `exported`) → `ready`, clear `approved_at`/`exported_at`.
   - `final_fresh(clip, export_path) is False` → `ready` and optionally enqueue a re-render (only if the user is looking at the item; avoid automatic render loops).
   - Do **not** auto-approve, auto-reject or auto-publish.

The reconciler must be idempotent: every action is "check DB/file state, then transition with a conditional `UPDATE ... WHERE status = ?`". A crash mid-tick is repaired on the next start.

### 8.5 Queue recovery mapping

- On startup, `LocalJobQueue.start` requeues all `RUNNING` jobs (`local_queue.py:85-89`). **[V]**
- A requeued `ANALYZE` updates the existing workflow through `analyze_job_id`.
- A requeued `RENDER` updates the existing review item through `render_job_id`.
- If a render was enqueued but the job id was never stored (crash between `render()` return and DB write), the reconciler finds it by `jobs.list_for_project(project_id)` and `payload.clip_id`. **[V]**
- If the app was closed after analysis success but before `after` ran, the reconciler sees `ANALYZE` succeeded and no selection yet → continues. This directly fixes the AutoMake loss window. **[V]**

### 8.6 Dedupe and idempotency rules

| Layer | Rule |
|---|---|
| One-action start | Reject if a `workflows` row for the project is `processing` (409). Optionally also a unique partial index `WHERE status='processing'`. |
| Ingest | Existing fingerprint reuse (`ingest.py:125-136`). Do not create a second asset/project for the same file. |
| Analysis | Use `AnalysisService.start`; attach to active job. Skip if latest analysis succeeded and candidates exist. Do not re-analyze a completed project unless the user explicitly retries. |
| Selection | `generate`/`make_plan` reuse existing clips. Guard the "selection done" transition in the workflow row so two ticks cannot both select. |
| Review item | Unique `clip_id`; upsert, never duplicate. |
| Render | Before enqueue, check for any `RENDER` job for the clip with status `queued/running`; only enqueue if none. This fills G7 without changing `ClipService`. |
| Publish | Existing `PublishService` already blocks active duplicate uploads and exact-file duplicates (`publish.py:496-502`). Reuse. |

---

## 9. API changes

All new routes are additive. Put them in a new `api/review.py` router and include it in `create_app` next to `build_router(v1)` (`api/app.py:121`), or add them to `api/ui.py` if the team prefers the existing pattern. The former keeps `ui.py` from growing further. **[R]**

### 9.1 One-action workflow

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/workflows` | Start import + analysis + selection + render in one call. Returns workflow, project and analysis job. |
| `GET` | `/v1/workflows/{id}` | Workflow detail: stage, error, selected items, counts by review status. |
| `POST` | `/v1/workflows/{id}/cancel` | Cancel before handoff; optionally cancel active `ANALYZE`/render jobs through `queue.cancel`. Do not delete clips. |
| `POST` | `/v1/workflows/{id}/retry` | Retry a `failed` workflow from its failed stage without re-importing. |

`POST /v1/workflows` request/response should mirror the existing `ShortsRequest` fields (`ui.py:73-82`) to avoid a parallel option vocabulary.

### 9.2 Review Queue

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/v1/review?status=&project_id=&limit=&offset=` | Central queue. Returns items with clip snapshot, export path, error, timestamps and counts per status. |
| `GET` | `/v1/review/{item_id}` | Detail: clip, editor link, export freshness, publish history, workflow context. |
| `POST` | `/v1/review/{item_id}/approve` | Record approval, verify freshness, transition to `exported` or `approved` (if re-render needed). |
| `POST` | `/v1/review/{item_id}/reject` | Record rejection with optional note. Does not delete files. |
| `POST` | `/v1/review/{item_id}/reopen` | Rejected/failed → `ready` (user decision). |
| `POST` | `/v1/review/{item_id}/retry` | Failed → `processing`; re-enqueue analysis or render as appropriate. |
| `GET` | `/v1/review/counts` | Badge counts for the nav (or include in `GET /v1/review`). |

**No new publish endpoint is required.** The Review Queue's "Publish" action opens the existing publish panel for the clip (`prepare`/`publish` already work by `kind="clip", source_id=clip_id`). This preserves the explicit confirmation and quota checks. **[V]**

### 9.3 Existing endpoints that must not change

- `POST /v1/ingest`, `POST /v1/projects/{id}/analyze`
- `GET /v1/projects/{id}/shorts`, `POST /v1/projects/{id}/shorts`
- `GET/PUT /v1/clips/{id}/editor`, `/copy`, `/music`, `/text`, `/video`, `/frame.jpg`
- `GET/POST /v1/publish*`
- `GET /v1/jobs/recent`

The Review Queue is an additional projection, not a replacement for these.

---

## 10. UI changes

The SPA is `engine/src/sphura/web/index.html`; `api/ui.py:220-221` serves it per request, so a UI-only change needs no restart. **[V]**

### 10.1 New "Review" nav item

- Add a nav entry next to the existing project tabs. `nav(key)` is at `index.html:727`; the current project view includes Moments, Make Shorts, Shorts and editor surfaces. **[V]**
- Badge: count of `ready` items across all projects (poll `/v1/review/counts` every few seconds while visible).
- The tab is **global**, not project-scoped, because the requirement is a central queue.

### 10.2 Queue view

Group/sort by status, default "Ready for review" first:

```
[ Processing 3 ] [ Ready 12 ] [ Approved 1 ] [ Exported 4 ] [ Published 20 ] [ Rejected 2 ] [ Failed 1 ]

┌ thumb ─┬ Title / project / style ────────────────┬ status ─┬ duration ┬ actions ┐
│        │ "Boss finally falls" · Stream 12 · meme  │ Ready   │ 0:38     │ Open · Approve · Reject
└────────┴─────────────────────────────────────────┴─────────┴──────────┴─────────┘
```

Row fields:

- thumbnail: existing `/v1/clips/{id}/frame.jpg` (`ui.py:978-990`) or the moment thumb (`ui.py:289-308`); **[V]**
- title, project, style, rank, duration (`clip.output_duration_s`);
- status badge and stage;
- error text for `failed`;
- export path / "file missing";
- publish state if any (`publishes.status`).

Actions:

- **Open** → existing editor (`/v1/clips/{id}/editor` and existing editor UI). Do not fork the editor.
- **Approve** → `POST /v1/review/{id}/approve`; show a toast "Approved — export verified" or "Approved — re-rendering".
- **Reject** → confirmation with optional note.
- **Publish** → existing publish panel for the clip; after upload, the queue updates to Published via reconciliation.
- **Retry** → for `failed` items.
- **Reopen** → for `rejected`.

### 10.3 Processing rows

A `processing` item may not have a rendered file yet. Show:

- workflow stage (`analyzing`, `selecting`, `rendering`) and job progress from `jobs` (`/v1/jobs/recent` or the review payload);
- a disabled Open/Approve until `ready`;
- the project name and title as soon as the clip exists (title is written during selection).

### 10.4 Compatibility

- Do not remove the existing Shorts tab. It remains the manual library of rendered clips.
- Do not change the Moments tab or its rating controls.
- The "Process" button can call `/v1/workflows` when the feature flag is on; when off, keep `processPath()` exactly as it is (`index.html:893-902`). **[V]**
- The auto-make checkbox (`index.html:1357`) and `AutoMakeService` remain; Phase 1 does not replace them.

---

## 11. Failure matrix

| Scenario | Detection | State | Recovery | User action |
|---|---|---|---|---|
| File missing / empty / unsupported at import | `ingest_local_file` raises (`ingest.py:111-121`) | No workflow row (or `failed` before insert) | Fix path | Retry |
| Same file imported again | `already_registered` from fingerprint reuse (`ingest.py:125-136`) | Existing project; reuse active workflow | Continue existing analysis; do not duplicate | Open existing queue item |
| Duplicate one-action click | Active `workflows` row for project | 409 | None | Wait |
| App closed during analysis | Startup requeues `RUNNING` (`local_queue.py:85-89`) | Workflow still `processing` | Reconciler sees job requeued/succeeded | None |
| Analysis fails | `jobs.status=failed`, `job.error` | Workflow `failed` | Retry analysis via `AnalysisService.start` | Retry |
| Analysis succeeds but `after` hook thread dies | `ANALYZE` succeeded + workflow stage `analyzing` + no items | Workflow `processing` | Reconciler performs selection | None (this is the key fix) |
| No candidate Moments / no plans | `candidates` empty or `plans` empty | Workflow `failed` with "no Shorts worth making" | User checks Moments/analysis or changes options | Retry / adjust |
| Copywriting LLM error during selection | `generate`/`make_plan` raises | Workflow/item `failed` with error | Retry selection; existing clips reused; no AI logic change | Retry |
| Render fails | `RENDER` job `failed` | Item `failed` | Retry via `clip.rerender` or workflow retry | Retry |
| App closed during render | Startup requeues `RENDER` | Item stays `processing` | Job resumes; reconciler maps result | None |
| Duplicate render enqueued | Reconciler sees active `RENDER` for clip | Prevented by check | Do not enqueue second | None |
| Export copy fails (`job.result.exported` null) | Reconciler verifies path | Item `failed` "export not written" | Re-render / check disk permissions | Retry |
| Export file deleted after render | `final_fresh` false / path missing | Item `ready` or `failed` | Re-render | Retry |
| Edit after approval | `clip.version != approved_version` or `final_fresh` false | Item `ready`, approval cleared | Re-render if the edit needs it | Review again |
| Publish not connected / expired | `PublishService.publish` raises (`publish.py:484-486`) | Item stays `exported` | Connect YouTube | Connect + Publish |
| Publish upload fails | `publishes.status=failed` | Item stays `exported` with `publish_error` | Existing `retry` endpoint (`publish.py:602+`) | Retry upload |
| Publish cancelled | `publishes.status=cancelled` | Item stays `exported` | Publish again | Publish |
| Publish done but reconciler missed | Poll on tick/startup | Eventually `published` | Reconciliation | None |
| Re-analysis removes a candidate | `delete_except` deletes clip (`repositories.py:411-419`); `clip_id` becomes NULL | Item `failed` "clip no longer exists" | New analysis/workflow | Dismiss/re-run |
| SQLite lock / concurrent writes | `busy_timeout=30000`, `BEGIN IMMEDIATE` (`db.py:20-27`, `:37-48`) | Transition deferred | Retry next tick | None |
| Disk full / permission denied | Render or copy raises | Item/workflow `failed` | Free space / fix permissions | Retry |
| Two app instances on one DB | Not supported by the local queue (single owner assumption, `local_queue.py:86`) | Undefined | Document single-instance requirement; optionally add a lock file | Run one instance |

---

## 12. Stepwise implementation plan

Each step is additive, independently testable and reversible. No step changes AI behavior.

### Step 0 — Baseline and fixtures (½ day)

- Record current behavior for one small VOD: ingest → analyze → Make Shorts (meme + cinematic) → edit → re-render → publish prepare (no upload).
- Capture the current `jobs`, `clips`, `publishes` rows for comparison.
- Add a fake `LLMProvider`/renderer fixture so workflow tests do not call Ollama or FFmpeg. Existing tests are only `test_editor.py` and voice tests; new tests go in `engine/tests/test_workflow.py`. **[V]**

**Done when:** a fixture VOD reproducibly reaches the Shorts tab, and the AI judge is not invoked in tests.

### Step 1 — Schema and domain types (1 day)

- Add `0013_workflow.sql` (tables/indexes above).
- Add `ReviewStatus`, `ReviewItem`, `Workflow` dataclasses.
- Add repository protocols and SQLite implementations.
- No service wiring yet; no API/UI changes.

**Tests:** migration idempotency; insert/update/read; unique clip index; `ON DELETE SET NULL` behavior when a clip is deleted; status filter queries.

### Step 2 — Workflow state machine (1–2 days)

- `WorkflowService.start` (without route): ingest, create workflow, attach/start analysis.
- Reconciler skeleton with injected clock and fake job repository.
- Implement transitions `processing → ready → approved → exported`, `ready → rejected`, `failed → processing`.
- Implement conditional `UPDATE ... WHERE status=?` guards and idempotency.

**Tests:** duplicate start rejects; analysis attach vs skip; one tick selects once; two ticks do not duplicate; approve on stale export stays `approved` and enqueues one render; reject does not delete.

### Step 3 — One-action API (1 day)

- `POST /v1/workflows`, `GET /v1/workflows/{id}`, retry/cancel.
- Feature flag (settings or environment) default **off** for the new endpoint? The endpoint itself is harmless if the UI does not call it. Prefer a `workflows.enabled` flag so rollout is explicit.
- Keep `processPath()` unchanged until Step 7.

**Tests:** API contract; 409 on duplicate; ingest failure returns 4xx with the existing error mapping; workflow row survives a simulated restart.

### Step 4 — Selection and render orchestration (2–3 days)

- Implement `selection="shorts"` by calling the same `generate`/`render` sequence as `ui.py:335-346`.
- Implement `selection="plans"` by calling the same sequence as `automake.py:45-58`.
- Upsert review items and record render job ids.
- Guard render enqueue against active jobs.
- Verify against Step 0 output: same moments, same clips, same files (modulo timestamps/paths).

**Tests:** style/length options; `include_maybe`; taste-rejected moments excluded exactly as manual; plan mode skips already-made plans; selection crash/restart resumes without duplicate clips.

**Critical check:** compare the generated clip list and file bytes/hashes to the manual path for the same inputs. Any difference is a bug in orchestration, not an acceptable "AI improvement".

### Step 5 — Reconciler recovery and publish linkage (2 days)

- Map requeued `ANALYZE`/`RENDER` jobs after restart.
- Verify export path and `final_fresh`; handle missing/stale files.
- Poll `publishes` and set `published` on `done`.
- Invalidate approval on `clip.version` change.
- Add drift handling for deleted clips.

**Tests:** kill the process at each stage (after analyze success, after clip save, after render enqueue, during render) and assert recovery; publish done updates the item; publish failed leaves it exported.

### Step 6 — Review read APIs (1 day)

- `GET /v1/review`, `GET /v1/review/{id}`, counts.
- Include project name, clip snapshot, export freshness, error, publish status, timestamps.
- Pagination and status filter.

**Tests:** central query across two projects; `ready` only includes current files; `processing` includes items without files; orphaned clip rows are `failed`.

### Step 7 — Review Queue UI (2–3 days)

- New nav item and `showReview()` view.
- Read-only list/detail first; verify it reflects manual Make Shorts and existing clips.
- Add Approve/Reject/Retry/Reopen; Open uses the existing editor.
- Add Publish deep link to the existing publish panel.
- Badge counts; polling only while visible.

**Tests:** manual UI pass; approve → exported; reject → hidden from ready; edit → ready again; published → badge/status.

### Step 8 — Enable one-action UI and rollout (1 day)

- Switch the Process button to `/v1/workflows` behind the flag.
- Keep the old ingest→analyze path as fallback.
- Run a full end-to-end VOD with the flag on and off.

**Done when:** a single action produces reviewable Shorts; a crash/restart at any point loses no work; the manual Moments/Make Shorts/editor/publish flows are unchanged.

### Step 9 — Hardening (ongoing)

- Multi-project concurrency: two workflows analyzing/rendering simultaneously; verify worker fairness and DB transitions.
- Long VOD / many styles / low disk.
- Publish quota and disconnected channel.
- Log/telemetry for workflow transitions (structured logs; no AI changes).
- Optional: batch approve/reject, keyboard shortcuts, filters by project/style.

---

## 13. Risks and decisions needed before implementation

### D1 — Default selection mode
- **Option A (recommended):** `shorts` — exactly the manual Make Shorts path, supports styles, lengths and caption bar.
- **Option B:** `plans` — exactly AutoMake, best stories, first variant, one per plan.

Recommend A for Phase 1; expose B as an option.

### D2 — Publish behavior after approval
- **Option A (recommended):** approval → `exported`; publishing remains explicit through the existing publish panel. Zero risk of accidental uploads.
- **Option B:** approve-and-publish in one action. This would need a new orchestration path and careful confirmation/quota UX; defer.

Recommend A. The requirement's "export/publish" is satisfied by an Exported item with a one-click Publish action.

### D3 — Counts/defaults
- Mirror `ShortsRequest` defaults: `top=4`, `styles=["meme","cinematic"]` (`ui.py:73-82`). **[V]**
- If the user expects AutoMake's "top 3", use `selection="plans", count=3` instead. Do not silently change either default.

### D4 — Re-analysis policy
- Recommendation: never auto-re-analyze a project whose latest `ANALYZE` succeeded and whose candidates exist. A new workflow on the same fingerprint attaches to the existing analysis and goes straight to selection. Re-analysis is an explicit user action.
- This differs from today's `AnalysisService.start`, which would enqueue a second analysis after completion (`analyze.py:51-53`); the guard lives in `WorkflowService`, not in `AnalysisService`. **[V]**

### D5 — Rejected item retention
- Recommendation: keep clip and export on disk; status `rejected`; allow reopen. No deletion in Phase 1. This preserves manual editing and avoids destructive automation.

### D6 — Tests and rollout
- Recommendation: build the state machine with fake services first; do not run a real end-to-end until Steps 1–5 pass. Keep the feature flag off until the full manual regression in Step 8.

### Known limitations / assumptions

- **[A]** The user wants the central queue to include items from manual Make Shorts, not only automated workflows. The design supports this via a backfill/upsert path, but Phase 1 should explicitly decide whether existing clips are imported into `review_items` or only new workflow outputs are. Recommendation: backfill once at startup for rendered clips with no review row, so the queue is immediately useful; mark them `ready` (or `exported` if already published).
- **[A]** "Published" means YouTube upload done. Other destinations are not modeled; `publishes.kind` only supports `clip` and `reel` today (`0012_publish.sql:5`). **[V]**
- **[A]** Single-user, single-machine local app. Multi-instance is out of scope (`local_queue.py:86`).
- **[V]** `projects.status` is not a reliable progress source; the workflow must use jobs/candidates.
- **[V]** `GET /v1/projects/{id}/shorts` is not sufficient as the queue source because it hides missing files and only exposes 2-minute job history indirectly.

---

## 14. What will not change

- `pipeline/judge.py`, prompts, model names, frame counts, schema, Ollama concurrency.
- `pipeline/compare.py`, scoring, tiers, `rank`, `beat_plans`, `Plan.score`, thresholds.
- `AnalysisService`/`AnalyzeHandler` stage order and weights.
- `ClipService.generate/make_plan/render/rerender` behavior.
- `RenderHandler` output naming, export copy, `.key`/`.txt` sidecars.
- `PublishService` confirmation, quota, duplicate protection and upload lifecycle.
- Existing Moments tab, Make Shorts button, editor, Shorts tab and publish panel.
- `AutoMakeService` and its settings.

The only new AI-adjacent calls are the existing copywriter calls inside `generate`/`make_plan`, invoked exactly as the manual path already invokes them. No new prompt, model, judging or ranking logic is introduced. **[V]**

---

## 15. Acceptance criteria for Phase 1

1. One action on a local file produces N reviewable Shorts without further clicks.
2. Each Short appears in the central Review Queue with a persisted status from the required set.
3. Closing and reopening SPHURA at any stage (during analysis, selection, render, approval, upload) resumes or correctly fails the item; no duplicate clips or renders.
4. Approving verifies the export is current; editing after approval returns the item to review.
5. Rejecting retains the clip and never publishes it from the queue.
6. Publishing through the existing panel updates the item to Published; upload failure leaves it Exported with an actionable error.
7. The manual Moments/Make Shorts/editor/publish flows behave exactly as before.
8. No AI prompt, model, score, rank or threshold changed.
9. Tests cover the state machine, restart recovery, duplicate suppression and stale-export handling.

---

## Appendix A — Verified reference index

| Claim | Reference |
|---|---|
| Ingest validates and dedupes by fingerprint | `engine/src/sphura/application/ingest.py:101-158` |
| `AnalysisService.start` dedupes only queued/running | `engine/src/sphura/application/analyze.py:48-61` |
| `after` called only on success | `engine/src/sphura/application/analyze.py:164-166` |
| Stage weights | `engine/src/sphura/application/analyze.py:26-32` |
| Ranking entry point | `engine/src/sphura/application/queries.py:101-108` |
| Clip generation and reuse | `engine/src/sphura/application/clips.py:131-255` |
| Plan creation and reuse | `engine/src/sphura/application/clips.py:257-339` |
| Render enqueue (no dedupe) | `engine/src/sphura/application/clips.py:363-380` |
| Render output/export/key/txt | `engine/src/sphura/application/clips.py:1264-1381` |
| Freshness helpers | `engine/src/sphura/application/clips.py:1478-1497` |
| Shorts endpoint hides missing files | `engine/src/sphura/api/ui.py:680-717` |
| Jobs tray 2-minute window | `engine/src/sphura/api/ui.py:947-969` |
| In-memory batches | `engine/src/sphura/api/ui.py:214` |
| AutoMake disabled default / count / thread | `engine/src/sphura/application/automake.py:18`, `:34-43`, `:45-59` |
| Queue startup requeue | `engine/src/sphura/infrastructure/queue/local_queue.py:85-89` |
| Two workers + preview worker | `engine/src/sphura/infrastructure/queue/local_queue.py:91-100` |
| Job statuses/types | `engine/src/sphura/domain/models.py:343-359` |
| Clips schema | `engine/src/sphura/infrastructure/persistence/sqlite/migrations/0003_clips.sql` |
| Jobs schema | `engine/src/sphura/infrastructure/persistence/sqlite/migrations/0001_initial.sql:25-42` |
| Publishes schema/statuses | `engine/src/sphura/infrastructure/persistence/sqlite/migrations/0012_publish.sql` |
| Publish confirmation/duplicate/quota | `engine/src/sphura/application/publish.py:481-505` |
| SQLite WAL/tx | `engine/src/sphura/infrastructure/persistence/sqlite/db.py:20-48` |
| EventBus subscribe | `engine/src/sphura/ports/queue.py:34-41` |
| UI Process path | `engine/src/sphura/web/index.html:893-902` |
| UI auto-make checkbox | `engine/src/sphura/web/index.html:1357` |
| Container lifecycle | `engine/src/sphura/container.py:110-122` |
| Tests present | `engine/tests/test_editor.py`, `test_voice_intel.py`, `test_voice_intel2.py` |

## Appendix B — Files to add/modify (when approved)

**Add**

- `engine/src/sphura/infrastructure/persistence/sqlite/migrations/0013_workflow.sql`
- `engine/src/sphura/infrastructure/persistence/sqlite/reviews.py`
- `engine/src/sphura/application/workflow.py`
- `engine/src/sphura/api/review.py` (or routes in `api/ui.py`)
- `engine/tests/test_workflow.py`

**Modify**

- `engine/src/sphura/domain/models.py` — add enums/dataclasses only.
- `engine/src/sphura/ports/repositories.py` — add protocols.
- `engine/src/sphura/container.py` — construct/start/stop the workflow service; no change to existing handlers.
- `engine/src/sphura/api/app.py` — include the new router (if separate).
- `engine/src/sphura/web/index.html` — Review tab, queue view, one-action flag.
- Possibly `engine/src/sphura/api/schemas.py` — request/response models for workflows/review.

**Not modified**

- `pipeline/judge.py`, `pipeline/compare.py`, `pipeline/planner.py`, `pipeline/candidates.py`, `pipeline/signals.py`, `pipeline/stages.py`
- `application/analyze.py`, `application/clips.py` (unless a tiny read-only helper is unavoidable; prefer no change)
- `application/publish.py`
- `infrastructure/media/ffmpeg/render.py`
- `infrastructure/queue/local_queue.py`
- Existing UI Moments/Shorts/editor behavior
