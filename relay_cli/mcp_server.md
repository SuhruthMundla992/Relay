# mcp_server.py

**Status:** MVP: start_session, get_board, claim and release (files), record, recall, end_session.

## What it is
The tools coding agents can call. **MCP** (Model Context Protocol) is a standard way to give AI agents extra tools; any agent that supports it (Claude Code, Codex, Cursor) can use Relay's tools with no custom work for each one.

An **MCP server** is a small program the agent launches and talks to, usually over **stdio** (the program's standard input and output streams: the two exchange text messages through a pipe). Here, the agent runs `relay mcp` in the project folder.

## Tools
| Tool | The agent uses it to | MVP? |
| --- | --- | --- |
| `start_session(task)` | Join the project's board with a task | Yes |
| `get_board()` | See every session, task and claim | Yes |
| `recall(targets)` | Read relevant plans and decisions before editing | Yes |
| `claim(targets, intent)` | Reserve files | Yes |
| `record(kind, summary, targets)` | Save a plan, decision or outcome | Yes |
| `release(targets)` | Give claims back | Yes |
| `end_session(summary)` | Finish and release everything | Yes |
| `get_incoming()` | See changes waiting to be pulled | Later |
| `get_notifications()` | Read warnings, e.g. "a function you call changed" | Later |

Pulling and publishing are deliberately **not** agent tools: you decide what lands in your folder.

## Library
The official `mcp` Python **SDK** (software development kit: a library for building on a platform). Its `FastMCP` helper turns ordinary Python functions into tools.

## Talks to
The server, through api_client.py. Tool descriptions matter a lot: they're what tells the agent *when* to call each tool ("call recall before editing any file").

## Think about before coding
- The agent's process and the daemon's process are separate programs. Should mcp_server talk to the server directly, or to the running daemon (through local_api.py)? Direct is simpler for the MVP.
