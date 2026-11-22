# api_client.py

**Status:** MVP.

## What it is
All the daemon's ordinary requests to the server: upload, download, publish a change, pull changes since version N, claims, the context bank. These are **HTTP requests** (one request, one response; the same kind your browser makes) to the server's **API** (the set of requests the server accepts).

## Library
**httpx**: a Python HTTP library that supports async (waiting on the network without freezing the rest of the daemon).

## What will go in it
One function per server endpoint, each attaching your login token. They return the shapes defined in `relay_core/schemas.py`.

## Talks to
Used by main.py, sync_engine.py and mcp_server.py.

## Think about before coding
- What does a network failure look like here, and how does sync_engine.py know to fall back to offline_queue.py?
