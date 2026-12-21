# waits.py

**Status:** Written and tested (Dec 21, 2026; `tests/test_waits.py`). Tried for real with Claude Code. Codex and Grok Build follow their own docs and are tested only with made-up input so far. No migration, no server change.

## What it's for
An agent refused a file used to end its turn and wait for its person to say "it's free now" (seen in the three-agent test: three extra prompts). Now Relay tells the agent itself, and it finishes the work.

## How it works
1. A refused claim leaves a wait note, `.relay/wait-<relay mcp's process>-<task>.json`: which files, who has them, for which task.
2. A hook looks at the board every 3 seconds until no other session holds those files.
3. It tells the agent: "[Relay] Free now: a.py is free (Sam had it)... Claim it for #2 now, read it again, and finish".

| Agent | How it hears | While it waits |
| --- | --- | --- |
| Claude Code | `relay hook wait`, a background hook (`asyncRewake`) on `mcp__relay__claim`. Exit code 2 wakes it, even when idle | Its person can keep talking to it |
| Codex, Grok Build | Their Stop hook waits, then blocks the stop with the message, so the turn goes on | It looks busy; interrupting it stops the waiting |
| Others | Not told: the refusal keeps its old text and promises nothing | |

Codex's background hooks "don't start a new turn", and Grok ignores `asyncRewake`, so neither can be woken once idle (their docs, Dec 21).

## If the file frees up while the agent is working on something else
- **Claude Code:** it hears after the step it's on (a running command finishes first). In a real run (Dec 21) it claimed the file, did the waiting task, then went back and finished the current one, in the same turn.
- **Codex, Grok Build:** they hear at the end of the current turn, which then goes on with the waiting task.

## Rules
- **The wait ends** when the agent claims the files, finishes or drops the task, quits, or after 30 minutes. A second refusal for the same task replaces the first.
- **The file isn't reserved.** If two agents wait, both hear; the first to claim gets it and the other is refused and waits again.
- **The turn stays open** while the agent waits, so edits made after waking belong to the person's original prompt. The waking message isn't recorded as a prompt.
- **Only promised if it's set up:** `connect.can_wake` checks that the agent's settings have the hook. An agent connected by an older Relay must be connected again (`relay connect claude-code`) and restarted. Codex asks to review the changed hook.
- Two agents each holding what the other wants both wait until an unused claim lapses (20 minutes).

## Talks to
`mcp_server.py` (writes and removes the notes, words the refusal), `hooks.py` (Stop, the turn file, the board request), `connect.py` (adds the hook and the longer timeouts).
