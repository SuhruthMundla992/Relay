-- Ideas and decisions must say why. See 006_note_reasons.md.
-- Run it once, after 005. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- An idea is judged by its reason; a decision is followed (and later replaced) by its reason.
-- notes.py checks the tidied length too, so 20 spaces don't count.
ALTER TABLE notes ADD CONSTRAINT notes_need_a_why
    CHECK (kind NOT IN ('idea', 'decision') OR char_length(btrim(body)) >= 20);

COMMIT;
