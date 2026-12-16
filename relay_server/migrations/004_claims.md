# 004_claims.sql

**Status:** Written and tested (Dec 15, 2026). Run it on Supabase after `003_sessions.sql`.

## What it adds
| Table / column | Holds |
| --- | --- |
| `claims` | one row per file (or `project:structure`) a session claimed: the target, the agent's plan for it (`intent`, required: 20 to 500 characters), when it was claimed, last renewed, and released |
| `sessions (project_id, id)` unique | lets a claim's foreign key require a session of the same project |

## Decisions
- **No "expired" column.** A claim counts while it isn't released, its session is online (a heartbeat in the last 4 minutes) and not ended, and it was used in the last 20 minutes. `claims.py` works that out when it reads, so nothing has to run in the background.
- **Used** means claimed again (`renewed_at`), or the claiming person's laptop synced a change to that file (`changes`). Later, prompts that mention the file count too (milestone 4).
- Deleting a session (or its project) deletes its claims.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. The tests run it on a throwaway schema, after 001 to 003.
