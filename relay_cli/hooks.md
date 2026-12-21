# hooks.py

**Status:** Step C written and tested (Dec 17, 2026; `tests/test_hooks.py`): the `relay hook` command and the Claude Code adapter. The briefing and file notes reach the model since step E (Dec 17; the server side is `relay_server/briefing.py`). Step D (Dec 17): adapters for Codex, Gemini CLI, Antigravity, GitHub Copilot and Cursor, and telling agents apart by the program that started the hook. `relay connect` writes the hook settings (`connect.py`). None of the other agents has been tried for real yet (step F).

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
- The others: see the table below.

## The adapters (Dec 17, 2026; research in `plan/relay_cli/hook_adapters.md`)
| `--agent` | Shown as | prompt / edit / stop | Edited file from | What it prints | How sure |
| --- | --- | --- | --- | --- | --- |
| `claude-code` | Claude Code | `UserPromptSubmit` / `PostToolUse` / `Stop` | `tool_input.file_path`; Bash's `bashEditDiff` | prompt: plain text; edit: JSON `additionalContext` | Tried for real |
| `codex` | Codex | `UserPromptSubmit` / `PostToolUse` (`apply_patch`) / `Stop` | the `*** Update File:` (Add, Delete, Move to) lines of the patch | as Claude Code; nothing on `Stop` | Patch lines unconfirmed |
| `gemini` | Gemini CLI | `BeforeAgent` / `AfterTool` (`write_file`, `replace`) / `AfterAgent` | `tool_input.file_path` | JSON always (`{}` when there's nothing) | Field names from the tools page |
| `antigravity` | Antigravity | `PreInvocation` (prompt in `lastUserInput`) / `PostToolUse` (`write_file`, `edit_file`) / `Stop` | `toolCall.args.Path` | prompt: `injectSteps` with a `systemMessage`; else `{}`; nothing on `Stop` | Path key inferred |
| `copilot` | GitHub Copilot | `userPromptSubmitted` / `postToolUse` (`edit`, `create`) / `agentStop` | `toolArgs`: `path`, `file_path` or `filePath` (not documented) | prompt: nothing (Copilot ignores it); edit: `{"additionalContext": ...}` | Path key unconfirmed |
| `cursor` | Cursor | `beforeSubmitPrompt` / `afterFileEdit` / `stop` | `file_path` | nothing (it can't add context) | All unconfirmed |

Copilot and Cursor can't add a briefing when a prompt is sent, so their agents call the `get_briefing` tool. Where a field name isn't confirmed, the adapter tries several likely keys, and any odd input just means nothing is recorded.

**Antigravity's prompt event runs before every model call,** not once per prompt (`invocationNum` counts them; the docs don't say whether it restarts per prompt). So the turn file keeps a hash of the prompt: the same prompt again while its turn is open is the same turn, not a new prompt. Antigravity can't show a note after an edit (`PostToolUse` can only replace the tool's output), so file notes wait in the turn file and go out with the next `PreInvocation`, before the model's next call.

**Which agent is really running the hook.** Copilot also runs the hooks in `.claude/settings.json`, so one prompt could be recorded twice, once as "Claude Code". The hook walks up to the agent's program (as for session matching, below) and looks at its name: `claude`, `codex`, `cursor`, `antigravity`, `gemini`, `copilot`, or `code` (VS Code, so Copilot). If it's another agent's program, the hook does nothing: that agent's own hooks record the prompt. If the name is unknown (a CLI running under `node`), it trusts `--agent`. `relay mcp` uses the same check for the name on the board, because VS Code reads Claude Code's `.mcp.json`.

**Checking unconfirmed field names.** Create an empty `.relay/save-payloads` file and every hook saves what the agent sent in `.relay/payloads/` (the newest 50). Prompts are saved as typed, secrets and all, so turn it on only to test, and delete the folder after.

Every event returns an `Outcome` with an optional note for the model, taken from the server's reply:
| Event | The server's reply | What the model sees |
| --- | --- | --- |
| `prompt` | `PromptSaved.briefing` | What teammates did that matters to this prompt (empty: nothing) |
| `edit` | `PromptLinks.note` | What the team knows about a file, only on its **first edit in this turn**, and only when there's something to say (the server decides both) |
| `stop` | (ignored) | Nothing |

**Only the reply to this hook's own item counts.** The hook first sends anything older still waiting in the outbox (from a time offline). The replies to those are thrown away: a briefing for a prompt from an hour ago is about a turn that's over, and a stale briefing is worse than none. Offline, the model simply sees nothing.

**Speed** (measured Dec 17 on this laptop, server running locally, database in Supabase): the hook starts in about 0.4 s, and the server answers a prompt in about 0.8 s, because each of its ~15 database queries is a trip to Supabase (~37 ms each). A server running next to its database answers in a fraction of that.

