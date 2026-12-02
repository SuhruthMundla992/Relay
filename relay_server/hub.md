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

## Pseudocode
```
connections = {project_id: set of open WebSockets}      # in memory: one server process (fine for the MVP)

WS /ws/projects/{id}
    member = who_is_this(token)          # daemons send the Authorization header; browsers can't set
                                         # headers on a WebSocket, so the dashboard passes ?token=
    if member isn't in this project:  close with code 4403
    accept; connections[id].add(ws)
    try:
        loop: await ws.receive_text()    # nothing to receive; this just notices when it closes
    finally:
        connections[id].discard(ws)

broadcast(project_id, event):            # called by sync.py AFTER the change is committed
    text = event.model_dump_json()
    for ws in a copy of connections[project_id]:
        try:  await ws.send_text(text)  (timeout ~2 s)
        except: connections[project_id].discard(ws)      # a dead or stuck connection: drop it
```

## Answers to the old "think about" questions
- **A daemon misses events while disconnected:** the hub doesn't try to catch it up. Every event carries the project version, and on reconnect the daemon's engine runs `changes_since(seen)`. The hub can be simple because the version number is the source of truth.
- **One server process:** the registry is in memory, so yes. (The publish lock is in Postgres now, so only the hub would need changing to run several processes, e.g. with Postgres `LISTEN/NOTIFY` or Redis.)
- **A slow client:** each send has a timeout; a client that can't keep up is dropped, reconnects, and catches up through `changes_since`.
