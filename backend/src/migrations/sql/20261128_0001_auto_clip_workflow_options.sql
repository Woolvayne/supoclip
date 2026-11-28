-- Extend auto_clip_workflows with rich channel preview metadata, automatic
-- post-render scheduling/publishing options, clip style settings, and a
-- zero-setup webhook alternative (Discord / n8n / Make / custom URL).
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS channel_handle VARCHAR(120);
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS channel_avatar_url TEXT;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS subscriber_text VARCHAR(120);
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS publish_mode VARCHAR(24) NOT NULL DEFAULT 'off';
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS schedule_interval_minutes INTEGER NOT NULL DEFAULT 120;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS initial_delay_minutes INTEGER NOT NULL DEFAULT 0;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS max_clips_to_publish INTEGER NOT NULL DEFAULT 3;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS target_account_ids JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS clip_length VARCHAR(24) NOT NULL DEFAULT 'auto';
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS caption_template VARCHAR(64) NOT NULL DEFAULT 'default';
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS add_subtitles BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS source_watermark BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE auto_clip_workflows ADD COLUMN IF NOT EXISTS webhook_url TEXT;
