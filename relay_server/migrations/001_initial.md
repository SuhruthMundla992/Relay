# 001_initial.sql

**Status:** MVP.

## What it is
The SQL that creates Relay's tables. It's based on the data model in `relay.md`.

## Tables
| Table | Holds | MVP? |
| --- | --- | --- |
| `users` | id, email, name (filled from Supabase Auth) | Yes |
| `projects` | id, owner_id, name, default_mode, current_version, created_at | Yes |
| `shares` | project_id, user_id or invite_email, role, status (pending or accepted) | Yes |
| `devices` | one row per laptop running the daemon; user_id, name, token_hash | Yes |
| `file_versions` | which content hash each path has at each project version | Yes |
| `changes` | the ordered log of every published change | Yes |
| `copies` | each person's folder: base_version, auto_receive, auto_share, share_prompts | Yes |
| `sessions` | agent sessions: task, status, last_heartbeat, last_briefed_at | Yes |
| `prompts` | the shared prompt feed: session_id, user_id, text (scrubbed), created_at | Yes |
| `claims` | session_id, target_kind, target, intent, expires_at | Yes |
| `context_entries` | plans, decisions, outcomes, with targets | Yes |
| `conflicts` | open and resolved conflicts: path, regarding, the base/live/held text, who's holding, advice, status, choice, who resolved it | Yes |
| `checkpoints` | named points in history | Later |
| `notifications` | warnings for sessions | Later |

`token_hash`: store a hash of each device's token, never the token itself, the same way passwords are stored. If the database leaks, the tokens don't.

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| **Primary keys** (the column that uniquely identifies each row): UUIDs or counting numbers? | **UUIDs** (long random IDs), made by Postgres with `id uuid PRIMARY KEY DEFAULT gen_random_uuid()` | They appear in URLs (`/projects/{id}/...`) and share links, so they mustn't be guessable or reveal how many projects exist. The permission check is still what actually protects a project. |
| Version numbers too? | **No, those stay integers** (`projects.current_version`, `changes.project_version`) | They're an order ("changes since 17"), not an identity. They only mean something inside one project. |

## Think about before coding
- **Foreign keys** (a column that must match a row in another table, e.g. `claims.session_id` must be a real session): which ones, and what happens when the parent row is deleted?
- **Indexes** (lookup structures that make searches on a column fast): `claims(target, expires_at)`, `changes(project_id, project_version)`.
- How do you make sure two changes can't both become version 18? (This is the "one writer per project" rule in `sync.md`.)
