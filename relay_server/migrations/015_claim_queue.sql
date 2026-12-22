-- 015: a place in line for a file, and tasks for one person. See planning/plan/relay_server/claims.md.
-- Run it once, after 014. It all happens, or none of it does.
--
-- An agent refused a file waits for it. While it waits, it's in line: when the file is free, it gets it
-- first, and a teammate who asks later is told who is ahead. Its task can't be taken from it meanwhile.
-- (Dec 22 test: an agent waited for polish.js, and a teammate's agent took its task first.)
BEGIN;
SET LOCAL search_path TO relay;

CREATE TABLE claim_queue (
    project_id uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    session_id uuid NOT NULL,
    target     text NOT NULL CHECK (char_length(target) BETWEEN 1 AND 1024),
    task_id    uuid REFERENCES notes ON DELETE CASCADE,  -- what it wants the file for
    queued_at  timestamptz NOT NULL DEFAULT now(),       -- its place in line: asking again keeps it
    PRIMARY KEY (session_id, target),
    FOREIGN KEY (project_id, session_id) REFERENCES sessions (project_id, id) ON DELETE CASCADE
);
-- "Who is waiting for this file?"
CREATE INDEX ON claim_queue (project_id, target);

-- The same rule as every other table (012): only the server's login sees rows.
ALTER TABLE claim_queue ENABLE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'relay_app') THEN
        CREATE POLICY relay_app_all ON claim_queue TO relay_app USING (true) WITH CHECK (true);
    END IF;
END $$;


-- A task can be for one person, like a question (Dec 22 test: an agent couldn't hand work to a teammate).
DO $$
DECLARE
    c record;
BEGIN
    FOR c IN SELECT conname FROM pg_constraint
             WHERE conrelid = format('%I.notes', current_schema())::regclass AND contype = 'c'
               AND pg_get_constraintdef(oid) LIKE '%to_member IS NULL%' LOOP
        EXECUTE format('ALTER TABLE notes DROP CONSTRAINT %I', c.conname);
    END LOOP;
END $$;
ALTER TABLE notes ADD CONSTRAINT notes_aimed_kinds CHECK (kind IN ('question', 'task') OR to_member IS NULL);

COMMIT;
