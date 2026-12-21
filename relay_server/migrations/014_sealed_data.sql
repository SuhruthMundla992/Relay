-- 014: files and prompts are sealed (encrypted) by the server before they're saved. See 014_sealed_data.md.
-- Run it once, after 013. It all happens, or none of it does. It seals nothing itself (the database never
-- has the key): the server does that the next time it starts.
BEGIN;
SET LOCAL search_path TO relay;

-- Which key sealed the content; empty: saved as it is, from before (or a test server without a key).
ALTER TABLE blobs ADD COLUMN key_id text CHECK (key_id ~ '^[0-9a-f]{8}$');
-- `size` stays the file's real size. Sealed content is a little longer, so 001's rule holds only unsealed.
DO $$
DECLARE
    c record;
BEGIN
    FOR c IN SELECT conname FROM pg_constraint
             WHERE conrelid = format('%I.blobs', current_schema())::regclass AND contype = 'c'
               AND pg_get_constraintdef(oid) LIKE '%octet_length(content)%' LOOP
        EXECUTE format('ALTER TABLE blobs DROP CONSTRAINT %I', c.conname);
    END LOOP;
END $$;
ALTER TABLE blobs ADD CONSTRAINT blobs_size_is_real
    CHECK (size >= 0 AND (key_id IS NOT NULL OR size = octet_length(content)));

-- A shared prompt's text is in one of these: `text` (as it is) or `sealed_text`. Neither: not shared.
ALTER TABLE prompts ADD COLUMN sealed_text bytea;
ALTER TABLE prompts ADD COLUMN key_id text CHECK (key_id ~ '^[0-9a-f]{8}$');
ALTER TABLE prompts ADD CONSTRAINT prompts_text_once
    CHECK (num_nonnulls(text, sealed_text) <= 1 AND (sealed_text IS NULL) = (key_id IS NULL));

-- A conflict kept the clashing lines as plain text, and nothing ever read them: both whole files are in blobs.
UPDATE conflicts SET regions = '[]'::jsonb;

COMMIT;
