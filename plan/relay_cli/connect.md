# relay_cli/connect.py

**Status:** Written and tested (Dec 17, 2026; `tests/test_connect.py`). The MCP part was built on branch `app-team` (used by the relay app's "Connect my coding agent" option and the project panel's Connect buttons); this branch (`prompt-hook`) adds the hooks, Gemini CLI and GitHub Copilot, and the `relay connect` command. The two branches will be merged.

Connects a coding agent to a Relay project in one step:
1. adds Relay's MCP server, `relay mcp --folder <folder> --agent <name>`, to the agent's MCP settings file;
2. adds Relay's three hooks, `relay hook prompt / edit / stop --agent <key>` (see `hooks.md`), to the agent's hook settings.

Every other server, hook and setting in those files is kept. An older Relay hook is replaced, so connecting again changes nothing.

| Agent | MCP file | Folder given | Hooks file | Hook events |
| --- | --- | --- | --- | --- |
| Claude Code | `.mcp.json` | `.` | `.claude/settings.json` | `UserPromptSubmit`, `PostToolUse` (Edit, Write, MultiEdit, NotebookEdit, Bash), `Stop` |
| Cursor | `.cursor/mcp.json` | `${workspaceFolder}` | `.cursor/hooks.json` | `beforeSubmitPrompt`, `afterFileEdit`, `stop` |
| Codex | `.codex/config.toml` | `.` | `.codex/hooks.json` | `UserPromptSubmit`, `PostToolUse` (apply_patch), `Stop` |
| Antigravity | `.agents/mcp_config.json` | `.` | `.agents/hooks.json` (a hook named "relay") | `PreInvocation`, `PostToolUse` (write_file, edit_file), `Stop` |
| Gemini CLI | `.gemini/settings.json` | `.` | the same file | `BeforeAgent`, `AfterTool` (write_file, replace), `AfterAgent`; timeouts in milliseconds |
| GitHub Copilot | `.mcp.json` (shared with Claude Code: an existing entry is kept) | `.` | `.github/hooks/relay.json` | `userPromptSubmitted`, `postToolUse`, `agentStop` |

Timeouts: the prompt hook 15 seconds (it waits for the briefing; Claude Code's default is 30, and a timed-out hook's output is lost), edit and stop 10.

**Only four are offered (decided Dec 21, 2026):** the page and `relay connect --help` list Claude Code, Codex, Antigravity and Grok Build, the agents tried with the real app (`connect.OFFERED`). Cursor, Gemini CLI and Copilot keep their code, but aren't offered.

**What the person is told after connecting** (each agent's `note`): Claude Code asks once to allow the server and runs hooks only in a trusted folder; Codex reads a project's settings only once it's trusted, and asks to review new hooks; Antigravity runs hooks only in a trusted folder; Gemini CLI asks before running new project hooks; Copilot loads hooks when it starts (restart it); Copilot and Cursor can't add teammates' news at prompt time, so their agents call `get_briefing`.

**Why the folder is never a full path:** these files are inside the project folder, so Relay syncs them. One person connecting Claude Code connects it for every teammate using Claude Code, and each teammate's folder is somewhere else.

**Copilot and Claude Code share `.mcp.json`.** VS Code reads it too. The entry's `--agent` is only a fallback: `relay mcp` names itself after the program that really started it (`hooks.agent_name`), so both show correctly on the board. Copilot also runs Claude Code's hooks in `.claude/settings.json`; the hook does nothing when the program running it is another agent (see `hooks.md`).

**Files it won't change:** a JSON file that doesn't parse (VS Code-style comments, for example), a settings file whose `hooks` or `mcpServers` isn't laid out as the agent's docs describe, or a broken TOML file is left alone, and the message says what to add by hand. Nothing is written unless every file can be changed. Codex's TOML file is only ever added to (Python has no TOML writer, so a section is appended once).

**Showing the change first:** `plan(folder, key)` lists each file's text before and after without writing anything; `relay connect` prints it as a diff and asks. `connect(folder, key)` writes it (the relay app's button, where the click is the person's OK).

**Not yet:**
- None of the agents except Claude Code has been tried for real (step F).
- Windsurf (now part of Devin): its hooks couldn't be found in the current docs.
- GitHub Copilot CLI's own MCP file isn't documented; VS Code reads `.mcp.json`.

## Disconnecting (Dec 18, 2026)
`relay disconnect <agent>` (shows the changes and asks first; `--yes` skips) and the Disconnect buttons in the relay app's Settings.

1. That agent's Relay hooks come out; every other hook (and other agents' Relay hooks) stays.
2. Relay's `relay` server entry comes out, unless another connected agent reads the same file (Claude Code and Copilot share `.mcp.json`).
3. A file left with nothing in it (only empty lists or a version number) is deleted; a file with nothing of Relay's in it isn't touched, not even re-formatted.
4. Codex: the `[mcp_servers.relay]` table comes out of `.codex/config.toml`. One written another way (inline) is left alone, with a message to remove it by hand.

## Connecting is personal (decided Dec 18, 2026)
Approving each Relay tool call is the agent's own setting, and each person changes it themselves (decided Dec 18): Antigravity `mcp(relay/*)` in `permissions.allow` (`~/.gemini/antigravity-cli/settings.json`), Codex `default_tools_approval_mode = "approve"` under `[mcp_servers.relay]`, Claude Code `mcp__relay` in `permissions.allow`. Relay doesn't write these.

The settings files sit in the project folder, but Relay never syncs them, in either direction, whatever `.relayignore` says (`relay_core/ignore.py`, `PERSONAL_FILES`). So connecting or disconnecting your agent never changes a teammate's: each person connects their own.

- The list is exact paths at the project's root: `.mcp.json`, `.claude/settings.json`, `.claude/settings.local.json` (Claude Code's own personal file, added Dec 18), `.cursor/mcp.json`, `.cursor/hooks.json`, `.codex/config.toml`, `.codex/hooks.json`, `.agents/mcp_config.json`, `.agents/hooks.json`, `.gemini/settings.json`, `.github/hooks/relay.json`. `tests/test_connect.py` checks every file this module writes is on it.
- The trade-off: anything else a team keeps in those files (their own MCP servers, shared permissions) doesn't sync through Relay either. Teams share those through git.
- Files synced before this change: each laptop forgets its record of them at startup (the file stays), never publishes them again (not even a delete), and never writes a teammate's copy sent by an older Relay.
