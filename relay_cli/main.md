# main.py

**Status:** MVP.

## What it is
The CLI's **entry point** (where the program starts): it defines every `relay ...` command. `pyproject.toml` points the `relay` command at the `app` object in this file.

## Commands
| Command | What it does | MVP? |
| --- | --- | --- |
| `relay login` | Sign in (opens your browser) | Yes |
| `relay upload ./my-app` | Create a project from a folder | Yes |
| `relay open <project> [folder]` | Download the project if needed, then start the daemon for it | Yes |
| `relay setup` | Detect dependencies and install them after you confirm | Yes |
| `relay status` | Show mode, connection and pending changes | Yes |
| `relay mcp` | Run the MCP server (your agent launches this) | Yes |
| `relay mode live/review/manual` | Switch sync mode | Later (the MVP is live mode only) |
| `relay pull` / `relay publish` | Bring in Incoming changes / publish your drafts | Later |
| `relay export --git` | Export history as a git repo | Later |

## Library
**Typer**: builds CLIs from plain Python functions. Each function becomes a command, and its arguments become command-line options.

## Think about before coding
- Does `relay open` run in the **foreground** (it occupies the terminal; stop it with Ctrl+C) or detach into the background? The foreground is far simpler for the MVP.
