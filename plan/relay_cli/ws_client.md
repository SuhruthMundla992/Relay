# ws_client.py

**Status:** MVP. Written and tested (`tests/test_ws_client.py`), including against the real server.

## What it is
Keeps one **WebSocket** (an always-open connection the server can send messages down at any moment) open to the server's hub (`relay_server/hub.py`), and hands each incoming event to sync_engine.py.

## What will go in it
- Connect with your login token.
- **Reconnect with backoff:** if the connection drops, retry after 1 second, then 2, then 4, up to a maximum, so a server that's down isn't hammered.
- On reconnect, ask the server for "changes since my version" to catch up on anything missed.
- Send **heartbeats** (small "still alive" messages that keep your session and its claims active).

## Library
`websockets`.

## As written
- **Every time it connects, it tells the engine `Reconnected`**, and the engine catches up. A dropped connection only delays changes, it never loses them.
- **Hands over** new changes and conflict decisions. A new conflict is told to the person.
- **Reconnects** after 1, 2, 4, 8, 16, then every 30 seconds, with a little randomness so laptops don't all retry at once. Back to 1 second once it connects.
- **Stops instead of retrying** when the hub says the token is unknown (4401) or the laptop isn't a member (4403).
- **Never follows a redirect**, and only connects over `wss://` (or `ws://` to this computer), so the token stays private.
- Ignores events it doesn't know, so an older laptop still works with a newer server.
- **Heartbeats** for sessions and claims come with those features. For now, the connection's own pings notice a dead connection.
