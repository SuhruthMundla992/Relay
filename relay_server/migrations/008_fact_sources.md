# 008_fact_sources.sql

**Status:** Written and tested (Dec 16, 2026). Run it on Supabase after `007_claim_tasks.sql`.

## What it adds
1. **`notes.source`:** how we know it. Required for **facts** (at least 10 characters, `facts_need_a_source`); any other note may give one.
2. **`notes.confirmed_by`, `confirmed_at`, `confirm_note`:** a different person's agent checked the source and it holds. Only facts can be confirmed, never by their author.

## Why
Agents act on facts without asking, so a wrong fact spreads quietly. Flags only help after someone notices. So a fact must be checkable (a source), starts **unconfirmed**, and agents check unconfirmed facts against their source before relying on them: if it holds they confirm it, if not they flag it. "Confirmed by Sam's agent" is a label, not a score (see `plan/shared_context.md`, "Facts are checked, not trusted").

Later (step 4): when a confirmed fact's source file changes, it shows "may be outdated" again.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. `NOT VALID` means facts posted before 008 (with no source) aren't checked, so it can't fail on old rows. The tests run it on a throwaway schema, after 001 to 007.
