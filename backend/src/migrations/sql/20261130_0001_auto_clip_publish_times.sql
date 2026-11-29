-- Fixed wall-clock posting times per workflow (["19:00", "20:00"]). Empty means
-- "use the interval above"; a non-empty list makes the workflow post its clips
-- at those times in check_timezone's timezone instead.
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS publish_times JSONB NOT NULL DEFAULT '[]'::jsonb;
