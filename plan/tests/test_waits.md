# test_waits.py

**Status:** Written. The last test runs with `pytest --db`.

Covers: waiting until nobody else holds the files (through being offline and "too many tries"), and saying so once; the wait ending when the agent claims the files, ends the task or quits, after the time limit, or without access; a newer refusal replacing the older wait; only this agent process's waits count, and a crashed one's are removed; Claude Code's turn staying open until the work after waking is done, with its edits on the original prompt; a paused turn ending when the wait or the agent does; Codex and Grok Build waiting in their Stop hook, but not as the session closes; the background hook's exit code and UTF-8 message. With the real server: no promise without the hook, a refused agent hears when the holder finishes, claims the file, and isn't woken once its task is over.

`test_connect.py` covers the hook settings, `test_hooks.py` the Stop replies.
