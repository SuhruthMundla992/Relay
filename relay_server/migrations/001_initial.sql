-- Creates the tables Relay needs to sync. See 001_initial.md.
-- Run it once. It all happens, or none of it does.

BEGIN;

CREATE SCHEMA relay;
REVOKE ALL ON SCHEMA relay FROM PUBLIC;
SET LOCAL search_path TO relay;  -- every table below goes in this folder


-- One row per project. sync.py locks this row while it publishes.
CREATE TABLE projects (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
    code            text NOT NULL UNIQUE CHECK (code ~ '^[A-HJ-NP-Z2-9]{6}$'),
    current_version integer NOT NULL DEFAULT 0 CHECK (current_version >= 0),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- One row per person per project.
CREATE TABLE members (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    name       text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 50),
    joined_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, id)  -- lets other tables require a member of the SAME project
);

-- One row per laptop. Only the token's hash is kept, never the token.
CREATE TABLE devices (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    member_id  uuid NOT NULL REFERENCES members ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON devices (member_id);

-- File contents, separate per project.
CREATE TABLE blobs (
    project_id uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    hash       text NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    content    bytea NOT NULL,
    size       integer NOT NULL CHECK (size = octet_length(content)),
    PRIMARY KEY (project_id, hash)
);

-- The history: one row per published change. The key makes two version 18s impossible.
CREATE TABLE changes (
    project_id uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    version    integer NOT NULL CHECK (version >= 1),
    path       text NOT NULL,
    kind       text NOT NULL CHECK (kind IN ('write', 'delete')),
    hash       text,  -- empty for a delete
    author     uuid NOT NULL,
    summary    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, version),
    FOREIGN KEY (project_id, hash) REFERENCES blobs (project_id, hash),
    FOREIGN KEY (project_id, author) REFERENCES members (project_id, id),
    CHECK ((kind = 'write') = (hash IS NOT NULL))
);
CREATE INDEX ON changes (project_id, path, version);  -- "newest change to this file"

-- Answers already given, so a retry gets the same one.
CREATE TABLE publish_replies (
    project_id uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    request_id uuid NOT NULL,
    reply      jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, request_id)
);

-- Two people changed the same lines. The live version stays until someone decides.
CREATE TABLE conflicts (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id       uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    path             text NOT NULL,
    status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    live_version     integer NOT NULL,
    live_author      uuid NOT NULL,  -- whose change is live
    held_by          uuid NOT NULL,  -- whose change is waiting
    base_version     integer,        -- what the waiting change started from; empty for a new file
    held_hash        text,           -- the WHOLE waiting file, for "keep mine"; empty if they deleted it
    regions          jsonb NOT NULL,
    choice           text CHECK (choice IN ('mine', 'theirs', 'combined')),
    resolved_by      uuid,
    resolved_version integer,        -- the version the decision became
    created_at       timestamptz NOT NULL DEFAULT now(),
    resolved_at      timestamptz,
    FOREIGN KEY (project_id, live_version) REFERENCES changes (project_id, version),
    FOREIGN KEY (project_id, live_author) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, held_by) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, held_hash) REFERENCES blobs (project_id, hash),
    FOREIGN KEY (project_id, resolved_by) REFERENCES members (project_id, id),
    FOREIGN KEY (project_id, resolved_version) REFERENCES changes (project_id, version),
    CHECK (num_nonnulls(choice, resolved_by, resolved_version, resolved_at)
           = CASE status WHEN 'open' THEN 0 ELSE 4 END)
);
-- At most one open conflict per file.
CREATE UNIQUE INDEX ON conflicts (project_id, path) WHERE status = 'open';

COMMIT;
