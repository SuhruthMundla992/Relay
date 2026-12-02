# 001_initial.sql

**Status:** MVP. Written, and run on Supabase (Dec 2, 2026). Make later changes in a new file.

## What it is
The SQL that creates Relay's tables. It's based on the data model in `relay.md`.

## Tables
The full MVP list, from the original plan. `001_initial.sql` creates only the sync tables in the next section.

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

## For the sync milestone: the first tables
Only what sync needs. Sessions, claims, the feed and accounts come in later migrations (`002_...`), as each feature is built.

```
CREATE SCHEMA relay;     # every table below lives in it (see plan/relay_server/db.md)
projects(id uuid PK, name text, code text UNIQUE, current_version int DEFAULT 0, created_at timestamptz)
members(id uuid PK, project_id uuid -> projects ON DELETE CASCADE, name text, joined_at timestamptz)
devices(id uuid PK, member_id uuid -> members ON DELETE CASCADE, token_hash text UNIQUE, created_at)
blobs(project_id uuid -> projects ON DELETE CASCADE, hash text, content bytea, size int,
      PRIMARY KEY (project_id, hash))           # separate per project (see plan/relay_server/storage.md)
changes(project_id uuid -> projects ON DELETE CASCADE, version int, path text, kind text ('write'|'delete'),
        hash text NULL (NULL for a delete), (project_id, hash) -> blobs, author uuid -> members, summary text, created_at,
        PRIMARY KEY (project_id, version))
    INDEX changes(project_id, path, version)          # "newest change for this path"
publish_replies(project_id uuid -> projects ON DELETE CASCADE, request_id uuid, reply jsonb, created_at,
      PRIMARY KEY (project_id, request_id))
conflicts(id uuid PK, project_id uuid -> projects ON DELETE CASCADE, path text, status text ('open'|'resolved'),
          live_version int, live_author, held_by -> members, base_version int NULL,
          held_hash NULL -> blobs (the whole waiting file), regions jsonb, choice text NULL, resolved_version int NULL,
          resolved_by uuid NULL -> members, created_at, resolved_at NULL)
    UNIQUE INDEX one open conflict per (project_id, path) WHERE status = 'open'
```
- `changes` **is** the version history; there's no separate `file_versions` table (see `plan/relay_server/sync.md`, Decisions).
- `members` replaces `users` + `shares` until accounts exist.
- **ON DELETE CASCADE:** deleting a project deletes its members, devices, changes, replies and conflicts with it.
- **"One open conflict per file"** is enforced by the database itself (a partial unique index), not just by code.

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| **Primary keys** (the column that uniquely identifies each row): UUIDs or counting numbers? | **UUIDs** (long random IDs), made by Postgres with `id uuid PRIMARY KEY DEFAULT gen_random_uuid()` | They appear in URLs (`/projects/{id}/...`) and share links, so they mustn't be guessable or reveal how many projects exist. The permission check is still what actually protects a project. |
| Which schema? | **`relay`**, not `public` | Supabase's web API exposes `public`; `relay` is unreachable from it, so no table can be exposed by forgetting Row Level Security. Details in `plan/relay_server/db.md`. |
| Blobs shared across projects? | **No, separate per project**: key `(project_id, hash)` | Isolation is built into every lookup, nothing leaks about other projects, and deleting a project cascades. Details in `plan/relay_server/storage.md`. |
| Version numbers too? | **No, those stay integers** (`projects.current_version`, `changes.project_version`) | They're an order ("changes since 17"), not an identity. They only mean something inside one project. |

## Think about before coding
- **Foreign keys** (a column that must match a row in another table, e.g. `claims.session_id` must be a real session): which ones, and what happens when the parent row is deleted?
- **Indexes** (lookup structures that make searches on a column fast): `claims(target, expires_at)`, `changes(project_id, project_version)`.
- How do you make sure two changes can't both become version 18? (This is the "one writer per project" rule in `plan/relay_server/sync.md`.)
