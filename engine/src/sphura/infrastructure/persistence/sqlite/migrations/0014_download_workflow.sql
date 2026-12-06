-- A YouTube download started from Import VOD can ask for the one-action Shorts
-- workflow once the file lands. The intent is persisted so a restart or resume does
-- not lose it; it is cleared as soon as the workflow is handed off.
-- To roll back manually (SQLite 3.35+):
--   ALTER TABLE downloads DROP COLUMN workflow;
ALTER TABLE downloads ADD COLUMN workflow INTEGER NOT NULL DEFAULT 0;
