-- Briefings: what each agent session has already been shown. See 010_briefings.md.
-- Run it once, after 009. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- One row per thing a session was shown in a briefing, a claim's answer or an edit note,
-- so nothing is shown to the same agent twice. `item` names the thing and its version
-- ("note:<id>:<updated time>"), so a note that changes counts as new again.
CREATE TABLE briefing_seen (
    session_id uuid NOT NULL REFERENCES sessions ON DELETE CASCADE,
    item       text NOT NULL CHECK (char_length(item) BETWEEN 1 AND 200),
    seen_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, item)
);

COMMIT;
