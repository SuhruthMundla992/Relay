# test_hooks.py

**Status:** Written (Dec 17, 2026): 45 cases. Three run on the real server with `pytest --db`; one runs only on Windows.

## Cases covered
- **A prompt sent mid-turn** ends the one before it (Dec 18): prompt, edit, prompt, stop sends prompts, edited, finished (the first), prompts, finished (the second).
- **The Claude Code adapter:** the prompt from `UserPromptSubmit`; edited files from Edit, Write, MultiEdit, NotebookEdit and Bash's list of changed files; other tools and malformed input are ignored.
- **The other agents' adapters:** Codex's file names from the patch text (also as a list), and its replies (nothing on Stop); Gemini CLI prints JSON always, even on bad input; Antigravity's `lastUserInput`, `toolCall.args.Path` and `injectSteps`; Copilot's `toolArgs` as an object or a JSON string, only `edit` and `create`, and nothing printed at prompt time; Cursor's fields and silence. Every adapter survives odd input.
- **Which agent really runs it:** the agent program's name decides (`claude.exe`, VS Code, Cursor, Codex, Antigravity; `node` can't be told); `relay mcp` takes that name; a hook run by another agent's program does nothing.
- **Antigravity's repeated prompt event:** the same prompt again in a turn is one prompt; after `stop` it's a new one; a file note waits for the next model call and is given once.
- **Saving payloads:** only when `.relay/save-payloads` exists, named by agent and event.
- **Its output format:** plain text on `prompt`, the JSON `additionalContext` field on `edit`, nothing on `stop`, and nothing at all when there's nothing to say.
- **Never failing the agent:** bad JSON, an unknown agent or event, a folder that isn't a Relay project, and bad arguments all print nothing and exit 0. Errors go to `.relay/hook.log`.
- **One form for paths:** full paths, `\` paths and `./x/../` paths all become `src/Auth.py` (`\\` paths on every system, not just Windows); outside the project and `.relay/` are ignored. On Windows: a wrong-case spelling of an existing file gives its real name, and two spellings of a deleted file count as one.
- **First edit of a file, counted once,** however the agent spells it; the server always gets the same name.
- **Parallel edits:** 24 edit hooks at the same moment all end up in the turn file and the outbox, and the lock is released. The lock makes a second holder wait; a stale lock (from a killed hook) is taken over at once.
- **A whole turn:** prompt (secrets and `.env*` values removed), edit, stop, in order; an edit after the turn ended is ignored. Long prompts are cut to 4000 characters, and `hooks.PROMPT_MAX` matches the schema's.
- **What the server says back:** the prompt hook passes on its briefing, the edit hook its note (notes from several batches are joined), and `stop` says nothing. Replies to older items sent from the outbox are not passed on. Offline, a reply that isn't JSON, or a briefing that isn't text: nothing. The real sender returns the JSON reply (and None when it isn't JSON).
- **Order:** items keep their order even when the clock gives them the same time.
- **Offline:** everything stays in the outbox and is sent in order (prompt first) later. No access keeps it; refused for good drops it and logs why; items older than 7 days are dropped.
- **A relay mcp still starting:** the prompt hook waits for its session and gets it; no waiting for a stale, crashed, other window's or other agent's note, or with no relay mcp at all; one that never finishes is waited on only 3 seconds. `note_starting` writes the note from `relay mcp`'s arguments, and does nothing (no error) outside a project or with odd arguments.
- **Which session:** the agent process skips helpers (Python, the relay launcher, shells); the matching note wins; a different agent, two notes for one agent process, or a crashed `relay mcp` (its note is removed) give none. `relay mcp` writes the note at start and removes it at the end.
- **Real server:** a whole turn with a session note: the prompt is stored as "matched" and both edited files are linked. And offline then back: the prompt is queued in under 3 seconds and sent with the next hook. And a teammate's decision about a file reaches the model when a prompt names that file, framed as information, and only the first time.
