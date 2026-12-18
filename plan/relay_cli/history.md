# history.py (relay_cli)

**Status:** Written and tested (Dec 18, 2026; `tests/test_history_laptop.py`). Step 2, part 2: the laptop side of file history, snapshots and restores. The server side is `relay_server/history.py` (part 1). The `relay app` cards are part 3.

## What it is
What `relay mcp`'s `file_history` and `restore` tools and the terminal commands (`relay history`, `relay copy`, `relay restore ...`) share. The server does the work; this file:

1. **Reads a moment** the way a person or model gives it: one of a version, a time, before prompt #N, or before task #N. A time without a time zone is this computer's time (`2026-12-17 15:00`).
2. **Turns the server's answers into plain words:** a file's history, a snapshot's file list, a restore (or its preview): what goes back, what's kept or left alone and why, whose work it undoes, and who has answered.
3. **Opens a moment as a copy** (`open_copy`): writes the project, or one file, as it was into a separate folder **outside** the project. That folder isn't linked to Relay, so nothing in it syncs. Each file's content is checked against its hash.

## Rules for "open as a copy"
| Rule | Why |
| --- | --- |
| Never inside the project folder | Everything there syncs to the team |
| Never a folder that holds the project | Same reason |
| Never a folder that isn't empty | Nothing is overwritten |
| Default: next to the project, `NAME (version N)`, then `NAME (version N) 2`, ... | Easy to find, never clashes |
| Paths go through `files.project_path` | A bad path can't write outside the copy |

## Agents and restores
- `restore` without `ask` is only a preview. The tool's text tells the model to show it to its person and only call again with `ask=true` when they say so.
- An agent never approves or declines: there's no tool for it. People use `relay restore approve / decline` (and, in part 3, the app's cards).
- Briefings (`relay_server/briefing.py`, "always" group): a restore waiting for this person's OK ("tell your person; don't answer for them"), a restore that undid their work in the last 2 hours ("read those files again before editing them"), and how their own restore ended. Undoing only your own work isn't repeated back.
