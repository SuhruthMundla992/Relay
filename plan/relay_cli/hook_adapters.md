# Hook adapters: what each agent sends `relay hook`

**Status:** Research for step D (and the Claude Code adapter in step C), Dec 17, 2026. Read from each agent's official docs. Pages are long and change often, so each fact is marked:
- **Confirmed:** read word for word in the docs.
- **Docs summary:** from the docs, but from a summary of the page rather than its exact text. Probably right; check by logging a real payload.
- **Unconfirmed:** not found in the docs. **Log a real payload (write stdin to a file) before relying on it.**

## Second check (Dec 17, 2026): what changed
Every claim was re-read against the official pages (Claude Code, Codex, Copilot CLI, Gemini CLI, Antigravity; Cursor and Windsurf still unreachable). Rows below are corrected in place. The findings that matter most for Relay:
1. **Claude Code's `bashEditDiff` isn't always there.** It's in public beta, "best effort", and only recorded when the `bashEditDiffEnabled` setting is on, or in auto and bypass-permissions modes. `createdFiles` and `deletedFiles` need v2.1.335. So in a normal session, files changed by shell commands are often **not** reported by the edit hook. Synced changes still link through `feed.link_change`, so nothing is lost, only the "this prompt edited it" link. Claude Code also has a **`FileChanged`** event for files changed outside Edit/Write: worth looking at in step D.
2. **Claude Code's `UserPromptSubmit` times out after 30 seconds by default** (not 600), and a timed-out hook's context is thrown away. Fine for us (the hook takes about 2 s), but set `timeout` explicitly.
3. **Claude Code holds back every hook until the folder is trusted** (interactive sessions). A new project folder needs trusting once, or the hooks silently don't run.
4. **Antigravity *can* give the briefing at prompt time.** `PreInvocation` receives the latest prompt as `lastUserInput` (a field on every event) and can return `injectSteps` with a `systemMessage`, "an out-of-band system instruction for the agent". So Antigravity is like Claude Code, not like Copilot.
5. **Gemini CLI was only replaced for unpaid and Google One users.** Paid and API-key users may still have Gemini CLI, so both adapters may be needed.
6. **Copilot's `sessionEnd` also fires on `/clear`**, its hooks load only when the CLI starts, and its default timeout is 30 seconds.
7. **Codex's patch format isn't in its docs.** The `*** Update File:` lines are still unconfirmed: log a real payload.

**Rule for every adapter:** parse defensively. Missing keys, extra keys, and paths with backslashes must never make the hook fail. On anything unexpected, exit 0 and print nothing.

## Corrections to the table in `HANDOFF.md` and `plan/shared_context.md`
1. **GitHub Copilot:** the end of each turn is **`agentStop`**, not `sessionEnd` (which fires once when the whole session ends). **Copilot also can't add context at prompt time:** `userPromptSubmitted` output is ignored for command hooks. So Copilot gets its briefing through the `get_briefing` tool, like Cursor.
2. **Gemini CLI:** both Gemini pages carry a banner saying **Gemini CLI was replaced by Antigravity CLI on June 18, 2026**. The hook system below is Gemini CLI's; check whether Antigravity CLI kept it before writing this adapter.
3. **Windsurf:** its docs now redirect to `docs.devin.ai` (Windsurf has become part of Devin). The Cascade hook details (`pre_user_prompt`, `post_write_code`, the "response finished" hook) **couldn't be found** there. The Devin CLI uses Claude Code's hook format instead (see below). Treat Windsurf as unconfirmed until someone finds the current Cascade hooks page.
4. **Cursor:** `cursor.com/docs/hooks` now redirects to a page on a different site (`docs.grok.com`), which wasn't followed. Cursor's field names below come from community write-ups only: all **unconfirmed**.

