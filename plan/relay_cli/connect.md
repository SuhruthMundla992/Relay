# relay_cli/connect.py

**Status:** Written and tested (Dec 17, 2026; `tests/test_connect.py`). Used by the relay app's "Connect my coding agent" option and the project panel's Connect buttons.

Connects a coding agent to a Relay project by adding Relay's MCP server, `relay mcp --folder <folder> --agent <name>`, to that agent's project settings file. Every other server in the file is kept.

| Agent | File | Folder given | Found in |
| --- | --- | --- | --- |
| Claude Code | `.mcp.json` | `.` (Claude Code starts servers in the project folder) | Claude Code docs |
| Cursor | `.cursor/mcp.json` | `${workspaceFolder}` (Cursor has no working-folder setting) | cursor.com/docs/mcp |
| Codex | `.codex/config.toml` | `.` | developers.openai.com/codex/mcp: read only once the person trusts the project |
| Antigravity | `.agents/mcp_config.json` | `.` | antigravity.google/docs/mcp |

**Why the folder is never a full path:** these files are inside the project folder, so Relay syncs them. One person connecting Claude Code connects it for every teammate using Claude Code, and each teammate's folder is somewhere else.

**Files it won't change:** a JSON file that doesn't parse (VS Code-style comments, for example) or a broken TOML file is left alone, and the message says what to add by hand. Codex's file is only ever added to (Python has no TOML writer, so a section is appended once).

**Not yet:**
- GitHub Copilot: VS Code now prefers the same `.mcp.json` as Claude Code, so its sessions would show as "Claude Code" on the board. That needs `relay mcp` to tell the agents apart (step D, `relay mcp --agent`).
- Hooks: `relay hooks install` (step D, plan/shared_context.md "Prompts") belongs here, so connecting sets up an agent's MCP server and hooks in one step.
- Windsurf and Gemini CLI.
