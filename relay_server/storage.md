# storage.py

**Status:** MVP.

## What it is
Saves and loads file contents. Contents go in **object storage** (cheap cloud storage for files, each called an "object" or "blob"), here Supabase Storage. Each blob is saved under its **content hash** (a fingerprint of its bytes), not under its filename.

## Why store by hash
- **Dedup** (deduplication): the same content is stored once, however many projects or versions contain it.
- **Immutable** (never changed after it's written): a new version of a file is a new hash, so old versions stay intact and history comes for free.
- Postgres (`file_versions`) records "at version 17, `app.py` is hash `ab12…`".

## What will go in it
- `put(content: bytes) -> hash`, skipping the upload if that hash already exists.
- `get(hash) -> bytes`
- Quota checks: a per-account storage cap and a per-file size cap.

## Think about before coding
- For the MVP you could store blobs on local disk (or in Postgres) and swap in Supabase Storage later. Keep the interface (`put`, `get`) the same so nothing else has to change.
