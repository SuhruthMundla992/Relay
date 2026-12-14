-- Accounts (Google sign-in through Supabase) and asking to join. See 002_accounts.md.
-- Run it once, after 001. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- One row per person who signed in. auth_id is Supabase's id for them.
CREATE TABLE accounts (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    auth_id    text NOT NULL UNIQUE,
    email      text NOT NULL,
    name       text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- One row per signed-in computer. Only the token's hash is kept, never the token.
CREATE TABLE account_tokens (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL REFERENCES accounts ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON account_tokens (account_id);

-- Who owns a project, and which account each member is. Empty for projects made with plain codes.
ALTER TABLE projects ADD COLUMN owner uuid REFERENCES accounts ON DELETE SET NULL;
ALTER TABLE members ADD COLUMN account_id uuid REFERENCES accounts ON DELETE SET NULL;
CREATE UNIQUE INDEX ON members (project_id, account_id) WHERE account_id IS NOT NULL;  -- one member per account

-- "Let me in": made by a join code, decided by the owner.
CREATE TABLE join_requests (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id  uuid NOT NULL REFERENCES projects ON DELETE CASCADE,
    account_id  uuid NOT NULL REFERENCES accounts ON DELETE CASCADE,
    name        text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 50),
    status      text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'approved', 'declined')),
    member_id   uuid,                              -- the member made when approved
    created_at  timestamptz NOT NULL DEFAULT now(),
    decided_at  timestamptz,
    FOREIGN KEY (project_id, member_id) REFERENCES members (project_id, id),
    CHECK ((status = 'approved') = (member_id IS NOT NULL)),
    CHECK ((status = 'waiting') = (decided_at IS NULL))
);
-- At most one waiting request per account per project.
CREATE UNIQUE INDEX ON join_requests (project_id, account_id) WHERE status = 'waiting';

COMMIT;
