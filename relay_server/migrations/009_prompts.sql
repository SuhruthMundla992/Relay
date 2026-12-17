-- Prompts: every prompt a person sends their agent, and what it led to. See 009_prompts.md.
-- Run it once, after 008. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- Each person chooses, per project, whether their prompts' text is shared. Off: the prompt
-- is still recorded (when, which session, what it changed), but without its text.
ALTER TABLE members ADD COLUMN share_prompts boolean NOT NULL DEFAULT true;

CREATE TABLE prompts (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id    uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    client_id     uuid NOT NULL,             -- made on the laptop: a resent prompt is stored once
    member_id     uuid NOT NULL,             -- who wrote it
    session_id    uuid,                      -- the agent session it went to
    -- How the session was found: the hook knew it (matched), the server worked it out from the
    -- person and agent (guessed), or it couldn't tell, so there's none rather than a wrong one.
    session_match text NOT NULL CHECK (session_match IN ('matched', 'guessed', 'none')),
    agent         text NOT NULL CHECK (char_length(agent) BETWEEN 1 AND 50),  -- "Cursor"
    text          text CHECK (char_length(text) BETWEEN 1 AND 4000),  -- secrets removed; empty if not shared
    sent_at       timestamptz NOT NULL,      -- when the person sent it (the laptop's clock: for showing only)
    finished_at   timestamptz,               -- when the end of the agent's turn arrived (the server's clock)
    changed_files boolean NOT NULL DEFAULT false,  -- did it lead to any change?
    created_at    timestamptz NOT NULL DEFAULT now(),  -- when it arrived: "during the turn" starts here
    UNIQUE (project_id, client_id),
    UNIQUE (project_id, id),
    FOREIGN KEY (project_id, member_id) REFERENCES members (project_id, id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, session_id) REFERENCES sessions (project_id, id),  -- a session of the SAME project
    CHECK ((session_match = 'none') = (session_id IS NULL)),
    CHECK (finished_at IS NULL OR finished_at >= created_at)
);
-- "This person's prompts around this time" (linking changes) and "the project's recent prompts".
CREATE INDEX ON prompts (project_id, member_id, sent_at);
CREATE INDEX ON prompts (project_id, sent_at);

-- What each prompt led to. Exactly one target per row.
CREATE TABLE prompt_links (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL,
    prompt_id  uuid NOT NULL,
    kind       text NOT NULL CHECK (kind IN (
                   'edited',    -- the agent edited this file (to_file), seen by the agent's hook
                   'changed',   -- this synced change (to_version) came from it
                   'task',      -- it worked on this task (to_note)
                   'posted')),  -- this note was posted during it (to_note)
    to_file    text CHECK (char_length(to_file) BETWEEN 1 AND 1024),
    to_version integer,
    to_note    uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (project_id, prompt_id) REFERENCES prompts (project_id, id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, to_version) REFERENCES changes (project_id, version) ON DELETE CASCADE,
    FOREIGN KEY (project_id, to_note) REFERENCES notes (project_id, id) ON DELETE CASCADE,
    CHECK ((kind = 'edited') = (to_file IS NOT NULL)),
    CHECK ((kind = 'changed') = (to_version IS NOT NULL)),
    CHECK ((kind IN ('task', 'posted')) = (to_note IS NOT NULL))
);
CREATE UNIQUE INDEX ON prompt_links (prompt_id, kind, to_file) WHERE to_file IS NOT NULL;
CREATE UNIQUE INDEX ON prompt_links (prompt_id, to_version) WHERE to_version IS NOT NULL;
CREATE UNIQUE INDEX ON prompt_links (prompt_id, kind, to_note) WHERE to_note IS NOT NULL;
-- "Which prompt caused this change?" and "what came from this note?", for the graph.
CREATE INDEX ON prompt_links (project_id, to_version) WHERE to_version IS NOT NULL;
CREATE INDEX ON prompt_links (to_note) WHERE to_note IS NOT NULL;

COMMIT;
