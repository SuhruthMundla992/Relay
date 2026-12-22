# relay_server/

## What this folder is
The central **server** (a program that runs in one place and that many clients connect to over the network). It holds the **main version** of every project, merges changes into it, and tells everyone about them.

It's built with **FastAPI** (a Python framework for web servers: you write functions and it turns them into URLs other programs can call) and **WebSockets** (connections that stay open, so the server can push messages to clients instantly).

## `__init__.py`
Marks the folder as a Python **package** (an importable folder of code).

## How a request flows through it
```
request → auth.py (who are you?) → permissions.py (are you allowed?)
        → feature file (projects.py, sync.py, claims.py, ...)
        → db.py / storage.py → response
        → hub.py may broadcast an event to everyone in the project
```

## Run it
```
relay-server
```
It runs the server with **uvicorn** (the program that listens for network requests) on `127.0.0.1:8000`, reachable only from this computer. Settings come from `.env`.

## Files
| File | Purpose | Status |
| --- | --- | --- |
| `main.py` | Creates the app and wires everything together | MVP |
| `config.py` | Settings from environment variables | MVP |
| `db.py` | Postgres connection and transactions | MVP |
| `migrations/` | SQL that creates the tables | MVP |
| `auth.py` | Checks who's making each request | MVP (week 2) |
| `permissions.py` | Checks what they're allowed to do | MVP (week 2) |
| `storage.py` | File contents stored by hash | MVP |
| `projects.py` | Create, list, upload, download | MVP |
| `sharing.py` | Invites, share links, roles | MVP (week 2) |
| `sync.py` | Publish and pull; ordered merging | MVP, the core |
| `hub.py` | WebSocket fan-out | MVP |
| `sessions.py` | Agent sessions, heartbeats, board | Written (see plan/relay_server/sessions.md) |
| `claims.py` | Claims on files and project:structure | Written (see plan/relay_server/claims.md) |
| `conflicts.py` | Open, advise on, and resolve conflicts | MVP |
| `notes.py` | Shared notes: the blackboard and the team's memory (replaces the planned `context_bank.py`) | Step 1 written (see plan/relay_server/notes.md) |
| `feed.py` | Shared prompt feed and briefings | MVP |
| `history.py` | Checkpoints, undo, git export | Later |
| `pages.py` | Website HTML pages | MVP |
| `downloads.py` | Get Relay page, install scripts and the package laptops install | Written (see plan/relay_server/downloads.md) |
| `limits.py` | How often one address may call a route (sign-in) | Written (see plan/relay_server/limits.md) |

## More work to do
- [x] Write `auth.py`.
- [x] Save one token per project in `login.json` (the plan is in `plan/relay_cli/config.md`).
- [x] Choose the test database: a temporary schema in the same Supabase project (`pytest --db`).
- [x] Set up Supabase, and write and run `migrations/001_initial.sql`.
- [x] Test `sync.py`, and run `db.py`, `storage.py` and `sync.py` on a real database.
- [ ] Make `tests/fake_server.py` use `judge` from `sync.py`.
- [x] Write `conflicts.py`, and handle decisions missed while offline.
- [x] Write `config.py`.
- [x] Write `projects.py` (plain codes, for testing).
- [x] Write `hub.py`.
- [x] Write `main.py`. Start the server with `relay-server`.
- [ ] Add Google sign-in and owner approval (the plan is in `plan/relay_server/projects.md`).
- [x] Write `api_client.py`.
- [x] Write `ws_client.py`.
- [x] Write the first `relay` commands: create, join, up, status, resolve.
- [x] Three folders stay in sync through the real server (`tests/test_integration.py`).
- [ ] Fix the old `env_share` and `offline_queue` rows in `relay_cli/README.md`.
