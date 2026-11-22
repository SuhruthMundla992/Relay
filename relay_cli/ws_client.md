# ws_client.py

**Status:** MVP.

## What it is
Keeps one **WebSocket** (an always-open connection the server can send messages down at any moment) open to the server's hub (`relay_server/hub.py`), and hands each incoming event to sync_engine.py.

## What will go in it
- Connect with your login token.
- **Reconnect with backoff:** if the connection drops, retry after 1 second, then 2, then 4, up to a maximum, so a server that's down isn't hammered.
- On reconnect, ask the server for "changes since my version" to catch up on anything missed.
- Send **heartbeats** (small "still alive" messages that keep your session and its claims active).

## Library
`websockets`.
