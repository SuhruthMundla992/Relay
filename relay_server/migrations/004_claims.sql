-- Claims: "my agent is working on this file". See 004_claims.md.
-- Run it once, after 003. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- Lets a claim require a session of the SAME project.
ALTER TABLE sessions ADD UNIQUE (project_id, id);

-- One row per file (or "project:structure") a session claimed.
-- Nothing here says "expired": a claim counts only while its session is online and it was
-- used recently. claims.py works that out when it reads, like the board does for sessions.
CREATE TABLE claims (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id  uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    session_id  uuid NOT NULL,
    target      text NOT NULL CHECK (char_length(target) BETWEEN 1 AND 1024),  -- "src/auth.py"
    intent      text NOT NULL CHECK (char_length(intent) BETWEEN 20 AND 500),  -- the agent's plan: required
    claimed_at  timestamptz NOT NULL DEFAULT now(),
    renewed_at  timestamptz NOT NULL DEFAULT now(),  -- claimed again: the 20 idle minutes start over
    released_at timestamptz,                         -- given back (or its session ended)
    FOREIGN KEY (project_id, session_id) REFERENCES sessions (project_id, id) ON DELETE CASCADE,
    CHECK (renewed_at >= claimed_at),
    CHECK (released_at IS NULL OR released_at >= claimed_at)
);
-- "Who holds this file?" and "what does this session hold?", over claims not yet given back.
CREATE INDEX ON claims (project_id, target) WHERE released_at IS NULL;
CREATE INDEX ON claims (session_id) WHERE released_at IS NULL;

COMMIT;
