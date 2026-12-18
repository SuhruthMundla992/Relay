# test_history_laptop.py

Tests for the laptop side of file history and restores (`relay_cli/history.py`, the `file_history` and `restore` tools in `relay mcp`, the api_client methods, and `relay history / copy / restore`). Written Dec 18, 2026.

## Without a server
- a moment is one thing only; a time without a zone is this computer's time; a wrong time or a negative version says so;
- a file's history says who, when and which prompt; a snapshot lists its files and says how many are left out;
- a restore says what goes back, what's kept, what's left alone and why, and who must answer; previews, done, declined and the list read right;
- old content shows as text, and binary or very long files say so;
- a copy goes next to the project, never into an existing folder, and has no `.relay/` (it never syncs); one file can be copied;
- a copy refuses the project folder, a folder inside it, a folder holding it, a full folder, content that doesn't match its hash, and a moment with no files;
- `file_history` lists versions, reads old content (also from a full path), lists the project, and says what to give;
- `restore` previews first, sends `ask=true` only when told, passes the session and reason, refuses unclear requests, and looks up `number=N`; undoing a prompt sends no moment;
- the snapshot request sends the time with its zone; the list and cancel requests go to the right place;
- the commands need one moment; `--restores` takes only everyone, affected or owner.

## With the real server (`pytest --db`)
- `relay history`, `relay copy` (and refusing a copy inside the project), `relay restore files` (answering no changes nothing; `--yes` applies undoing your own work at once), `relay restore list / show / cancel`, and `relay settings --restores`.

Briefings (in `test_briefing.py`): a restore waiting for someone's OK is shown to them once, not to the asker; once applied, the person whose work it undid is told, and so is the asker; undoing only your own work isn't repeated back.
