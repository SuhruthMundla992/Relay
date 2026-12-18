# 010_briefings.sql

**Status:** Written and tested (Dec 17, 2026). Run it on Supabase after `009_prompts.sql`.

## What it adds
**`briefing_seen`:** one row per thing an agent session has been shown, in a briefing (before a prompt), a claim's answer, or the note on the first edit of a file. `relay_server/briefing.py` skips anything already there, so an agent is never told the same thing twice.

`item` names the thing and its version, e.g. `note:<id>:<when it last changed>`, `claim:<id>:<when its task's plan changed>`, `prompt:<id>`. So a note that changes (a decision approved, a task's plan updated) counts as new again.

## Why
Briefings now carry older context that matters for the agent's files, not only what's new (plan/shared_context.md, "Agents get the team's context without having to ask"). Without a record of what each session has seen, that older context would be repeated on every prompt.

Rows go when their session's project is deleted. A session is never deleted otherwise, so this grows with use; a cleanup of ended sessions' rows can come later.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. It only adds a table. The tests run it on a throwaway schema, after 001 to 009.
