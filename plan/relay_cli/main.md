# main.py

**Status:** MVP. The first commands are written and tested (`tests/test_commands.py`). The rest of the table below isn't built.

## What it is
The CLI's commands: it defines every `relay ...` command. The `relay` command itself starts at `relay_cli/entry.py` (set in `pyproject.toml`): `relay hook` goes straight to `hooks.py` without loading this file, because the agent waits for it on every prompt and loading Typer, httpx and Pydantic takes over a second; every other command runs the `app` object here, and `relay mcp` first leaves a "starting" note so a prompt sent while it starts waits for its session (`hooks.note_starting`). (Changing the entry point needs `pip install -e .` again.)

## Commands
| Command | What it does | MVP? |
| --- | --- | --- |
| `relay login` / `relay logout` | Sign in with Google (opens your browser; see `account.md`) / sign out on this computer. Written Dec 19, 2026 | Yes |
| `relay requests` / `relay accept ID` / `relay decline ID` | People waiting to join your projects; let one in or say no (the first few letters of the ID are enough). Written Dec 19, 2026 | Yes |
| `relay people` / `relay remove NAME` / `relay revoke ID` / `relay leave` / `relay delete-project` | Who is in this project and your laptops (the owner sees everyone's, and emails); the owner removes someone; revoke an old laptop; leave; the owner deletes the project (type its code). Each asks first (`--yes` skips, except delete). Written Dec 20, 2026 (`people.md`) | Yes |
| `relay upload ./my-app` | Create a project from a folder | Yes |
| `relay open <project> [folder]` | Download the project if needed, then start the daemon for it | Yes |
| `relay setup` | Detect dependencies and install them after you confirm | Yes |
| `relay status` | Show mode, connection and pending changes | Yes |
| `relay mcp` | Run the MCP server (your agent launches this) | Yes |
| `relay connect <agent>...` | Add Relay's MCP server and hooks to the project's settings for claude-code, codex, cursor, antigravity, gemini or copilot (shows each file's change and asks first; `--yes` skips asking). Written Dec 17, 2026 (`connect.py`) | Yes |
| `relay hook prompt/edit/stop --agent <name>` | Run by the agent's hooks: records each prompt, the files it edited and the end of the turn (see `hooks.md`). Prints the briefing for the model. Written Dec 17, 2026 | Yes |
| `relay prompts [on/off]` | Share your prompts' text with the project, or stop; with nothing, shows which. Written Dec 17, 2026 | Yes |
| `relay history PATH` | A file's versions, newest first: who, when, which prompt. Changes nothing. Written Dec 18, 2026 (`history.py`) | Yes |
| `relay copy --version N` (or `--time`, `--before-prompt`, `--before-task`) | "Open as a copy": the project (or `--file`) as it was, written to a separate folder outside the project (default: next to it, `NAME (version N)`). Not linked, so nothing in it syncs. Refuses a folder inside the project or one that isn't empty. Written Dec 18, 2026 | Yes |
| `relay restore files PATH... / project / prompt N / task N` | Ask to put old content back for everyone. Shows the preview, asks "Ask for this restore?" (`--yes` skips), then sends it; it waits for approval unless it only undoes your own work. `--delete-new` also deletes files made since; `--reason` says why. Written Dec 18, 2026 | Yes |
| `relay restore list / show N / approve N / decline N --reason / cancel N` | Follow and answer restores. `approve --for-others`: the owner approves for everyone who hasn't answered. Written Dec 18, 2026 | Yes |
| `relay settings --restores everyone/affected/owner` | Who approves restores that undo someone else's work. Written Dec 18, 2026 | Yes |
| `relay mode live/review/manual` | Switch sync mode | Later (the MVP is live mode only) |
| `relay pull` / `relay publish` | Bring in Incoming changes / publish your drafts | Later |
| `relay export --git` | Export history as a git repo | Later |

## Library
**Typer**: builds CLIs from plain Python functions. Each function becomes a command, and its arguments become command-line options.

## Think about before coding
- Does `relay open` run in the **foreground** (it occupies the terminal; stop it with Ctrl+C) or detach into the background? The foreground is far simpler for the MVP.

## Written so far
| Command | What it does |
| --- | --- |
| `relay create NAME --name YOU` | Makes a project, links this folder, prints the join code. With Google sign-in on the server, the project belongs to your account (sign in first) |
| `relay join CODE --name YOU` | With Google sign-in: asks the owner and waits (checks every 4 s; Ctrl+C stops waiting, the request stays open and running it again keeps waiting). Without sign-in (testing, dev mode): joins at once. Then links this folder |
| `relay up` | Syncs this folder until Ctrl+C, then sends what's pending |
| `relay status` | The project, whether Relay is running, paused and unsent files |
| `relay resolve PATH mine/theirs` | Decides a conflict in one of your paused files |
| `relay app` | Opens Relay in the browser to do all of the above without the terminal (see `local_app.md`) |
| `relay use-server <address>` | Use this server from now on (saved in `.relay/server.json`; the installer runs it). Refused if this computer's projects are on another server |

- **Options:** `--folder` (default: here) and `--server` (default `http://127.0.0.1:8000`, or `RELAY_SERVER`).
- **`relay up` runs in the foreground.** This answers the question above: it's far simpler, and you see what's happening.
- **The folder remembers its project** in `.relay/settings.json`. The token stays in `login.json` in your home folder, never in the project.
- **One person per project per computer:** `login.json` holds one token per project. To act as several people on one computer (testing, or a demo), give each folder its own `RELAY_HOME`.
- The wiring for `relay up` is in `daemon.py`, so tests can run several folders at once.
- **Plain codes are for testing only:** a server with Google sign-in and dev mode off refuses them (403). Which way a command goes is decided by asking the server (`GET /sign-in`).
- Not built yet: choosing a combined version, and listing conflicts you're on the other side of.
