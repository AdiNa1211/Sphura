-- Indexes for lists that grow over time: Shorts by moment, the jobs tray (recently
-- finished jobs), and the download and publishing histories sorted by date.
CREATE INDEX IF NOT EXISTS idx_clips_candidate ON clips(candidate_id);
CREATE INDEX IF NOT EXISTS idx_jobs_finished ON jobs(finished_at);
CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at);
CREATE INDEX IF NOT EXISTS idx_publishes_created ON publishes(created_at);
