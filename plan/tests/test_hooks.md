# test_hooks.py

**Status:** Written (Dec 17, 2026): 24 cases. Two run on the real server with `pytest --db`; one runs only on Windows.

## Cases covered
- **The Claude Code adapter:** the prompt from `UserPromptSubmit`; edited files from Edit, Write, MultiEdit, NotebookEdit and Bash's list of changed files; other tools and malformed input are ignored.
- **Its output format:** plain text on `prompt`, the JSON `additionalContext` field on `edit`, nothing on `stop`, and nothing at all when there's nothing to say.
- **Never failing the agent:** bad JSON, an unknown agent or event, a folder that isn't a Relay project, and bad arguments all print nothing and exit 0. Errors go to `.relay/hook.log`.
- **One form for paths:** full paths, `\` paths and `./x/../` paths all become `src/Auth.py`; outside the project and `.relay/` are ignored. On Windows: a wrong-case spelling of an existing file gives its real name, and two spellings of a deleted file count as one.
- **First edit of a file, counted once,** however the agent spells it; the server always gets the same name.
- **Parallel edits:** 24 edit hooks at the same moment all end up in the turn file and the outbox, and the lock is released. The lock makes a second holder wait; a stale lock (from a killed hook) is taken over at once.
- **A whole turn:** prompt (secrets and `.env*` values removed), edit, stop, in order; an edit after the turn ended is ignored. Long prompts are cut to 4000 characters, and `hooks.PROMPT_MAX` matches the schema's.
- **Offline:** everything stays in the outbox and is sent in order (prompt first) later. No access keeps it; refused for good drops it and logs why; items older than 7 days are dropped.
- **Which session:** the agent process skips helpers (Python, the relay launcher, shells); the matching note wins; a different agent, two notes for one agent process, or a crashed `relay mcp` (its note is removed) give none. `relay mcp` writes the note at start and removes it at the end.
- **Real server:** a whole turn with a session note: the prompt is stored as "matched" and both edited files are linked. And offline then back: the prompt is queued in under 3 seconds and sent with the next hook.
