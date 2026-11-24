# sessions.py

**Status:** MVP.

## What it is
Tracks **sessions**: one agent's stint of work on a project ("Suhruth's Claude Code, task: build the login page, started 3:02").

## What will go in it
- Start a session (from the MCP tool `start_session(task)`); end one (`end_session(summary)`).
- **Heartbeats:** a small "still alive" message the daemon sends every ~30 seconds. If they stop (laptop closed, wifi gone), the session is marked offline and its claims expire.
- `last_briefed_at`: when this session last received a briefing, so `feed.py` only sends what's new.
- The **board** (`get_board()`): every active session, its task and its claims. The dashboard shows the same data.

## Talks to
claims.py (ending a session releases its claims), hub.py (broadcasts joins and leaves).

## Think about before coding
- One person can run two agents in the same project. Is a session per agent, per terminal, or per daemon?
