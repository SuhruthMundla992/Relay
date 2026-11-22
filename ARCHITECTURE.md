# Architecture

## The three tiers

```
   Website (browser)          relay-server (one, central)          Supabase
   sign in, projects,  <--->  FastAPI + WebSockets          <--->  Auth, Postgres,
   share, dashboard           main version of each project         file storage
                                   ^        ^        ^
                         WebSocket |        |        |
                              daemon     daemon     daemon        (one per laptop)
                              folder     folder     folder
                              agent      agent      agent  (via MCP)
```

- **Website:** what people see in the browser: sign in, project lists, the share dialog, the live dashboard.
- **relay-server:** a **server** (a program that runs in one place and that many other programs connect to over the network). It holds the **main version** (the shared, official copy) of every project and coordinates everyone.
- **relay daemon:** runs on each person's laptop. A **daemon** is a program that runs in the background with no window. It watches your project folder and keeps it in sync with the server. A website alone can't touch files on your laptop, which is why the daemon is needed.
- **Agents** talk to the daemon's tools through **MCP** (Model Context Protocol, a standard way to give AI agents extra tools).
- **Supabase:** a hosted service bundling sign-in, a Postgres **database** (organized tables of data), and file storage.

## Folder map
`(later)` = not in the 2-week MVP.

```
relay/
├── relay.md               The full plan
├── pyproject.toml         Project settings and dependencies
├── .env.example           Template for secret settings
├── relay_core/            Pure logic shared by server and daemon (no network, no disk)
│   ├── schemas.py         Shapes of the data everyone passes around
│   ├── merge.py           Three-way merge: the heart of Relay
│   ├── hashing.py         Content fingerprints
│   ├── ignore.py          Which files never sync
│   └── symbols.py         (later) Find functions and classes in code
├── relay_server/          The central server
│   ├── main.py            Starts the app and wires everything together
│   ├── config.py          Settings and secrets from environment variables
│   ├── db.py              Connection to Postgres
│   ├── migrations/        SQL that creates the database tables
│   ├── auth.py            Who is making this request?
│   ├── permissions.py     What are they allowed to do?
│   ├── storage.py         Saves and loads file contents by hash
│   ├── projects.py        Create, list, upload, download projects
│   ├── sharing.py         Invites, share links, roles
│   ├── sync.py            Accepts published changes and merges them in order
│   ├── hub.py             Pushes live updates to everyone over WebSockets
│   ├── sessions.py        Agent sessions, heartbeats, the board
│   ├── claims.py          Leased file claims
│   ├── context_bank.py    Shared notes: plans and decisions
│   ├── history.py         (later) Checkpoints, undo, git export
│   └── pages.py           Serves the website's HTML pages
├── relay_cli/             The `relay` command and the background daemon
│   ├── main.py            Commands: login, upload, open, setup, status, mcp
│   ├── config.py          Where the daemon keeps its local state
│   ├── api_client.py      Makes requests to the server
│   ├── ws_client.py       Keeps a live connection to the server
│   ├── watcher.py         Notices every file save
│   ├── base_tracker.py    Remembers which version each file started from
│   ├── loop_guard.py      Stops the daemon's own writes from echoing back
│   ├── sync_engine.py     Decides what to do with each save and each incoming change
│   ├── offline_queue.py   Holds saves while wifi is down
│   ├── deps.py            Detects dependencies, asks before installing
│   ├── mcp_server.py      The tools coding agents call
│   └── local_api.py       (later) Local endpoint for a future VS Code extension
├── web/                   HTML templates, CSS, and one small JS file
├── bench/                 The hackathon benchmark
└── tests/                 Automated tests
```

## One save, start to finish (live mode)
1. An agent writes `app.py`. `relay_cli/watcher.py` notices.
2. `loop_guard.py` checks the file's **hash** (a fingerprint of its contents): it isn't the daemon's own write, so continue.
3. `sync_engine.py` reads the file's base from `base_tracker.py` and publishes through `api_client.py`.
4. `relay_server/sync.py`, one change at a time per project, three-way merges it into the main version with `relay_core/merge.py`, stores it with `storage.py`, and bumps the version number.
5. `hub.py` broadcasts "app.py changed, now version 18" to everyone in the project.
6. Each other daemon's `ws_client.py` receives it. `sync_engine.py` merges it into that person's copy, writes the file (telling `loop_guard.py` first), and updates the base.

## Build order
1. `relay_core/merge.py` + `tests/test_merge.py` (pseudocode first)
2. `hashing.py`, `ignore.py`, `loop_guard.py` + tests
3. Server `sync.py` + `hub.py`; daemon `watcher.py` + `sync_engine.py`, using throwaway project codes (no accounts)
4. `tests/test_integration.py`: three folders stay identical
5. `auth.py`, `permissions.py`, `sharing.py`
6. `sessions.py`, `claims.py`, `context_bank.py`, `mcp_server.py`
7. Website pages, `deps.py`
8. `bench/`
