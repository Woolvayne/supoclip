-- Scheduled clock-time channel checks (e.g. check all channels at 21:00 local time
-- and process queued videos strictly one after another).
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS check_mode VARCHAR(24) NOT NULL DEFAULT 'continuous';
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS check_times JSONB NOT NULL DEFAULT '["21:00"]'::jsonb;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS check_timezone VARCHAR(64) NOT NULL DEFAULT 'Europe/Berlin';
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS last_window_slot VARCHAR(80);
