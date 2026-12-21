# test_mcp_server.py

**Status:** Written. The real-server case runs with `pytest --db`.

Also (in `test_hooks.py`): the session note for `relay hook` is written at start and removed at the end.

With a fake server: start retries (2 s, then 4 s) and gives up after 3 tries; a lost login isn't retried; one pop-up for going offline and one for coming back; an ended session (410) is replaced once, keeping its task, even when two calls notice at the same time; set_task tidies the text, works offline and is sent later; a granted claim shows what the team knows about the files after "Claimed for #N"; get_briefing asks for this session and says so when there's nothing new; a lost login stops Relay and the tools say why; ending never raises; how the board reads.

For real: `relay mcp` runs as a child process and the test talks MCP to it over stdin/stdout, like Claude Code. The session starts at launch, `tools/list` shows Relay's tools (get_briefing among them), set_task shows on the board, get_board marks "(you)", and closing stdin ends the session. Also: a server that can't be reached and an unlinked folder both exit with a reason on stderr and nothing on stdout.

Added Dec 18: a task set while offline is sent once, then not again; heartbeats don't bring back a line the server cleared; a finish answer saying the line was cleared empties it here too (and not otherwise); the cleared message matches the server's text.
- **Dec 20:** get_briefing hands over a briefing waiting for this agent process's next tool call (Grok Build), joined with the server's, and leaves another window's alone; the empty answer says "since the last briefing"; get_board starts with the time it was read. With only the claim reminder waiting, get_briefing still says there's no news.

- **Dec 21:** a claim on a file a teammate just changed waits for the download, then says to read it again first; if it never arrives, it says that instead.

- **Dec 21:** a claim with a plan needs no task first; a refused plan is kept, and the answer says how to claim for it.
