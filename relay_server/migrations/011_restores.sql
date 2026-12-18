-- File history and restores: prompt numbers, restore requests and their approvals. See 011_restores.md.
-- Run it once, after 010. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- Prompts get a number in their project ("prompt #52"), so people and agents can name one:
-- "undo prompt #52", "the project before prompt #52". Existing prompts are numbered in the order they arrived.
ALTER TABLE prompts ADD COLUMN number integer;
UPDATE prompts p SET number = r.n
FROM (SELECT id, row_number() OVER (PARTITION BY project_id ORDER BY created_at, id) AS n FROM prompts) r
WHERE r.id = p.id;
ALTER TABLE prompts ALTER COLUMN number SET NOT NULL;
ALTER TABLE prompts ADD CONSTRAINT prompts_number_positive CHECK (number >= 1);
CREATE UNIQUE INDEX ON prompts (project_id, number);


-- Who must approve a restore that undoes someone else's work. A project setting, like decision_mode.
ALTER TABLE projects ADD COLUMN restore_approval text NOT NULL DEFAULT 'everyone'
    CHECK (restore_approval IN ('everyone', 'affected', 'owner'));


-- A request to put files back as they were at an earlier moment. Nothing changes until it's approved;
-- then the old content is published as new versions (history is never rewritten).
CREATE TABLE restores (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id    uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    number        integer NOT NULL CHECK (number >= 1),        -- "restore #3"
    requested_by  uuid NOT NULL,                                -- the person (their agent asks for them)
    session_id    uuid,                                         -- the agent session that asked, if one did
    scope         text NOT NULL CHECK (scope IN ('files', 'prompt', 'task', 'project')),
    moment        text NOT NULL CHECK (char_length(moment) BETWEEN 1 AND 200),  -- "before task #14", for people
    at_version    integer NOT NULL CHECK (at_version >= 0),    -- the project version that moment means
    reason        text CHECK (char_length(reason) <= 500),
    delete_new    boolean NOT NULL DEFAULT false,               -- files made since: deleted (true) or kept
    approval      text NOT NULL CHECK (approval IN ('everyone', 'affected', 'owner', 'none')),  -- the rule when asked
    status        text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'applied', 'declined', 'cancelled')),
    status_reason text CHECK (char_length(status_reason) <= 500),  -- why it was declined or cancelled
    first_version integer,                                       -- the new versions it became
    last_version  integer,
    created_at    timestamptz NOT NULL DEFAULT now(),
    decided_at    timestamptz,
    UNIQUE (project_id, number),
    UNIQUE (project_id, id),
    FOREIGN KEY (project_id, requested_by) REFERENCES members (project_id, id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, session_id) REFERENCES sessions (project_id, id),
    CHECK ((status = 'waiting') = (decided_at IS NULL)),
    CHECK ((status = 'applied') = (first_version IS NOT NULL AND last_version >= first_version))
);
CREATE INDEX ON restores (project_id, status);

-- What a restore does to each file. Files it leaves exactly as they are aren't listed.
CREATE TABLE restore_files (
    restore_id   uuid NOT NULL REFERENCES restores ON DELETE CASCADE,
    path         text NOT NULL CHECK (char_length(path) BETWEEN 1 AND 1024),
    action       text NOT NULL CHECK (action IN (
                     'restore',         -- put back the content it had then (or delete it, if it didn't exist then)
                     'keep_new',        -- made since that moment, and kept (the default)
                     'skip_claimed',    -- someone else's agent holds it: left alone
                     'skip_conflict')), -- an open conflict: left alone
    to_hash      text,                  -- the content it goes back to; empty: no file then (so it's deleted)
    to_version   integer,               -- the version that content is from; empty: no file then
    live_version integer,               -- its newest change when asked: if it changes before applying, cancelled
    undoes       uuid[] NOT NULL DEFAULT '{}',  -- the members whose later changes to it would be undone
    note         text CHECK (char_length(note) <= 300),  -- "held by Sam's Claude Code for #14"
    PRIMARY KEY (restore_id, path)
);

-- Whose OK a restore needs, and their answers.
CREATE TABLE restore_votes (
    restore_id  uuid NOT NULL REFERENCES restores ON DELETE CASCADE,
    member_id   uuid NOT NULL REFERENCES members ON DELETE CASCADE,
    approve     boolean,                 -- empty: hasn't answered yet
    for_others  boolean NOT NULL DEFAULT false,  -- the owner approved for everyone still waiting
    answered_at timestamptz,
    PRIMARY KEY (restore_id, member_id),
    CHECK ((approve IS NULL) = (answered_at IS NULL))
);

COMMIT;
