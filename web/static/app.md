# app.js

**Status:** MVP.

## What it is
The one small JavaScript file. On the dashboard it opens a **WebSocket** (an always-open connection the server can send messages down) to `/ws/projects/{id}` and keeps the page live.

## What will go in it
- Connect, and reconnect after a short wait if the connection drops.
- On each event (`change_published`, `claims_changed`, `session_joined`...), refresh the matching section, e.g. with `htmx.ajax("GET", "/projects/1/claims", "#claims")`.

## Simpler option
HTMX has a WebSocket **extension** (an optional add-on) that can do most of this from HTML attributes alone. Try it first; this file may shrink to almost nothing.