## How it's set up in Claude Code
`relay connect claude-code` (or the relay app's Connect button) writes this into the project's `.claude/settings.json`, keeping every other setting and hook. Claude Code runs it only once you trust the folder:
```json
{"hooks": {
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "relay hook prompt --agent claude-code", "timeout": 15}]}],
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
5. **A prompt sent while `relay mcp` is still starting** (Dec 18, 2026). Starting a session takes a second or two, so a prompt given on the agent's command line (`claude "fix the login page"`) used to find no session and get no briefing. Now `relay mcp`'s very first act, in `entry.py` before the slow imports, is a "starting" note (no session yet). A prompt hook that finds one for its own agent process waits up to 3 seconds for the session, checking every tenth of a second. With no `relay mcp` starting, it doesn't wait at all. A "starting" note older than 15 seconds (stuck, or the server can't be reached) isn't waited on. If the agent sends the prompt before it has even launched `relay mcp`, there's no note to find; in a real Claude Code run it launched `relay mcp` first.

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
- **One form for paths.** Every path becomes a project path: relative to the project folder, with `/` (`src/app.py`). A `\` is turned into `/` on every system (a Windows path sent to a Linux laptop would otherwise be one odd file name, and the server would refuse the whole batch). A file that exists gets its real name's case back, however the agent spelled it. On Windows, "is it the same file?" ignores case, so `src\Auth.py` and `SRC/auth.py` count as one file. Paths outside the project, or in `.relay/`, are ignored.

## Decided while building (Dec 17, 2026)
| Question | Answer |
| --- | --- |
| Event names | Relay's own (`prompt`, `edit`, `stop`), the same for every agent; the agent's hook names only appear in its config |
| Agent name | `--agent claude-code` (a key) or the display name; the prompt is stored with the display name ("Claude Code"), which `relay mcp --agent` must match |
| A prompt with no turn file (the hook was installed mid-turn) | Edits and stop are ignored until the next prompt |
| A turn that never stopped | The next prompt replaces it; turn files older than a day are deleted |
| A prompt sent while the agent is still working (Dec 18) | Claude Code adds it to the running turn: the same `prompt_id`, and one `Stop` for both. So a new prompt first sends "finished" for the prompt still open in that conversation; otherwise the earlier one stayed open for good (found in the manual two-window test). Sending "finished" twice is harmless: the server keeps the first |
| The offline queue | The outbox here, not `offline_queue.py` (that's for file saves, which the sync engine already queues) |
| Outbox order when the clock doesn't move | Each new item is numbered after the newest one waiting. Windows' clock can give two quick items the same time, and an edit sent before its prompt is refused |
| Claude Code's `FileChanged` event | Not used. It fires for any change to a watched file, including teammates' changes that Relay's sync writes into the folder, so it can't say which changes this prompt made. Shell edits that `bashEditDiff` misses still link to the prompt through synced changes (`feed.link_change`) |
| Prompt hook timeout | 15 s (Claude Code's default is 30, and a timed-out hook's output is lost); edit and stop 10 s |
| Which session runs the turn, at an edit and the turn's end (Dec 20) | The hooks send the session they find then (`session_id`, optional). The session found at the prompt can be gone (Grok Build's first MCP server only lists its tools), and the server moves the prompt to this one. Nothing is sent when it's unclear |
| Claiming before the first edit (Dec 20) | An agent briefed at its first tool call also gets one line there, once a turn, briefing or not: post a task and claim files before editing (`CLAIM_FIRST`). The server's reminder comes only after an unclaimed edit; in the two-computer test Grok edited without a task, so its teammate saw a changed file and no reason. Left out when the first tool call is already an edit |
| An agent that drops the prompt hook's output (Dec 20) | Grok Build: the briefing waits in the turn file and goes out after the turn's first tool call (`brief_later`), so the agent has it before its first edit. Its after-tool hook runs for every tool, with no files for tools that aren't edits. A new prompt drops a briefing never shown |

## Talks to
`relay_core/scrub.py`, `config.py` (the project link and the token), `files.py` (atomic writes), `mcp_server.py` (writes the session note), and the server's prompt routes (`relay_server/feed.py`) over HTTP.

**Faster start (Dec 21, 2026):** hooks load slow modules only where they're used (`urllib` for sending, `hashlib` and the scrubber for prompts, `tempfile` for writing), and `hooks.py` writes its small classes out because `dataclasses` loads `inspect`. A shell command that edits nothing went from 0.59 s to 0.29 s. Hooks that send something are about as before (0.8 to 1 s here with a local database): loading `urllib` and asking the server is most of it. A test checks that starting a hook loads none of the slow ones.