## A useful shortcut: Claude Code's format is spreading
These read hooks from **`.claude/settings.json`** in Claude Code's format:
- **GitHub Copilot CLI** (Docs summary: it lists `.claude/settings.json` and `.claude/settings.local.json` among its hook files);
- **Devin CLI** (Docs summary: it reads `.claude/settings.json`, and its events and payloads match Claude Code's: `UserPromptSubmit`, `PostToolUse`, `Stop`, `hookSpecificOutput.additionalContext`).

**Codex's format is also almost the same as Claude Code's** (same event names, `hookSpecificOutput.additionalContext`, the same nesting). So one Claude-style adapter can serve Claude Code, Codex and Devin. It only needs `--agent` for the name and small differences in how edited files are found. Copilot reading `.claude/settings.json` raises a question: if a person uses both Claude Code and Copilot, the same hook may run for both. So the hook should take the agent name from `--agent`, and `relay hooks install` should give Copilot its own `.github/hooks/relay.json`. That needs testing.

## Claude Code
| What | Details | How sure |
| --- | --- | --- |
| Config | `.claude/settings.json` (shared with the team), `.claude/settings.local.json` (just you), `~/.claude/settings.json`. Format: `{"hooks": {"PostToolUse": [{"matcher": "Edit\|Write", "hooks": [{"type": "command", "command": "...", "timeout": 10}]}]}}`. `timeout` is in seconds. Defaults: 600 for most command hooks, **30 for `UserPromptSubmit`**. Set about 5–10. **Hooks are held back until the folder is trusted** (interactive sessions; from every settings file, even `~/.claude`) | Confirmed |
| Every event's input | `session_id`, `transcript_path`, `cwd`, `hook_event_name` on every event. `permission_mode` only on some ("Not all events receive this field"). Inside subagents also `agent_id`, `agent_type` | Confirmed |
| Prompt sent | `UserPromptSubmit`; the prompt is in `prompt` | Confirmed |
| Adding context | Plain stdout on exit 0 is added to Claude's context. Or JSON: `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "..."}}`. Exit 2 blocks the prompt (never do that). Plain stdout and `additionalContext` are each capped at 10,000 characters | Confirmed |
| File edited | `PostToolUse` with `tool_name` `Edit` or `Write`; the path is `tool_input.file_path`, **always absolute, with backslashes on Windows**. Turn it into a project path. It does **not** fire when a Bash command rewrites a file; Claude Code has a `FileChanged` event for that | Confirmed |
| Shell edits | For `Bash`, `tool_response.bashEditDiff` lists `changedFiles` (v2.1.269+), `createdFiles`, `deletedFiles` (v2.1.335+), plus `files`, `moreFiles`, `unavailable`, `skipped`, `shared`. **Public beta, "best effort", and only recorded with the `bashEditDiffEnabled` setting or in auto / bypass-permissions modes** | Confirmed |
| Turn ended | `Stop`; also `stop_hook_active`, `last_assistant_message`, `background_tasks`, `session_crons`. Print nothing | Confirmed |
| Environment | Hooks run in the current directory with Claude Code's environment, and get `CLAUDE_PROJECT_DIR`. **stdio MCP servers get `CLAUDE_PROJECT_DIR` too** | Confirmed |
| Session matching | Claude Code doesn't say whether hooks and MCP servers have the same parent process, or whether MCP servers get the `session_id` (neither is on the page). So the parent-process plan still stands; step C built it. In worktrees `CLAUDE_PROJECT_DIR` stays at the start folder while `cwd` follows Claude | Not in the docs |
| Windows | The docs show running PowerShell scripts through `"command": "powershell.exe"` with `"args": [...]`, or `"shell": "powershell"`. Without Git Bash, shell-form hooks run in PowerShell. For us, `relay hook prompt --agent claude-code` is a plain command on PATH | Confirmed |

## OpenAI Codex
| What | Details | How sure |
| --- | --- | --- |
| Config | `.codex/hooks.json` (project, **only once the project is trusted**), `$CODEX_HOME/hooks.json` (user, usually `~/.codex`), `%ProgramData%\OpenAI\Codex\hooks.json` (Windows) or `/etc/codex/hooks.json`, or inline `[hooks]` in `config.toml`. The nesting looks like Claude Code's (the docs don't compare them). `timeout` in seconds: 600 by default, 1 for `SessionEnd` and `Interrupt`. Hooks are on by default (`[features] hooks = false` turns them off) | Confirmed |
| Trust | Codex runs a hook only after the person reviews and trusts that exact definition; it's keyed to a hash, so a changed hook is skipped until trusted again. `relay hooks install` should say so | Confirmed |
| Every event's input | `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model` (not on `SessionEnd`); turn events also have `turn_id` | Confirmed |
| Prompt sent | `UserPromptSubmit`; `prompt`, `turn_id`. Plain stdout is added as extra developer context; or `hookSpecificOutput.additionalContext` | Confirmed |
| File edited | `PostToolUse`. Edits report **`tool_name: "apply_patch"`** (matchers `Edit` and `Write` are aliases), and the input is in **`tool_input.command`**. The docs don't describe the patch text: the `*** Add File:` / `*** Update File:` / `*** Delete File:` / `*** Move to:` lines come from Codex's known patch format. Plain stdout is ignored here | Confirmed (patch line format: from Codex's source, below) |
| Turn ended | `Stop`; `turn_id`, `stop_hook_active`, `last_assistant_message` (may be null). **Plain text output is invalid for Stop** (it expects JSON on exit 0), so print nothing at all | Confirmed |
| Environment | Hooks run with the session's `cwd` as their working directory | Confirmed |

**Checked against Codex's source code (Dec 18, 2026, github.com/openai/codex, `codex-rs/`), since there's no subscription to run it. Relay's adapter needed no changes:**
- Inputs (`hooks/src/schema.rs`): `UserPromptSubmit` sends `session_id`, `turn_id`, `cwd`, `prompt` (plus `transcript_path`, `model`, `permission_mode`); `PostToolUse` sends `tool_name`, `tool_input`, `tool_response`, `tool_use_id`, `cwd`; `Stop` sends `stop_hook_active`, `last_assistant_message`.
- Edits (`core/src/tools/handlers/apply_patch.rs`): `tool_name` is `apply_patch` and `tool_input` is `{"command": "<the raw patch text>"}`, a plain string. `Write` and `Edit` are matcher aliases (`core/src/tools/hook_names.rs`).
- Patch headers (`apply-patch/src/parser.rs`): `*** Begin Patch`, `*** Add File: `, `*** Delete File: `, `*** Update File: `, `*** Move to: `, `*** End Patch`. Exactly what Relay's `PATCH_FILE` pattern reads.
- Hook entries (`protocol/src/hooks.rs`): `{"type": "command", "command": ..., "timeout": <seconds>}`; also `commandWindows`, `async`, `statusMessage`, `onFailure`. Replies are strict (unknown fields refused): `hookSpecificOutput.hookEventName` and `.additionalContext`, as Relay prints. A long `additionalContext` (over about 2,500 tokens) is moved to a file; Relay's briefings are well under that.
- Not checked without running it: trusting the project and reviewing the hooks the first time, and how it runs `relay hook` on Windows.

**Then tested for real (Dec 18, 2026, step F, Codex 0.179 on Windows, free ChatGPT account, model `gpt-6-luna`, Windows sandbox on):** prompts, edits (`apply_patch` with `*** Add File:` / `*** Update File:`), turn ends and Relay's MCP tools all worked, and the briefing reached the model (it followed two of a teammate's decisions, one posted mid-test). Two fixes came out of it:
1. **Codex reads any hook output starting with `{` or `[` as JSON** (`looks_like_json` in `hooks/src/engine/output_parser.rs`), and Relay's briefings start with `[Relay 12:00 UTC]`. Plain text was refused ("hook returned invalid user prompt submit JSON output") and the briefing lost. Relay now always answers Codex's prompt hook as `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ...}}`.
2. **Codex starts MCP servers with only a short list of environment variables** (`WINDOWS_CORE_ENV_VARS` in `protocol/src/shell_environment.rs`: `PATH`, `USERPROFILE`, `APPDATA`... ; Unix: `HOME`, `PATH`...). `USERPROFILE` is enough for Relay's normal login, but `RELAY_HOME` (one computer acting as several people) was dropped, so `relay mcp` couldn't start. Relay's Codex config now adds `env_vars = ["RELAY_HOME"]`.
- Hooks run outside Codex's sandbox (`hooks/src/engine/command_runner.rs`), through `cmd /C`, with the environment Codex's background service (`codex app-server --managed-daemon`) started with. Changing a variable like `RELAY_HOME` needs that service stopped first.
- First run: Codex asks to set up its Windows sandbox, to trust the project (it reads `.codex/` only in trusted projects) and to review Relay's hooks (keyed to their text, so a changed hook asks again).

