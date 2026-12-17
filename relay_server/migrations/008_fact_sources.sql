-- Facts are checked, not trusted: every fact has a source, and a teammate can confirm it.
-- See 008_fact_sources.md. Run it once, after 007. It all happens, or none of it does.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- How we know it: a file and function, a test or command output, a person, or docs.
-- Required for facts; any other note may give one too.
ALTER TABLE notes ADD COLUMN source text CHECK (char_length(source) BETWEEN 1 AND 500);
-- NOT VALID: facts posted before 008 (with no source) are left alone; new ones are checked.
ALTER TABLE notes ADD CONSTRAINT facts_need_a_source
    CHECK (kind <> 'fact' OR (source IS NOT NULL AND char_length(btrim(source)) >= 10)) NOT VALID;

-- Confirmed: a different person's agent checked the source and it holds. A label, not a score.
ALTER TABLE notes ADD COLUMN confirmed_by uuid;
ALTER TABLE notes ADD COLUMN confirmed_at timestamptz;
ALTER TABLE notes ADD COLUMN confirm_note text CHECK (char_length(confirm_note) <= 500);  -- what they checked
ALTER TABLE notes ADD FOREIGN KEY (project_id, confirmed_by) REFERENCES members (project_id, id);
ALTER TABLE notes ADD CONSTRAINT confirmed_together CHECK ((confirmed_by IS NULL) = (confirmed_at IS NULL));
ALTER TABLE notes ADD CONSTRAINT only_facts_are_confirmed CHECK (kind = 'fact' OR confirmed_by IS NULL);
-- Nobody confirms their own fact.
ALTER TABLE notes ADD CONSTRAINT not_confirmed_by_its_author CHECK (confirmed_by IS DISTINCT FROM author);

COMMIT;
