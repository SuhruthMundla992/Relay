-- Shared notes: the blackboard (open work) and the team's memory (what's settled).
-- See 005_notes.md and planning/plan/shared_context.md. Run it once, after 004. All of it, or none.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- How each project settles decisions, and how far back the note list goes by default.
--   free:   agents settle everything
--   mixed:  agents settle small things; a person OKs big ones
--   strict: a person OKs every decision
ALTER TABLE projects
    ADD COLUMN decision_mode text NOT NULL DEFAULT 'mixed' CHECK (decision_mode IN ('free', 'mixed', 'strict')),
    ADD COLUMN history_days  integer NOT NULL DEFAULT 7 CHECK (history_days BETWEEN 1 AND 3650);

-- One row per note. `number` is the short "#12" agents use; it's per project.
CREATE TABLE notes (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id    uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    number        integer NOT NULL CHECK (number >= 1),
    kind          text NOT NULL CHECK (kind IN ('task', 'question', 'idea', 'decision', 'result', 'fact')),
    status        text NOT NULL,
    title         text NOT NULL CHECK (char_length(title) BETWEEN 3 AND 150),
    body          text NOT NULL DEFAULT '' CHECK (char_length(body) <= 2000),
    size          text CHECK (size IN ('small', 'big')),       -- ideas and decisions only
    author        uuid NOT NULL,                               -- the member whose agent wrote it
    agent         text NOT NULL,                               -- "Claude Code"
    session_id    uuid REFERENCES sessions ON DELETE SET NULL,
    to_member     uuid,                                        -- a question aimed at one person
    taken_by      uuid,                                        -- a task: whose agent took it
    answer        text CHECK (char_length(answer) BETWEEN 1 AND 2000),
    answered_by   uuid,
    approved_by   uuid,                                        -- a decision: the person who OKed it
    closed_reason text CHECK (char_length(closed_reason) <= 500),  -- why it was dropped or turned down
    pinned_by     uuid,                                        -- a person pinned it: always shown
    replaced_by   uuid REFERENCES notes ON DELETE SET NULL,    -- a newer note took its place
    hidden_at     timestamptz,                                 -- shown wrong (flags): kept, but not shown
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),          -- last change: what "the last 7 days" means
    UNIQUE (project_id, number),
    UNIQUE (project_id, id),
    FOREIGN KEY (project_id, author) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, to_member) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, taken_by) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, answered_by) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, approved_by) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, pinned_by) REFERENCES members (project_id, id),
    -- Each kind has its own statuses.
    CHECK ((kind = 'task' AND status IN ('open', 'taken', 'done', 'dropped'))
        OR (kind = 'question' AND status IN ('open', 'answered'))
        OR (kind = 'idea' AND status IN ('open', 'agreed', 'rejected'))
        OR (kind = 'decision' AND status IN ('waiting', 'active', 'rejected'))
        OR (kind IN ('result', 'fact') AND status = 'active')),
    CHECK ((size IS NOT NULL) = (kind IN ('idea', 'decision'))),
    CHECK ((answer IS NOT NULL) = (kind = 'question' AND status = 'answered')),
    CHECK (kind = 'question' OR to_member IS NULL),
    CHECK (kind <> 'task' OR status NOT IN ('open', 'taken') OR (status = 'taken') = (taken_by IS NOT NULL)),
    CHECK (updated_at >= created_at)
);
CREATE INDEX ON notes (project_id, kind, status);
CREATE INDEX ON notes (project_id, updated_at);

-- What a note is linked to: a file it's about, or another note.
--   about:     note -> file (or "project:structure")
--   result_of: result -> its task
--   became:    idea -> the decision it became
--   replaces:  newer decision or fact -> the older one
CREATE TABLE note_links (
    project_id uuid NOT NULL,
    note_id    uuid NOT NULL,
    kind       text NOT NULL CHECK (kind IN ('about', 'result_of', 'became', 'replaces')),
    to_file    text CHECK (char_length(to_file) BETWEEN 1 AND 1024),
    to_note    uuid,
    FOREIGN KEY (project_id, note_id) REFERENCES notes (project_id, id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, to_note) REFERENCES notes (project_id, id) ON DELETE CASCADE,
    CHECK ((kind = 'about') = (to_file IS NOT NULL)),
    CHECK ((to_file IS NULL) <> (to_note IS NULL))
);
CREATE UNIQUE INDEX ON note_links (note_id, to_file) WHERE to_file IS NOT NULL;
CREATE UNIQUE INDEX ON note_links (note_id, kind, to_note) WHERE to_note IS NOT NULL;
CREATE INDEX ON note_links (project_id, to_file);
CREATE INDEX ON note_links (to_note);

-- "This note is wrong." Open flags show a warning; settled ones are closed and no longer shown.
CREATE TABLE note_flags (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL,
    note_id    uuid NOT NULL,
    flagged_by uuid NOT NULL,                     -- the member whose agent flagged it
    agent      text NOT NULL,
    reason     text NOT NULL CHECK (char_length(reason) BETWEEN 10 AND 500),
    response   text CHECK (char_length(response) BETWEEN 1 AND 500),  -- the author's side
    status     text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'upheld', 'dismissed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    settled_at timestamptz,
    FOREIGN KEY (project_id, note_id) REFERENCES notes (project_id, id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, flagged_by) REFERENCES members (project_id, id),
    CHECK ((status = 'open') = (settled_at IS NULL))
);
CREATE INDEX ON note_flags (note_id) WHERE status = 'open';

COMMIT;
