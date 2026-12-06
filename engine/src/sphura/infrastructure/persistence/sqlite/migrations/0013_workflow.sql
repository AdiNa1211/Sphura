-- One automated import -> analysis -> Shorts run. The row is the durable source of truth
-- for resume-after-restart and duplicate-run prevention. To roll back manually:
--   DROP TABLE review_items; DROP TABLE workflows;
CREATE TABLE workflows (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_path     TEXT NOT NULL,
    status          TEXT NOT NULL,              -- processing | review | failed | cancelled
    stage           TEXT NOT NULL DEFAULT '',   -- ingesting | analyzing | selecting | rendering | review | failed
    selection       TEXT NOT NULL,              -- shorts (Make Shorts) | plans (AutoMake style)
    options         TEXT NOT NULL DEFAULT '{}', -- top, styles, lengths, game, count ...
    analyze_job_id  TEXT,
    error           TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    finished_at     TEXT
);
CREATE INDEX idx_workflows_project ON workflows(project_id, created_at);
CREATE INDEX idx_workflows_status ON workflows(status, created_at);
-- Only one run may drive a project at a time. A crash leaves a processing row, which the
-- service resolves on startup before accepting new work; this index closes the race.
CREATE UNIQUE INDEX idx_workflows_active ON workflows(project_id) WHERE status = 'processing';

-- One Review Queue row per clip. clip_id is nullable on purpose: a re-analysis may remove
-- the source candidate and SqliteClipRepository.delete_except then hard-deletes the clip.
-- The queue keeps the history and marks the item failed instead of silently losing it.
CREATE TABLE review_items (
    id               TEXT PRIMARY KEY,
    workflow_id      TEXT REFERENCES workflows(id) ON DELETE SET NULL,
    project_id       TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    clip_id          TEXT REFERENCES clips(id) ON DELETE SET NULL,
    candidate_id     TEXT,
    title            TEXT NOT NULL DEFAULT '',
    style            TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL,             -- processing | ready | approved | rejected | exported | published | failed
    stage            TEXT NOT NULL DEFAULT '',
    render_job_id    TEXT,
    export_path      TEXT,
    publish_id       TEXT,
    clip_version     INTEGER,
    approved_version INTEGER,
    error            TEXT,
    note             TEXT,
    approved_at      TEXT,
    rejected_at      TEXT,
    exported_at      TEXT,
    published_at     TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
-- One queue row per clip across runs; a later workflow reuses/reopens the existing row.
CREATE UNIQUE INDEX idx_review_items_clip ON review_items(clip_id) WHERE clip_id IS NOT NULL;
CREATE INDEX idx_review_items_status ON review_items(status, created_at);
CREATE INDEX idx_review_items_project ON review_items(project_id, created_at);
