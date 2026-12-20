# test_connect.py

**Status:** Written (Dec 17, 2026). No server needed.

## Cases covered
- **The MCP server** (the app-team cases): Claude Code's `.mcp.json` starts Relay in the project folder; no file ever holds a full path (they sync to teammates); Cursor uses `${workspaceFolder}`; other servers are kept; connecting twice changes nothing; a file Relay can't read is left alone and the message says what to add; Codex's TOML gets one section and keeps the rest; a broken TOML file is left alone; unknown agents are refused; an empty folder has nothing connected.
- **The hooks:** every agent gets its three hooks with its own `--agent` key, and the hooks and the board use one name; Claude Code's hooks have explicit timeouts and the edit matcher; other hooks and settings are kept and an older Relay hook is replaced; Gemini CLI gets its server and hooks in one file, in milliseconds; Antigravity gets a hook named "relay" next to others; Copilot gets its own hooks file and keeps Claude Code's `.mcp.json` entry; Cursor's hooks file; a settings file laid out unexpectedly is left alone, with nothing half done; the plan shows each file before and after and writes nothing.
- **Grok Build:** one `[mcp_servers.relay]` section in `.grok/config.toml` (others kept, no Codex-only `env_vars`), hooks in `.grok/hooks/relay.json` with the after-tool hook on every tool (no matcher), connecting twice adds it once, and disconnecting removes both.
