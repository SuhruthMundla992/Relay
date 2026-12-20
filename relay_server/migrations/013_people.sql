-- 013: owner controls. A member can be removed (their past work keeps their name), and each laptop
-- has a name and the last time it connected, so people can tell their laptops apart and revoke one.
-- New columns only: row-level security (012) already covers these tables.
BEGIN;
SET LOCAL search_path TO relay;

ALTER TABLE members ADD COLUMN removed_at timestamptz;  -- set when removed or when they left
ALTER TABLE devices ADD COLUMN name text CHECK (char_length(name) <= 60);  -- the computer's name
ALTER TABLE devices ADD COLUMN last_seen timestamptz;  -- the last time it connected for live updates

COMMIT;
