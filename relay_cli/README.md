# relay_cli/

## What this folder is
The `relay` command you type in a terminal, and the **daemon** it starts: a program that runs quietly in the background, with no window, keeping your project folder in sync with the server.

- **CLI** (command-line interface): you control it by typing commands like `relay login` or `relay open my-app`.
- The daemon is the long-running part. Once `relay open` starts it, it keeps watching your folder until you stop it.

## `__init__.py`
Marks the folder as a Python **package** (an importable folder of code).

## How the pieces fit
```
your agent --MCP--> mcp_server.py --> api_client.py --HTTP--> server
your prompt --hook--> hooks.py --> scrub --> server feed; prints briefing back to the agent

a file save --> watcher.py --> loop_guard.py --> sync_engine.py --> api_client.py
                                                       |              (or offline_queue.py)
                                                 base_tracker.py
server --WebSocket--> ws_client.py --> sync_engine.py --> writes the file
                                                          (or adds it to Incoming)
```

## Local state
For each project, the daemon keeps a hidden `.relay/` folder inside your project folder (never synced): project id, base versions, sync mode, drafts, the Incoming list, the offline queue. Your login lives in your home folder, in `~/.relay/`.

## Files
| File | Purpose | Status |
| --- | --- | --- |
| `main.py` | The `relay` commands | MVP |
| `entry.py` | Where `relay` starts: a fast path for `relay hook`, everything else goes to `main.py` | Written |
| `config.py` | Local state on disk | MVP, written |
| `api_client.py` | HTTP requests to the server | MVP |
| `ws_client.py` | Live WebSocket connection | MVP |
| `watcher.py` | Notices file saves | MVP, written |
| `base_tracker.py` | Remembers each file's base version | MVP, written |
| `loop_guard.py` | Ignores the daemon's own writes | MVP, written |
| `sync_engine.py` | Decides what happens to each save and each incoming change | MVP (live mode), written |
| `files.py` | Safe file writes: temp file + swap, line endings, path checks | MVP, written |
| `offline_queue.py` | Holds saves while offline | MVP |
| `deps.py` | Dependency detection and confirmed install | MVP |
| `env_share.py` | Sharing `.env` on purpose: keys only, or keys and values | MVP |
| `conflicts.py` | Conflict notifications, agent's advice, sending your choice | MVP |
| `mcp_server.py` | Tools for coding agents | MVP |
| `hooks.py` | `relay hook`: records each prompt, its edited files and the end of the turn, and prints the briefing | Written (six agents; only Claude Code tried for real) |
| `connect.py` | `relay connect`: adds Relay's MCP server and hooks to an agent's settings in the project | Written |
| `local_api.py` | Local endpoint for a future VS Code extension | Later |
