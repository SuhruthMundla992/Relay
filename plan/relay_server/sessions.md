# sessions.py

**Status:** Written and tested (`tests/test_sessions.py`). Needs `003_sessions.sql`. Milestone 1 of the agent layer.

## What it is
Tracks **sessions**: one agent launch working on a project ("Suhruth's Claude Code, fixing the login bug, started 3:02"). `relay mcp` (on the laptop) starts one when the agent starts, sends a heartbeat on a timer, and ends it when the agent quits. The **board** shows every session that's running, so agents and people can see who else is working.

## Routes
| Route | What |
| --- | --- |
| `POST /projects/{id}/sessions` | Start: `{agent, doing}`. Replies `{session_id, heartbeat_every}` (201) |
| `PATCH /projects/{id}/sessions/{session_id}` | Heartbeat; `{doing}` optionally changes what it's working on (204). 410 if the session ended: start a new one |
| `DELETE /projects/{id}/sessions/{session_id}` | End (204). Ending twice is fine, so a retry is safe |
| `GET /projects/{id}/board` | Sessions that haven't ended and were heard from in the last hour, each with `online` |

All four check `project_member`. Heartbeat and end also require the session to be **yours**; someone else's and a made-up id both get the same 404, so ids can't be probed.

## Decisions (Dec 13, 2026)
- **One session per agent launch.** One person can run several agents.
- **Every time comes from the database clock** (`now()`), never from a laptop: laptop clocks can be wrong, and a client shouldn't choose its own times.
- **Heartbeat every 60 s; offline after 4 minutes without one.** It costs no tokens: it's a timer in `relay mcp`, the model never sees it. The server sends the interval in the start reply, so it can change without updating laptops.
- **Offline is worked out when the board is read,** from `last_seen`. Nothing is marked and no background job runs. A crashed session (never ended) leaves the board after `FORGET_AFTER` (1 hour).
- **A heartbeat brings an offline session back** (the laptop slept and woke up).
- **No file list on a session.** Files being worked on are claims (milestone 2); files changed are already in `changes`.

## Talks to
`auth.py` (`project_member`), `projects.clean` (tidying the agent name). Later: `claims.py` (ending a session releases its claims), `hub.py` (broadcast joins and leaves), `feed.py` (`last_briefed_at`).

## relay mcp's side (to be written in `relay_cli/mcp_server.py`)
- At launch: `start_session`, retrying 3 times. Still failing: exit with a pop-up.
- Mid-session: a heartbeat timer. A 410 means start a new session.
- stdin closes (the agent quit): `end_session`, then exit.
- Client methods are ready in `api_client.py`: `start_session`, `heartbeat`, `end_session`, `board`.
