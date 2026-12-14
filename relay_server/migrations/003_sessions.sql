-- Agent sessions: who is working in a project right now. See 003_sessions.md.
-- Run it once, after 002. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- One row per agent launch. relay mcp starts it, heartbeats it, and ends it.
-- Every time here comes from the database's clock (now()), never from a laptop's.
CREATE TABLE sessions (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    member_id  uuid NOT NULL,                      -- whose agent it is
    agent      text NOT NULL CHECK (char_length(agent) BETWEEN 1 AND 50),  -- "Claude Code"
    doing      text NOT NULL DEFAULT '' CHECK (char_length(doing) <= 200),  -- "fixing the login bug"
    started_at timestamptz NOT NULL DEFAULT now(),
    last_seen  timestamptz NOT NULL DEFAULT now(),  -- the latest heartbeat
    ended_at   timestamptz,                         -- empty while it's running (or if it crashed)
    FOREIGN KEY (project_id, member_id) REFERENCES members (project_id, id) ON DELETE CASCADE,
    CHECK (last_seen >= started_at),
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);
-- The board only reads sessions that haven't ended.
CREATE INDEX ON sessions (project_id, last_seen) WHERE ended_at IS NULL;

COMMIT;
