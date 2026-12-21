# api_client.py

**Status:** MVP. Written and tested (`tests/test_api_client.py`), including against the real server.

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

## As written
- **One method per server route:** create, join, info, files, publish, changes_since, fetch, conflict, resolve. It's the real `Server` the sync engine talks to.
- **What a failure becomes** (this answers the question above):

| What happened | Becomes | What the laptop does |
| --- | --- | --- |
| Can't connect, timed out, connection dropped, or a 5xx | `Offline` | Keeps the change and retries later. A retried publish reuses its `request_id`, so it's never applied twice. |
| 401 | `NotLoggedIn` | Join again |
| 403 | `NotAllowed` | Stop |
| 429 | `TooManyTries`, with how long to wait | Wait |
| Anything else | `Refused`, with the server's reason | Tell the person |

- **The token is only sent over HTTPS** (or to this computer), and **redirects are never followed**, since one could send the token somewhere else.
- Claims and the context bank come with those features.

**Certificates are loaded once (Dec 21, 2026; `relay_cli/tls.py`).** Every new httpx client loaded the whole list of trusted certificates, 0.5 to 1.4 seconds each time on the user's computer, and the relay app makes a client for every request. Now https addresses share one loaded list, and an `http://` address (only this computer) loads none and trusts none. Certificates are checked exactly as before. Measured: the page's state 622 ms to 12 ms, starting a sign-in 572 to 10 ms, signing out 781 to 174 ms.
