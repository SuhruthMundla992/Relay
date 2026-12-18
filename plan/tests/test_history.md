# test_history.py

**Status:** Written (Dec 17, 2026). The database cases run with `pytest --db`.

Covers: every route checks membership; a moment is exactly one thing (and a time needs its time zone); a restore is of exactly one thing.

Looking back: a file's history is newest first, with who, the kind of change and its size, and says when older versions were left out; a file never synced has no history. A snapshot is every file as it was then (deleted files aren't in it, later files aren't either); one file's snapshot; a moment past the current version is refused. Moments by time (including before any change) and before a task; a note that isn't a task is refused. Prompts are numbered in order across people, and a resent prompt keeps its number.

Restoring:
- undoing only your own work is applied at once, as a new version (the old ones stay), and every laptop is told;
- undoing someone else's work waits for their OK and changes nothing until then; the asker can't vote; once approved, it's applied and the history says who approved; answering a finished restore is refused;
- one decline ends it, and needs a reason;
- a file that changes while the request waits cancels the restore, and nothing changes;
- files made since are kept by default and deleted only when asked; a deleted file comes back;
- a file another person's agent holds is left alone, with who holds it and for which task;
- a preview stores nothing; asking to restore files that are already as they were changes nothing;
- undoing a prompt puts each file back to just before it (and a moment can't be given with it); the history shows which prompt a change came from;
- undoing a task puts back only what was changed for it; a task that changed nothing is refused;
- who approves follows the project's setting: everyone, affected (others can't vote), or owner (everyone instead when there's no owner);
- the owner can approve for someone who's away; nobody else can;
- only the asker or the owner can cancel; the list shows waiting ones first, or only waiting ones.
