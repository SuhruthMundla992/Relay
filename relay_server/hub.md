# hub.py

**Status:** MVP.

## What it is
The **WebSocket** hub. A WebSocket is a network connection that stays open, so the server can send a message to a client at any moment instead of waiting to be asked. Every daemon and every open dashboard keeps one open to this hub.

## What it does
**Fan-out:** when something happens in a project, send it to everyone connected to that project.
Events: `change_published`, `claims_changed`, `session_joined` / `session_ended`, `context_recorded`.

Each daemon decides what to do with a change based on its **sync mode** (live mode: apply it now; otherwise, add it to the Incoming list). The hub only delivers.

## What will go in it
- The WebSocket endpoint (`/ws/projects/{id}`), with an auth and permission check when the connection opens.
- A **registry** (here, a dictionary kept in memory) of project_id → the set of open connections.
- `broadcast(project_id, event)`.
- Clean removal when a connection drops.

## Think about before coding
- A daemon disconnects for 10 seconds and misses 3 events. How does it catch up? Each event carries the project version, and on reconnect the daemon asks `sync.py` for "changes since version N". That means the hub doesn't need to be perfectly reliable: the version number is the source of truth.
- The registry lives in memory, so it only works with one server process. That's fine for the MVP.