## Cursor
| What | Details | How sure |
| --- | --- | --- |
| Docs | Checked again Dec 17: `cursor.com/docs/hooks` and `/docs/agent/hooks` still redirect to another company's site (`docs.grok.com`), and `docs.cursor.com/agent/hooks` ends there too. Not followed. **Everything below is still unconfirmed** | — |
| Config | `.cursor/hooks.json` (project), `~/.cursor/hooks.json` (user). Format: `{"version": 1, "hooks": {"beforeSubmitPrompt": [{"command": "..."}]}}`. Project hook commands run from the project root | Unconfirmed (community examples) |
| Prompt sent | `beforeSubmitPrompt`; `prompt`, `attachments`, `workspace_roots`, `hook_event_name`. It can block (`{"continue": false}`) but **can't add context**: briefings go through `get_briefing` | Unconfirmed |
| File edited | `afterFileEdit`; the edited file's path (`file_path`) and the edits, plus `workspace_roots` | Unconfirmed |
| Turn ended | `stop` | Unconfirmed |
| Known problems | Forum reports: the Cursor CLI (`cursor-agent`) doesn't send every event; user-level hooks don't run in cloud agents | Unconfirmed |

## Gemini CLI (now Antigravity CLI: see correction 2)
| What | Details | How sure |
| --- | --- | --- |
| Who still has it | The banner says Gemini CLI was replaced by Antigravity CLI on June 18, 2026 **for unpaid-tier and Google One users**. Nothing says paid or API-key users lost it, so they may still be on Gemini CLI | Confirmed (banner) |
| Config | Hooks live in `settings.json` under `hooks`. The file locations (`.gemini/settings.json`, `~/.gemini/settings.json`, `/etc/gemini-cli/settings.json`) aren't on the hooks reference page (Dec 9, 2026 version). Format: `{"hooks": {"AfterTool": [{"matcher": "write_file\|replace", "hooks": [{"name": "relay", "type": "command", "command": "...", "timeout": 5000}]}]}}`. **`timeout` is in milliseconds** (default 60000) | Confirmed (timeout); locations: from Gemini's settings docs, not rechecked |
| Trust | Project hooks are fingerprinted; a new or changed hook warns the person before it runs | Confirmed |
| Every event's input | `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `timestamp` | Confirmed |
| Prompt sent | `BeforeAgent`; `prompt`. Context: `{"hookSpecificOutput": {"hookEventName": "BeforeAgent", "additionalContext": "..."}}` ("appended to the prompt for this turn only") | Confirmed |
| stdout | **Must be JSON only.** Any plain text breaks parsing. So the Gemini adapter prints `{}` or the JSON above, never plain text | Confirmed |
| File edited | `AfterTool`; `tool_input` holds "the original arguments". The tool names (`write_file`, `replace`) and the `file_path` key come from the tools reference page, not the hooks page | Confirmed (first pass, tools page); log a real payload |
| Turn ended | `AfterAgent`, "once per turn after the model generates its final response"; `prompt`, `prompt_response`, `stop_hook_active` | Confirmed |
| Environment | `GEMINI_PROJECT_DIR`, `GEMINI_SESSION_ID`, `GEMINI_CWD`, and `CLAUDE_PROJECT_DIR` (an alias). Not on the current hooks reference page | First pass only |

