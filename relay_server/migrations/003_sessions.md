# 003_sessions.sql

**Status:** Written and tested (Dec 13, 2026). Run it on Supabase after `002_accounts.sql`.

## What it adds
| Column | Holds |
| --- | --- |
| `id` | the session's id; relay mcp keeps it and sends it on every heartbeat |
| `project_id`, `member_id` | which project, and whose agent. The pair must be a real member of that project |
| `agent` | which tool, e.g. "Claude Code" |
| `doing` | what the agent says it's working on; shown on the board |
| `started_at`, `last_seen`, `ended_at` | set by the database's clock. `last_seen` moves on every heartbeat; `ended_at` stays empty if the agent crashed |

## Decisions
- **Offline is worked out when the board is read** (no heartbeat for 4 minutes, `OFFLINE_AFTER` in `sessions.py`), not stored. No background job, and it's always right at the moment someone looks.
- **No file list here.** Files an agent is working on go in `claims` (milestone 2); files it changed are already in `changes`.
- Deleting a member or a project deletes their sessions.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. The tests run it on a throwaway schema, after 001 and 002.
