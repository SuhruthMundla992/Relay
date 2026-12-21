# test_feed.py

**Status:** Written (Dec 17, 2026). The database cases run with `pytest --db`.

Covers: every route checks membership; prompt text trimmed, odd characters replaced, capped at 4000, empty refused.

Sessions: a prompt with its session is matched, and sending it again stores it once; one online session of that agent is a fair guess (other agents and other people's sessions don't count; agent names ignore case); two sessions of that agent, or none online, means no session rather than a wrong one; someone else's session id isn't used; someone else's prompt id is refused; a laptop clock ahead is stored as now; the database refuses a "matched" prompt with no session.

Sharing: off keeps the prompt and its links but not its text; it's per person.

Links: an edited file links its synced change (not other files, not someone else's change); a change synced before the hook reports the edit is still linked; claimed files catch changes made by shell commands; finishing links the tasks claimed for and the notes posted during the turn (not earlier ones), and finishing twice changes nothing; a turn that ended stops collecting changes after 30 seconds; a prompt that never ended stops after 2 hours; two windows of one person each get their own changes; prompts never cross projects; the routes over HTTP (and a missing token is refused).

A prompt whose session ended (Dec 20): an edit moves it to the one live session of that agent, which holds the claim, so no "without claiming" reminder; finishing moves it too and links that session's task; a running session keeps its prompts; an ended session with two live ones left is not guessed. The session the hook names wins over a guess (a closed window's session still online made two candidates), a named session that isn't yours is ignored, and a briefing for a named prompt moves it and doesn't repeat what it showed.
