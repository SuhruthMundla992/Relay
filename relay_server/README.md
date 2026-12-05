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

## Run it (once main.py exists)
```
uv run uvicorn relay_server.main:app --reload
```
**uvicorn** is the program that actually runs a FastAPI app and listens for network requests. `--reload` restarts it whenever you edit code.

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
| `sessions.py` | Agent sessions, heartbeats, board | MVP |
| `claims.py` | Leased claims | MVP (files) |
| `conflicts.py` | Open, advise on, and resolve conflicts | MVP |
| `context_bank.py` | Shared plans and decisions | MVP (simple) |
| `feed.py` | Shared prompt feed and briefings | MVP |
| `history.py` | Checkpoints, undo, git export | Later |
| `pages.py` | Website HTML pages | MVP |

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
- [ ] Write `main.py`.
- [ ] Add Google sign-in and owner approval (the plan is in `plan/relay_server/projects.md`).
- [ ] Connect the daemon: `api_client.py`, `ws_client.py` and the `relay` commands.
- [ ] Fix the old `env_share` and `offline_queue` rows in `relay_cli/README.md`.
