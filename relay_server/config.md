# config.py

**Status:** MVP.

## What it is
Loads the server's settings from **environment variables** (named values set outside the code, like `DATABASE_URL=...`, so secrets never get written into source files). Locally they come from a `.env` file; see `.env.example` at the repo root.

## What will go in it
A `Settings` class built with `pydantic-settings` (which reads environment variables into a typed, checked Python object):
- `supabase_url`, `supabase_anon_key`, `supabase_service_role_key`
- `database_url`
- Limits: `max_file_bytes`, `storage_quota_bytes`, `claim_ttl_seconds` (300, i.e. 5 minutes)
- `dev_mode`: when true, throwaway project codes work without logging in (Phase 1).

## Think about before coding
- `dev_mode` lets you build and test sync in Week 1 before accounts exist in Week 2. Make sure it can't be left on by accident once the server has a public URL.
