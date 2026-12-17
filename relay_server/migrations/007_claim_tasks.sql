-- Every claim belongs to a task, and a task's plan keeps its history. See 007_claim_tasks.md.
-- Run it once, after 006. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- The task a claim is for. The claim's plan is the task's text, read live, so updating the
-- task's plan updates what everyone sees on the board.
ALTER TABLE claims ADD COLUMN task_id uuid;
ALTER TABLE claims ADD FOREIGN KEY (project_id, task_id) REFERENCES notes (project_id, id) ON DELETE CASCADE;
-- New claims must name a task. NOT VALID: claims made before 007 (with only a plan) are left alone.
ALTER TABLE claims ADD CONSTRAINT claims_need_a_task CHECK (task_id IS NOT NULL) NOT VALID;
-- The plan now lives in the task, so a claim's own copy is no longer required.
ALTER TABLE claims ALTER COLUMN intent DROP NOT NULL;
CREATE INDEX ON claims (task_id) WHERE released_at IS NULL;

-- Each time a task's plan changes, the old version is kept here (nothing is lost).
CREATE TABLE note_edits (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id  uuid NOT NULL,
    note_id     uuid NOT NULL,
    old_body    text NOT NULL CHECK (char_length(old_body) <= 2000),
    edited_by   uuid NOT NULL,              -- the member whose agent changed it
    agent       text NOT NULL,
    edited_at   timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (project_id, note_id) REFERENCES notes (project_id, id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, edited_by) REFERENCES members (project_id, id)
);
CREATE INDEX ON note_edits (note_id, edited_at);

COMMIT;