## GitHub Copilot (CLI and cloud agent)
| What | Details | How sure |
| --- | --- | --- |
| Config | `.github/hooks/*.json` in the repo; `~/.copilot/hooks/` (`%USERPROFILE%\.copilot\hooks\` on Windows); `.claude/settings.json` and `.claude/settings.local.json` (see the shortcut above); also a `hooks` field in `.github/copilot/settings.json`, `~/.copilot/settings.json`, plugins and policy folders. Format: `{"version": 1, "hooks": {"postToolUse": [{"type": "command", "bash": "...", "powershell": "...", "timeoutSec": 10}]}}`. `command` is the cross-platform fallback. Default timeout 30 s. **Hook settings load only when the CLI starts** | Confirmed |
| Every event's input | `sessionId`, `timestamp` (Unix milliseconds), `cwd` (camelCase). Using PascalCase event names switches to a snake_case form (`session_id`, `tool_input`, `timestamp` as an ISO string) | Confirmed |
| Prompt sent | `userPromptSubmitted`; `prompt`. **Output is dropped for command hooks: it can't add context** (`modifiedPrompt` is SDK-only) | Confirmed |
| File edited | `postToolUse`; `toolName` is the tool that ran (`edit` and `create` among many: `bash`, `view`...); `toolArgs` is typed `unknown` and **the path key isn't documented**. Log a real payload first | Confirmed (path key: not in the docs) |
| Turn ended | **`agentStop`**: "the main agent finishes a turn"; `transcriptPath`, `stopReason` (always `end_turn`), `stop_hook_active`. `sessionEnd` fires at quit **and on `/clear`** | Confirmed |
| stdout | One final JSON object (progress lines are stripped first), or the output is ignored | Confirmed |
| Cloud agent | Only `.github/hooks/*.json` loads; only `bash` (or `command`) runs; working directory `/workspace` (or `/root`); files written by hooks are thrown away when the job ends. So the cloud agent can't keep an offline queue or a session file, and `relay` must be installed in its environment. Probably out of scope for now | Confirmed |

## Windsurf (now part of Devin): see correction 3
| What | Details | How sure |
| --- | --- | --- |
| Cascade hooks | Names from earlier searches: `pre_user_prompt` (can block, exit 2), `post_write_code` (`tool_info.file_path`), and a "response finished" hook named `post_cascade_response` or `post_cascade_response_with_transcript`. Config `.windsurf/hooks.json` or `~/.codeium/windsurf/hooks.json`. **Checked again: the old Windsurf hooks page now leads to a Devin overview that mentions none of these**; it says project hooks go in `.devin/hooks.v1.json` and user hooks under `hooks` in `~/.config/devin/config.json` (`%APPDATA%\devin\config.json` on Windows). So Windsurf's Cascade may now use Devin's hooks | Unconfirmed |
| Devin CLI | Reads `.devin/hooks.v1.json` (recommended; the file is the hooks object itself) and picks up existing hooks in `.claude/` folders. Events include `UserPromptSubmit`, `PostToolUse`, `Stop`, `PreToolUse`, `SessionStart`, `SessionEnd`. Input has `hook_event_name`, `tool_name`, `tool_input`, `session_id`, `prompt_id` (the docs don't say it matches Claude Code's). `hookSpecificOutput.additionalContext` works on `UserPromptSubmit`, `SessionStart`, `PostToolUse`. Sets `DEVIN_PROJECT_DIR` | Confirmed |

## Grok Build (xAI)
Checked Dec 20, 2026 against Grok Build 2.0.25 on Windows (its own docs in `~/.grok/docs/user-guide/10-hooks.md`, then real payloads from `grok -p` runs).
| What | Details | How sure |
| --- | --- | --- |
| Program | Installs to `~/.grok/bin/` as `grok.exe` and `agent-host.exe` (the same program); `running_agent` knows both names | Confirmed |
| Config | Hooks in `.grok/hooks/*.json` (Relay writes `.grok/hooks/relay.json`), Claude Code's layout, `timeout` in seconds. MCP servers in `.grok/config.toml` (`[mcp_servers.relay]`, like Codex). Project hooks and MCP servers run only once the folder is trusted (`/hooks-trust`, `--trust`, stored in `~/.grok/trusted_folders.toml`) | Confirmed |
| Reads other agents' files | Also runs hooks from `.claude/settings.json` and matcher groups in `.cursor/hooks.json`, and loads MCP servers from `.mcp.json` (`.grok/config.toml` wins on the same name). Relay's Claude Code hook does nothing when Grok runs it, and `relay mcp` names itself after the program that started it | Confirmed (docs) |
| Fields | camelCase (`sessionId`, `cwd`, `workspaceRoot`, `toolName`, `toolInput`, `promptId`) plus Claude's snake_case copies (`session_id`, `tool_name`, `tool_input`). Env: `GROK_SESSION_ID`, `GROK_WORKSPACE_ROOT` | Confirmed (payloads) |
| Prompt | `UserPromptSubmit`, text in `prompt`. **Its output never reaches the model** ("an allowing hook's stdout / additionalContext is discarded") | Confirmed (payloads, and a test word the model never saw) |
| File edited | `PostToolUse` with Grok's own tool names: `search_replace` (path in `toolInput.file_path`), `hashline_edit`, `write`. Reads come as `read_file` with `target_file`. Its transcript shows other names (`StrReplace`, `Read`), but hooks get Grok's. `hookSpecificOutput.additionalContext` reaches the model | Confirmed (payloads, test number the model saw) |
| Tool approval | Grok can ask before (or block) each Relay tool call, and remembers "always allow" per folder. In the Dec 20 test its agent tried to post a task and Grok blocked it, which looked from the server like it had skipped Relay. Each person allows Relay's tools themselves: "always allow", or `allow = ["MCPTool(relay__*)"]` under `[permission]` in `~/.grok/config.toml`. `relay connect grok` says so; Relay never writes it | Confirmed (docs); why that call was blocked: a guess |
| MCP server started twice | When a session starts, Grok launches the MCP server once only to read its tools (`initialize`, `tools/list`, then closed), and the real one when the prompt starts running. The prompt hook matched the first; the server now moves a prompt off an ended session at its edit or turn end (`feed._relink`) | Confirmed (a logging MCP server, Dec 20) |
| Turn end | `Stop` with `reason: "end_turn"`; another `Stop` with `reason: "shutdown"` when Grok closes (harmless: no turn is open then). An interrupt fires `StopCancelled` instead; the next prompt closes that turn | Confirmed (payloads) |

**How Relay briefs Grok (decided Dec 20):** since the prompt hook can't add context, the prompt's briefing waits in the turn file, and Relay's `PostToolUse` hook (on every tool, no matcher) hands it over after the turn's first tool call, usually a read, so before the first edit. A new prompt drops a briefing that was never shown. In the test the briefing arrived word for word after the first tool call, and the agent then posted a task and claimed the file before editing (without it, it edited first and claimed after Relay's reminder). Cost: Relay's hook runs after every tool call (most do nothing).

## What this means for the adapters
| Agent | Prompt hook adds the briefing? | Finding the edited file | Notes |
| --- | --- | --- | --- |
| Claude Code | Yes (plain stdout) | `tool_input.file_path` (absolute) + `bashEditDiff` | Build first (step C) |
| Codex | Yes (plain stdout) | Parse `apply_patch` text in `tool_input.command` | Print nothing on Stop |
| Gemini CLI | Yes (JSON only) | `tool_input.file_path` (log a payload) | stdout must always be JSON; paid users may still have it |
| Antigravity | Yes (`PreInvocation` → `injectSteps` `systemMessage`; prompt in `lastUserInput`) | `toolCall.args.Path` for `write_file` and `edit_file` (confirmed by real payloads, Dec 18) | End of turn: `Stop`; timeouts in seconds |
| Copilot CLI | **No**: use `get_briefing` | `toolArgs`: check a real payload | End of turn is `agentStop` |
| Cursor | **No**: use `get_briefing` | `file_path`: check a real payload | Docs unreachable |
| Windsurf / Devin | Devin CLI: yes (Claude format) | Devin: as Claude Code | Cascade: unconfirmed |
| Grok Build | **No**: the briefing comes after the first tool call instead | `toolInput.file_path` for `search_replace` (confirmed) | Its after-tool hook runs for every tool |

## Research (not decided): giving an agent a file's context when it edits that file
**Why:** `recall` is a tool the model chooses to call, so it can be skipped. An agent moving on to new files may then miss older notes about them (a teammate's result, a decision). Hooks run whether the model likes it or not. The question: can an edit hook hand the agent "what the team knows about this file"? **Nothing here is decided;** the user asked for research only (Dec 17, 2026).

There are two ways a hook could do it:
- **After:** let the edit happen, and attach a note that the model reads together with the edit's result.
- **Before:** refuse the *first* edit of a file (only when there's something it should know), with the note as the reason. The model reads it, then makes the edit again.

What each agent allows:
| Agent | "Before" hook adds a note without refusing? | Refusal reason shown to the model? | "After" hook adds a note? | How sure |
| --- | --- | --- | --- | --- |
| Claude Code | Yes (`PreToolUse` `additionalContext` with `permissionDecision: "allow"`), but it arrives "alongside the tool result", so the model reads it **after** the edit anyway | Yes: a `deny` reason is "shown to Claude" | Yes (`PostToolUse` `additionalContext`, "alongside the tool result") | Confirmed |
| Codex | Yes (`PreToolUse` `additionalContext`, "model-visible without blocking") | Not stated (and `PreToolUse` doesn't support `ask`) | Yes (`PostToolUse` `additionalContext`, "added as extra developer context") | Confirmed |
| Gemini CLI | No (`BeforeTool` has no `additionalContext`) | Yes: sent "as a tool error, allowing it to respond or retry" | Yes (`AfterTool` `additionalContext`, "appended to the tool result") | Confirmed |
| Antigravity CLI | Its hooks are **different from Gemini CLI's** (see below). `PreToolUse` has `decision` and `reason`; no note field. But `PreInvocation` (before each model call) can add a `systemMessage` | Yes: `reason` is "shown to the agent or to you" | No (`PostToolUse` can only replace the output, `overwriteResult`) | Confirmed |
| GitHub Copilot CLI | No (`preToolUse` only allows, denies, asks, or changes the arguments) | Yes: "Reason shown to the agent" | Yes (`postToolUse` `additionalContext`, "appended to textResultForLlm", 10 KB cap across hooks) | Confirmed |
| Cursor | Unknown (docs unreachable) | Unknown | `afterFileEdit` probably can't | Unconfirmed |

Plain stdout from Claude Code's `PreToolUse` and `PostToolUse` does **not** reach the model; it must be the JSON `additionalContext` field.

**What this means:**
1. **"After" works in most agents** (Claude Code, Codex, Gemini CLI, Copilot). It's cheap: nothing is printed when there's nothing to say, and only the first edit of each file per turn gets a note. The catch: that first edit has already happened when the model reads the note. It can fix things straight away, but the first edit itself may miss something.
2. **True "before" is only possible by refusing the first edit** (Claude Code, Gemini CLI, Copilot; maybe Codex). That costs one wasted edit attempt per new file. For a big edit that's a lot of tokens, because the model writes the whole edit again. A refusal could also confuse the model unless the message says plainly "not an error: read this, then make the same edit again". Refuse only when there's something worth knowing.
3. **Even Claude Code's non-refusing "before" note is read after the edit,** so it's no better than "after".
4. **No agent lets a hook add text before an edit without refusing it.** So a guaranteed "before" means refusing, or relying on the claim answer (a claim comes before the edits).

**Options to choose between later:**
| Option | Skippable? | Cost | Works in |
| --- | --- | --- | --- |
| Context in the claim's answer | Yes, if the agent skips claiming | Low | All agents |
| "After" note on the first edit of a file | No | Low | Claude Code, Codex, Gemini CLI, Copilot |
| Refuse the first edit when there's context | No | One repeated edit per new file with context | Claude Code, Gemini CLI, Copilot (Codex unclear) |
| Claim answer + "after" note together | Only partly: the note is the safety net | Low | As above |

### Antigravity CLI (replaced Gemini CLI for unpaid and Google One users on June 18, 2026)
Its hooks are not Gemini CLI's (from `antigravity.google/docs/hooks/`, confirmed):
- Config: `.agents/hooks.json` (workspace), `~/.gemini/config/hooks.json` (global). Hooks in the old `settings.json` aren't loaded.
- Events: `SessionStart`, `PreInvocation`, `PostInvocation`, `PreToolUse`, `PostToolUse`, `Stop`. Fields are camelCase.
- Tools: `run_command`, `read_file`, `write_file`, `edit_file`...
- `PreToolUse` output: `decision` (`allow`, `auto_approve`, `deny`, `ask`, `force_ask`, `deny_unless_prior_grant`), `reason`, `overwrite` (merges into `toolCall.args`), `permissionOverrides`. `PostToolUse`: `overwriteResult` only.
- Default timeout 30 seconds. Hooks fail open on errors (except organization-required `PreToolUse` hooks).
- **`PreInvocation`** (checked Dec 17): receives `invocationNum`, `initialNumSteps` and the common fields; the prompt is the common field **`lastUserInput`**, "the most recent user prompt". It **can add context**: `injectSteps` with a `systemMessage`. `SessionStart` and `PostInvocation` can too. `PostInvocation` fires after every model call (several per turn); **`Stop`** "fires when the execution loop terminates" (`terminationReason`) and is the end of the turn.
- Edited file: `edit_file` takes `Path`, `Target`, `Replacement`, so the path is `toolCall.args.Path` (capital P; confirmed by a real payload, below). Matchers are exact: older names like `write_to_file` aren't renamed.
- Windows: `cmd.exe` runs the hook command, so it can't run shell scripts directly (a plain `relay hook ...` command is fine).
- Trust: the Antigravity app blocks hooks in Restricted Mode until every folder is trusted; the CLI docs don't say.

**Tested for real (Dec 18, 2026, step F, `agy` CLI on Windows, free personal Google account, payloads saved with `.relay/save-payloads`): everything above is confirmed and Relay's adapter needed no changes.**
- `PreInvocation`: `lastUserInput`, `conversationId`, `workspacePaths`, `cwd`, `invocationNum`, `initialNumSteps`, `modelName`, `transcriptPath`. It fired 4 to 10 times per prompt (before each model call); Relay counted each prompt once.
- `PostToolUse`: `toolCall.name` is `write_file` (new file; args `Path`, `Content`) or `edit_file` (existing file; args `Path`, `Target`, `Replacement`). The path is `toolCall.args.Path`, a full Windows path. Antigravity's own migration guide maps Claude Code's `Edit`/`MultiEdit` to `edit_file` and `Write` to `write_file`.
- `Stop`: `terminationReason` (`NO_TOOL_CALL` at the end of a turn), `fullyIdle`, `executionNum`, `continuationActive`, `error`.
- Results: 3 prompts matched to the agent's session and finished; the briefing (a teammate's decision) reached the model before it answered and it followed it; both edits linked to their prompts and synced versions; the agent used Relay's tools (posted a task, claimed the file, finished with a result, which released the claim). `.agents/hooks.json` and `.agents/mcp_config.json` stayed personal (not synced).
- **MCP approvals:** Antigravity asks before every MCP tool call by default ("Ask"); approving on the card only lasts the turn. A person who trusts Relay adds `"mcp(relay/*)"` to `permissions.allow` in `~/.gemini/antigravity-cli/settings.json` (keep `"mcp(relay/restore)"` in `permissions.ask` if they want restores to still ask). There's no project-level permissions file. Relay tells people this when they connect Antigravity; it doesn't change the file itself (decided Dec 18). Source: https://antigravity.google/docs/permissions.md

## Sources
- Claude Code: https://code.claude.com/docs/en/hooks
- Codex: https://developers.openai.com/codex/hooks (redirects to https://learn.chatgpt.com/docs/hooks)
- Gemini CLI: https://geminicli.com/docs/hooks/reference/ and https://geminicli.com/docs/reference/tools/
- Antigravity CLI: https://antigravity.google/docs/hooks/ and https://antigravity.google/docs/cli/gcli-migration/
- GitHub Copilot: https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-hooks-reference
- GitHub Copilot (also): https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/use-hooks
- Windsurf / Devin: https://docs.windsurf.com/windsurf/cascade/hooks (redirects to https://docs.devin.ai/desktop/cascade/hooks), https://docs.devin.ai/cli/extensibility/hooks/overview.md
- Cursor: https://cursor.com/docs/hooks (redirects off-site; not read)
