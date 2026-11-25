# hooks.py

**Status:** MVP for Claude Code. Other agents as their hook support allows.

## What it is
The code behind `relay hook prompt`, the command an agent runs automatically every time its user sends a prompt. It captures the prompt for the shared feed and hands the agent its briefing.

A **hook** is a command an agent program runs automatically when a certain event happens, configured in the agent's settings. MCP tools only run when the agent *decides* to call them, so they can't reliably see your prompts. A hook can.

## How it works with Claude Code
Claude Code has a `UserPromptSubmit` hook. When it's set up in the project's `.claude/settings.json`, Claude Code runs `relay hook prompt` on every prompt and passes the prompt in as **JSON** (structured text) on **stdin** (the command's standard input). Whatever the command prints on **stdout** (standard output) is added to the agent's context, before the model starts working.

So, on every prompt:
1. Read the prompt from stdin.
2. Scrub it with `relay_core/scrub.py`, using the values from the project's local `.env`.
3. Send it to the server (`relay_server/feed.py`), unless this person has opted out.
4. Fetch this session's briefing and print it. Claude Code adds it to the agent's context.

(Check Claude Code's hooks documentation for the exact settings format and input fields when you build this; hook details change between versions.)

## Installing the hook
`relay connect claude` (see `main.md`) adds the hook to the project's `.claude/settings.json`. It must **show the change and ask first**, because it edits a settings file in someone's project.

## Rules
- **Fast:** the agent waits for the hook before it starts, so it should finish in well under a second. Use a short **timeout** (a time limit after which you give up).
- **Fails safe:** if the server is unreachable, print nothing, exit successfully, and queue the prompt for later. A Relay outage must never block someone's agent.
- **Quiet:** print only the briefing. Debug output would end up in the agent's context too.

## Other agents
Cursor and Codex have been adding hook systems; support differs by version. Where there's no prompt hook, agents rely on the MCP fallback in `mcp_server.md` (`start_session(task)` and `get_briefing()`).

## Talks to
`relay_core/scrub.py`, `api_client.py`, `offline_queue.py` (for prompts sent while offline), `config.py` (opt-out setting, session id).
