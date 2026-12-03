-- Workschleife: optional scheduled start and configurable parallel renders.
ALTER TABLE work_loop_batches
    ADD COLUMN IF NOT EXISTS scheduled_start_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE work_loop_batches
    ADD COLUMN IF NOT EXISTS max_parallel INTEGER NOT NULL DEFAULT 1;
