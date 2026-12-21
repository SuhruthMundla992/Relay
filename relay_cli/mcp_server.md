# mcp_server.py

**Status:** Milestones 1 and 2, and step 1 of the shared notes, written and tested (Dec 14–16, 2026; `tests/test_mcp_server.py`): `relay mcp`, with set_task, get_board, claim, release, post, respond, recall and flag. Step E (Dec 17): get_briefing, and a claim's answer shows what the team knows about the files. Step 2 (Dec 18): file_history and restore (`tests/test_history_laptop.py`).

## What it is
The tools coding agents can call. **MCP** (Model Context Protocol) is a standard way to give AI agents extra tools; any agent that supports it (Claude Code, Codex, Cursor) can use Relay's tools with no custom work for each one.

`relay mcp` is a small **local** program. Claude Code starts it in the project folder and talks to it over **stdio** (its stdin and stdout). It calls relay-server over plain HTTPS through `api_client.py`; relay-server never speaks MCP (decided Dec 13, 2026: "Option A").

Claude Code finds it through `.mcp.json` in the project folder:
```json
{ "mcpServers": { "relay": { "command": "relay", "args": ["mcp"] } } }
```

## Tools
| Tool | The agent uses it to | Milestone |
| --- | --- | --- |
| `set_task(doing)` | Say what it's working on; shown on the board | 1 |
| `get_board()` | See every session, what it's doing, and what it has claimed. Starts with "As of HH:MM:SS UTC" (Dec 20), so a board read beside set_task is visibly older | 1 |
| `claim(files, task)` / `release(files)` | Reserve files (or `project:structure`) for a task / give them back. The task's text is the plan (post the task first; `respond` "update" when the plan changes). All or nothing: a refusal says who has what and their plan, so the agent rethinks and claims again. Finishing or dropping the task releases its files. A granted claim also shows what the team knows about those files (`ClaimReply.context`), after "Claimed for #N: ..." | 2 (done; tasks since 007) |
| `post` / `respond` / `recall` / `flag` | Shared notes: tasks, questions, ideas, decisions, results and facts. `recall` gives a short list, then notes in full. Facts need a `source` and show as unconfirmed until a teammate's agent `confirm`s them. See `plan/shared_context.md` | 3 (step 1 done) |
| `get_briefing()` | What teammates did that matters to its work, not shown before (`GET .../sessions/{id}/briefing`). For agents whose prompt hook can't add context (Cursor, Copilot); Claude Code is briefed by its hook. Grok Build's briefing waits for its first tool call: if the agent asks first, `get_briefing` hands that waiting briefing over (and the hook won't repeat it), naming that prompt so the server moves it to this session first. With nothing, it says "Nothing new from your teammates that Relay hasn't already told you" (Dec 20: plain "nothing new" read as "no activity" right before a hook showed some) | step E (done) |
| `file_history(path, moment)` | Look back, read-only: a file's versions (path only), the file as it was (path and a moment), or every file then (a moment only). A moment is `version`, `time`, `before_prompt` or `before_task`. See `relay_cli/history.py` | step 2 (done Dec 18) |
| `restore(...)` | Ask to put old content back for everyone: `files` or `project=true` with a moment, or `prompt=N` / `task=N`. Without `ask` it's only a preview; the model shows it to its person and calls again with `ask=true` only when told. It never approves: people do (`relay restore approve`). `number=N` shows where a restore is at | step 2 (done Dec 18) |
| `resolve_conflict(id, choice)` | Record the user's pick after asking them | later |

**There is no `start_session` or `end_session` tool.** `relay mcp` starts the session itself at launch and ends it when the agent quits, so the model can't forget either one. `set_task` replaced `start_session(task)`.

Pulling and publishing are deliberately **not** agent tools: you decide what lands in your folder.

## The library: FastMCP (`MCPServer` in mcp 2.x)
The `mcp` package's FastMCP helper was renamed `MCPServer` in version 2 (installed: 2.3.0). Same thing, new name:
```python
from mcp.server.mcpserver import MCPServer, Context   # mcp 1.x: from mcp.server.fastmcp import FastMCP
```
What it does for you:
- **`server = MCPServer("relay", instructions=...)`**: `instructions` is sent to the model when it connects ("Relay coordinates agents on a shared project...").
- **`@server.tool()`** on an async function makes it a tool. The **name** comes from the function name, the **description** from its docstring, and the **input schema** from its type hints (`doing: str` becomes `{"doing": {"type": "string"}}`). The return value is sent back as the result. Raising an exception sends an error result to the model, and the server keeps running.
- **A `ctx: Context` parameter** is filled in by the library and hidden from the model. `ctx.request_context.lifespan_context` is the shared state from the lifespan.
- **`lifespan=`**: an async context manager. Code before its `yield` runs once at startup, before any tool call; code after it runs at shutdown, when stdin closes. What it yields is the shared state. This is where the session starts and ends.
- **`server.run("stdio")`** reads JSON-RPC from stdin, writes replies to stdout, and handles `initialize`, `tools/list` and `tools/call`. **Never `print()` to stdout**: use `logging` or `print(..., file=sys.stderr)`.

Checked in a scratch demo on Dec 14: the lifespan's start ran before the first tool call, its end ran when the client closed stdin, and the tool read the yielded state through `ctx`.

## Milestone 1 pseudocode
The code follows this. In it, the session and tools live in a `Relay` class with no MCP in it, so tests drive it directly; `build_server` wraps it in MCP.
```
STATE (what the lifespan yields; one per relay mcp process)
    api          ApiClient for this folder's project and token
    session_id   from start_session; replaced if the server says the session ended
    doing        the last task set, so a replacement session keeps it
    offline      True while relay-server can't be reached

LIFESPAN (startup and shutdown)
    folder = the current folder (Claude Code starts relay mcp in the project folder)
    link = read_link(folder)                       # daemon.py: project_id, server_url, token
        if NotLinked: log the reason to stderr, exit  # Claude Code shows the server as failed

    api = ApiClient(link.server_url, link.token, link.project_id)
    try 3 times, waiting 2 s, then 4 s, between tries:
        started = api.start_session(agent="Claude Code", doing="")
    if all 3 failed:
        popup "Relay: your agent couldn't connect to the Relay server"
        exit                                       # nothing has started yet, so exiting is fine
    if NotLoggedIn or NotAllowed: popup with the reason, exit (retrying won't help)

    state = STATE(api, started.session_id, doing="", offline=False)
    start HEARTBEAT in the background, every started.heartbeat_every seconds

    yield state                                    # tools run while we're here

    # stdin closed: the agent quit
    stop HEARTBEAT
    try once, with a short timeout: api.end_session(state.session_id)
        if it fails: ignore it; the board shows the session offline after 4 minutes anyway
    close api

HEARTBEAT (background loop)
    forever:
        wait heartbeat_every seconds
        try: api.heartbeat(session_id, doing only if set_task ran while offline)
             # never the line every time: when a task ends the server clears it, and resending
             # would bring it back (seen Dec 18). A finish/drop answer saying the line was
             # cleared also empties state.doing, so a new session doesn't start with it.
            if it worked and state.offline: state.offline = False, popup "Relay: reconnected"
        on Offline (can't reach the server):
            if not state.offline: state.offline = True, popup "Relay: lost the connection to the server"
            keep looping                           # don't exit mid-session
        on Refused 410 (the session ended, e.g. the board forgot it):
            NEW_SESSION
        on NotLoggedIn / NotAllowed: popup with the reason, stop the loop

NEW_SESSION
    started = api.start_session(agent="Claude Code", doing=state.doing)
    state.session_id = started.session_id

TOOL set_task(doing: str) -> str
    """Tell your teammates what you're working on. Call it when you start a piece of work
    and whenever the task changes, in a short phrase like 'fixing the login redirect'."""
    if state.offline: return "Relay is offline; coordination is paused. Carry on with your work."
    api.heartbeat(state.session_id, doing=doing)   # the PATCH route updates `doing`
        on 410: NEW_SESSION (it carries `doing`)
    state.doing = doing
    return "Your teammates can now see: <doing>"

TOOL get_board() -> str
    """See who else is working in this project and on what. Call it before starting work
    so you don't duplicate someone else's task."""
    if state.offline: return "Relay is offline; the board can't be read right now."
    board = api.board()
    if no sessions besides yours: return "Nobody else is working right now."
    return one short line per session, e.g.:
        "Sam (Claude Code), online, working on: fixing login, started 12 min ago"
        "Alex (Cursor), offline for 6 min, was working on: tests"
      mark your own session as "(you)"

MAIN (the `relay mcp` command in main.py)
    logging goes to stderr only
    server = MCPServer("relay", instructions=..., lifespan=LIFESPAN)
    register set_task and get_board
    server.run("stdio")
```

## Decisions (Dec 13–14, 2026)
- **Session per agent launch**, started at launch: a prompt that never calls a tool still counts as work.
- **Retries at launch: 3, then a pop-up and exit.** Mid-session it never exits: tools say "offline" and the heartbeat keeps trying, because Claude Code doesn't restart an MCP server that exited.
- **Tool replies are short plain text,** written for a model to read, not JSON.
- **The `agent` name is "Claude Code" for now.** Later it can come from the MCP `initialize` message (the client says who it is).
- **A note for `relay hook` (Dec 17, 2026).** When its session starts or is replaced, `relay mcp` writes `.relay/mcp-<pid>.json` (session id, agent name, the agent process), and removes it as it quits, so the hook can tell which session a prompt belongs to. See `hooks.md`.

## Open questions
- Should `get_board` also show this laptop's sync state (files waiting to be sent, from `.relay/queue.json`)? Proposed for later, with a daemon-written `.relay/activity.json`.
- Shared prompt feed for agents without a hook: see `hooks.md`. Text is scrubbed with `relay_core/scrub.py` before it's sent.

## Talks to
The server through `api_client.py` (`start_session`, `heartbeat`, `end_session`, `board`); `daemon.read_link` for the folder's project and token; `popup.py` for pop-ups.

**Fewer calls (Dec 21, 2026):** the instructions now ask for two calls per change: `claim` with the plan (in the same step as reading the files), then `respond` "finish". `get_board`, `recall` and `set_task` say when they're *not* needed, because a claim's answer already covers its files. Measured with one real Claude agent (Sonnet) doing two small jobs with a teammate active, 3 runs each: 7 model calls instead of 12, 209k tokens read instead of 374k, $0.105 instead of $0.131. Without Relay: 6 calls, 170k, $0.085.
