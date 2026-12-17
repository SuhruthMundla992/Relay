# hooks.py

**Status:** Step C written and tested (Dec 17, 2026; `tests/test_hooks.py`): the `relay hook` command and the Claude Code adapter. The briefing and file notes reach the model since step E (Dec 17; the server side is `relay_server/briefing.py`). Other agents' adapters and `relay hooks install` come in step D (HANDOFF / `plan/shared_context.md`, "Prompts").

## What it is
The code behind `relay hook <event> --agent <name>`, the command a coding agent runs automatically when its person sends a prompt, when it edits a file, and when its turn ends. It records each prompt and what it changed, for the team (`relay_server/feed.py`).

A **hook** is a command an agent program runs automatically when a certain event happens, configured in the agent's settings. MCP tools only run when the agent *decides* to call them, so they can't reliably see your prompts. A hook can.

## The three events
| Event | Claude Code's hook | What Relay does |
| --- | --- | --- |
| `prompt` | `UserPromptSubmit` | Removes secrets (`relay_core/scrub.py`, with the project's `.env*` values), makes a new `client_id`, saves it as this conversation's current turn, and sends the prompt |
| `edit` | `PostToolUse` (Edit, Write, MultiEdit, NotebookEdit, and Bash when Claude Code lists the files it changed) | Sends the edited files, as project paths, for the current turn |
| `stop` | `Stop` | Sends "the turn finished" and forgets the turn |

An **adapter** per agent turns that agent's JSON into the same three things: which conversation (the agent's own id), the prompt's text, and the edited files. It also turns Relay's answer into that agent's output format, because they differ:
- Claude Code: on `prompt`, plain text goes into the model's context; on `edit`, only the JSON field `hookSpecificOutput.additionalContext` reaches the model; on `stop`, nothing.
- Gemini CLI: JSON only, always. Codex: nothing at all on `Stop`. (Step D; see `plan/relay_cli/hook_adapters.md`.)

Every event returns an `Outcome` with an optional note for the model, taken from the server's reply:
| Event | The server's reply | What the model sees |
| --- | --- | --- |
| `prompt` | `PromptSaved.briefing` | What teammates did that matters to this prompt (empty: nothing) |
| `edit` | `PromptLinks.note` | What the team knows about a file, only on its **first edit in this turn**, and only when there's something to say (the server decides both) |
| `stop` | (ignored) | Nothing |

**Only the reply to this hook's own item counts.** The hook first sends anything older still waiting in the outbox (from a time offline). The replies to those are thrown away: a briefing for a prompt from an hour ago is about a turn that's over, and a stale briefing is worse than none. Offline, the model simply sees nothing.

**Speed** (measured Dec 17 on this laptop, server running locally, database in Supabase): the hook starts in about 0.4 s, and the server answers a prompt in about 0.8 s, because each of its ~15 database queries is a trip to Supabase (~37 ms each). A server running next to its database answers in a fraction of that.

## How it's set up in Claude Code (until `relay hooks install` exists)
In the project's `.claude/settings.json`:
```json
{"hooks": {
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "relay hook prompt --agent claude-code", "timeout": 10}]}],
  "PostToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
                   "hooks": [{"type": "command", "command": "relay hook edit --agent claude-code", "timeout": 10}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "relay hook stop --agent claude-code", "timeout": 10}]}]
}}
```

## Which Relay session a prompt belongs to
The hook is a separate program from `relay mcp`, so it must find the session:
1. When `relay mcp` starts (or replaces) its session, it writes `.relay/mcp-<its pid>.json`: the session id, the agent's name, and the **agent process**. It removes the file as it quits.
2. The **agent process** is found by walking up parent processes, skipping helpers (Python, the `relay` launcher, shells like bash, cmd and PowerShell). The first real program is the agent (for example `claude.exe`).
3. The hook does the same walk. Exactly one note with the same agent process and agent name: that session ("matched"). None, or two or more (an app running several conversations in one process): no session id, and the server guesses.
4. Notes left by a `relay mcp` that crashed (its pid is gone) are deleted.

Why not just "the nearest common parent"? Two Claude Code windows in one terminal share the terminal as a parent, so a window without `relay mcp` would be matched to the other window's session. Stopping at the first real program avoids that.

## Rules it keeps
- **Fast.** The agent waits for every hook. It loads only the standard library and the scrubber (httpx, Pydantic and asyncio each take most of a second to load on Windows), sends with `urllib`, and gives each request 3 seconds and the whole outbox 2.5 seconds. `relay` starts at `entry.py`, which comes straight here for `relay hook` without loading the rest of the CLI. Measured: about 0.6 s, against 1.7 s through the full CLI.
- **Quiet.** stdout goes into the agent's context, so it prints only what the model should read: the briefing or the file note, or nothing. Errors go to `.relay/hook.log` (kept under 64 KB; the previous one is `hook.log.old`).
- **Never fails the agent.** Every error is caught and the exit code is always 0. Exit code 2 would block the person's prompt in Claude Code. That's also why `relay hook` reads its own arguments instead of letting Typer refuse bad ones.
- **Offline is fine.** Everything to send is saved first as `.relay/outbox-<time>-<random>.json`, then sent oldest first. If the server can't be reached, it stays and goes with the next hook. The server takes each `client_id` once, and edits and "finished" change nothing the second time, so resending is safe. Refused for good (like 422): dropped and logged. No access (401, 403) or too many tries (429): kept. Older than 7 days: dropped.
- **Safe with parallel edits.** An agent can edit several files at once, so several edit hooks can run together:
  - each outbox item is its own file, so they never overwrite each other;
  - each change to the turn file (the current prompt and its edited files) happens under a lock: a `.lock` file made with `O_EXCL`, which only one program can create. A hook waits at most 2 seconds for it, and a lock older than 10 seconds (its hook was killed) is taken over.
  - files are written whole, through a temporary file and a rename (`files.write_atomic`).
- **One form for paths.** Every path becomes a project path: relative to the project folder, with `/` (`src/app.py`). A file that exists gets its real name's case back, however the agent spelled it. On Windows, "is it the same file?" ignores case, so `src\Auth.py` and `SRC/auth.py` count as one file. Paths outside the project, or in `.relay/`, are ignored.

## Decided while building (Dec 17, 2026)
| Question | Answer |
| --- | --- |
| Event names | Relay's own (`prompt`, `edit`, `stop`), the same for every agent; the agent's hook names only appear in its config |
| Agent name | `--agent claude-code` (a key) or the display name; the prompt is stored with the display name ("Claude Code"), which `relay mcp --agent` must match |
| A prompt with no turn file (the hook was installed mid-turn) | Edits and stop are ignored until the next prompt |
| A turn that never stopped | The next prompt replaces it; turn files older than a day are deleted |
| The offline queue | The outbox here, not `offline_queue.py` (that's for file saves, which the sync engine already queues) |

## Talks to
`relay_core/scrub.py`, `config.py` (the project link and the token), `files.py` (atomic writes), `mcp_server.py` (writes the session note), and the server's prompt routes (`relay_server/feed.py`) over HTTP.
