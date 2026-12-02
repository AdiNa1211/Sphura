-- YouTube publishing: one row per upload SPHURA made or tried. A finished row keeps its
-- YouTube video id; SPHURA never updates or deletes a video on YouTube.
CREATE TABLE publishes (
    id            TEXT PRIMARY KEY,
    kind          TEXT NOT NULL,      -- clip (a Short) | reel (a highlight reel)
    source_id     TEXT NOT NULL,
    file_path     TEXT NOT NULL,
    file_key      TEXT NOT NULL,      -- size and modified time, to spot a changed export
    title         TEXT NOT NULL,
    meta          TEXT NOT NULL,      -- snippet, status, playlist, thumbnail, notify ...
    status        TEXT NOT NULL,      -- queued, uploading, processing, finishing, done, failed, cancelled
    step          TEXT NOT NULL DEFAULT '',
    progress      REAL NOT NULL DEFAULT 0,
    size_bytes    INTEGER NOT NULL DEFAULT 0,
    sent_bytes    INTEGER NOT NULL DEFAULT 0,
    session_uri   TEXT,
    video_id      TEXT,
    channel_id    TEXT NOT NULL DEFAULT '',
    channel_title TEXT NOT NULL DEFAULT '',
    error         TEXT,
    warnings      TEXT NOT NULL DEFAULT '[]',
    stats         TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    published_at  TEXT
);
CREATE INDEX publishes_source ON publishes (kind, source_id);
