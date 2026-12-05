# main.py

**Status:** MVP. Written and tested (`tests/test_main.py`), including a real running server.

## What it is
The **entry point** (the file the server starts from). It creates the FastAPI `app` object and plugs every feature file into it.

## What will go in it
- `app = FastAPI()`
- Include each feature's **router** (a group of related URL handlers, e.g. everything under `/projects`) from projects.py, sharing.py, sync.py, sessions.py, claims.py, context_bank.py and pages.py.
- Register the WebSocket endpoint from hub.py. An **endpoint** is one URL the server answers, like `/ws/projects/{id}`.
- Serve `web/static` (CSS and JS sent to browsers as-is) and set up `web/templates` (HTML pages the server fills in).
- **Startup and shutdown hooks** (code FastAPI runs when the server starts or stops): open the database connection pool on start and close it on stop. Start a background task that clears expired claims.

## Talks to
Everything in relay_server. It should only do wiring, with no business logic.

## Think about before coding
Keep this file short. If you find yourself writing an `if` about projects here, it belongs in a feature file.

## As written
- **Start it:** `relay-server` (or `python -m relay_server.main`). It listens on `127.0.0.1:8000`, this computer only, so everyone else must come through the encrypted tunnel.
- **Plugged in:** `projects`, `sync`, `conflicts` and the hub. Sessions, claims and the website come later.
- **Startup:** connects to the database first. If it can't, the server doesn't start.
- **Shutdown:** closes every live connection, then the database pool.
- **A database problem mid-request** is answered with 503, "try again soon", never as the caller's fault.
- **`/health`** says the server is up and nothing more.
- **The API pages (`/docs`)** exist only in dev mode, because they're a map of every route.
