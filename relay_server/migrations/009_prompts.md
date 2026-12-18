# 009_prompts.sql

**Status:** Written and tested (Dec 17, 2026). Run it on Supabase after `008_fact_sources.sql`.

## What it adds
1. **`members.share_prompts`** (on by default): each person chooses, per project, whether their prompts' text is shared. Off: the prompt is still recorded (when, which session, what it changed), without its text.
2. **`prompts`:** one row per prompt a person sends their agent: who, which session, which agent, the text (secrets removed on the laptop, at most 4000 characters), when it was sent, when the turn ended, and whether it changed any file. `client_id` is made on the laptop, so a prompt resent after being offline is stored once.
3. **`prompt_links`:** what each prompt led to: files the agent edited (`edited`), synced changes (`changed`), tasks it worked on (`task`) and notes posted during it (`posted`).

## How a prompt's session is found
`session_match` says how sure we are:
- **matched:** the hook knew the session (from the note `relay mcp` leaves on the laptop);
- **guessed:** the hook didn't know, and the person has exactly one online session of that agent;
- **none:** no online session, or two or more of the same agent. No link beats a wrong one; the prompt is still kept.

A database check makes sure `none` always means no session, and the others always have one.

## Times
"During the turn" uses the server's clock only: from when the prompt arrived (`created_at`) to when the end of the turn arrived (`finished_at`), plus 30 seconds for the laptop's sync to catch up. The laptop's `sent_at` is for showing; laptop clocks drift.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. It only adds things, so it can't fail on existing rows. The tests run it on a throwaway schema, after 001 to 008.
