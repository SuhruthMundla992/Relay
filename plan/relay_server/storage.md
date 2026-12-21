# storage.py

**Status:** MVP.

## What it is
Saves and loads file contents. Contents go in **object storage** (cheap cloud storage for files, each called an "object" or "blob"), here Supabase Storage. Each blob is saved under its **content hash** (a fingerprint of its bytes), not under its filename.

## Why store by hash
- **Dedup** (deduplication): within a project, the same content is stored once, however many versions or paths contain it (e.g. reverting a file reuses its old blob).
- **Immutable** (never changed after it's written): a new version of a file is a new hash, so old versions stay intact and history comes for free.
- The `changes` table records "at version 17, `app.py` is hash `ab12…`".

## What will go in it
- `put(project_id, content: bytes) -> hash`, skipping the write if this project already has that hash.
- `get(project_id, hash) -> bytes`
- Quota checks: a per-account storage cap and a hard per-file maximum (the storage plan's limit; 50 MB for the MVP). Files between 10 MB and the maximum are allowed once the project said "Sync it" (see `plan/relay_core/ignore.md`).
- Shared `.env` files are **not** stored here. They're kept encrypted in their own table (see `plan/relay_cli/env_share.md`).

## Decided for the MVP: blobs in a Postgres table
```
blobs(project_id uuid -> projects ON DELETE CASCADE, hash text, content bytea, size int,
      PRIMARY KEY (project_id, hash))

put(tx, project_id, content) -> hash:
    INSERT INTO blobs VALUES (project_id, hash, content, len) ON CONFLICT (project_id, hash) DO NOTHING
get(conn, project_id, hash) -> bytes:
    SELECT content FROM blobs WHERE project_id = $1 AND hash = $2
```
- **Why a table, for now:** the blob is written **in the same transaction** as its change, so a change can never point at bytes that were never saved. One service (the database) instead of two.
- **The cost:** Supabase's free database is 500 MB. Plenty for code (a weekend of edits is tens of MB); large images, video and datasets would eat it. The 50 MB per-file cap still applies.
- **Later:** move blobs to Supabase Storage (1 GB free, made for files) behind the same `put` / `get`, so nothing else changes.

## Decided: blobs are separate per project
The key is `(project_id, hash)`, not just `hash`. Identical content in two projects is stored twice.
- **Why:** every lookup includes the project id, so one project can never read another's files by hash. There's no "this hash already exists somewhere" signal that could reveal what other projects contain. Deleting a project deletes its blobs (cascade), with no reference counting.
- **The cost:** a few duplicate KB for boilerplate (`LICENSE`, `.gitignore`). Real code differs by at least a byte, so it never matched anyway.
- **Later:** if storage ever costs money at scale, cross-project dedupe can be added behind `put` / `get`.

## Think about before coding
- For the MVP you could store blobs on local disk (or in Postgres) and swap in Supabase Storage later. Keep the interface (`put`, `get`) the same so nothing else has to change.

**Sealed (Dec 21, 2026):** contents are encrypted before they are saved, and opened when read (`vault.py`). The hash and `size` are still those of the real file.
