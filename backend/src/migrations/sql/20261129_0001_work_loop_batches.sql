-- Overnight Workschleife (sequential multi-link batch loop with CPU cooldown & auto-posting)
CREATE TABLE IF NOT EXISTS work_loop_batches (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    team_id VARCHAR(36) REFERENCES teams(id) ON DELETE CASCADE,
    name VARCHAR(200) NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'running',
    cooldown_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    cooldown_seconds INTEGER NOT NULL DEFAULT 300,
    next_item_not_before TIMESTAMP WITH TIME ZONE,
    clip_length VARCHAR(24) NOT NULL DEFAULT 'auto',
    caption_template VARCHAR(64) NOT NULL DEFAULT 'default',
    output_format VARCHAR(24) NOT NULL DEFAULT 'vertical',
    processing_mode VARCHAR(24) NOT NULL DEFAULT 'fast',
    add_subtitles BOOLEAN NOT NULL DEFAULT TRUE,
    source_watermark BOOLEAN NOT NULL DEFAULT TRUE,
    publish_mode VARCHAR(24) NOT NULL DEFAULT 'off',
    schedule_interval_minutes INTEGER NOT NULL DEFAULT 120,
    initial_delay_minutes INTEGER NOT NULL DEFAULT 0,
    max_clips_to_publish INTEGER NOT NULL DEFAULT 3,
    target_account_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    webhook_url TEXT,
    total_items INTEGER NOT NULL DEFAULT 0,
    completed_items INTEGER NOT NULL DEFAULT 0,
    failed_items INTEGER NOT NULL DEFAULT 0,
    total_clips_created INTEGER NOT NULL DEFAULT 0,
    total_posts_created INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    started_at TIMESTAMP WITH TIME ZONE,
    finished_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_work_loop_batches_user_id ON work_loop_batches (user_id);
CREATE INDEX IF NOT EXISTS idx_work_loop_batches_status ON work_loop_batches (status);

CREATE TABLE IF NOT EXISTS work_loop_items (
    id VARCHAR(36) PRIMARY KEY,
    batch_id VARCHAR(36) NOT NULL REFERENCES work_loop_batches(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    source_url TEXT NOT NULL,
    title VARCHAR(500),
    status VARCHAR(24) NOT NULL DEFAULT 'pending',
    task_id VARCHAR(36) REFERENCES tasks(id) ON DELETE SET NULL,
    clips_created INTEGER NOT NULL DEFAULT 0,
    posts_created INTEGER NOT NULL DEFAULT 0,
    post_action_done BOOLEAN NOT NULL DEFAULT FALSE,
    error_message TEXT,
    started_at TIMESTAMP WITH TIME ZONE,
    finished_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_work_loop_items_batch_pos ON work_loop_items (batch_id, position);
CREATE INDEX IF NOT EXISTS idx_work_loop_items_task_id ON work_loop_items (task_id);
