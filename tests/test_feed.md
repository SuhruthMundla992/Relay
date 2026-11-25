# test_feed.py

**Status:** MVP.

## Cases to cover
- **Deltas only:** a second briefing right after the first contains nothing old.
- **Not your own prompts:** a session's briefing never includes its own prompts.
- **Relevance:** claims and plans on unrelated files are left out; project-wide decisions are always in.
- **Token cap:** with 50 recent prompts, the briefing stays under the cap and keeps the newest and most relevant.
- **Opt-out:** an opted-out person's prompts are not stored, and they still receive briefings.
- **Permissions:** a non-member can't read the feed or post to it.
- **The "project structure" race:** two sessions both try to claim `project:structure` at the same instant → exactly one wins, and the other's next briefing includes the winner's plan.
- **Hook fails safe:** with the server unreachable, `relay hook prompt` prints nothing, exits successfully within its timeout, and queues the prompt.
