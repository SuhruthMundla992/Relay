# sync_engine.py

**Status:** MVP (live mode). The two switches come after the MVP.

## What it is
The daemon's decision-maker. It handles two kinds of events, following your two **sync mode** switches:

| | Switch on | Switch off |
| --- | --- | --- |
| Your save (**auto-share**) | Publish to the main version now | Keep it as a **draft** until you run `relay publish` |
| A teammate's change (**auto-receive**) | Merge it into your file now | Add it to the **Incoming** list until you run `relay pull` |

Both on = live mode (the MVP). Share on, receive off = review mode. Both off = manual mode: like git push and pull, with no git setup.

## Your save (live mode)
1. watcher.py reports `app.py` changed; loop_guard.py confirms it's your edit.
2. Read the file, and its base from base_tracker.py.
3. Publish through api_client.py, or queue it in offline_queue.py if the network is down.
4. If the server merged it with others' changes, write the merged result back (telling loop_guard.py first) and update the base.

## A teammate's change (live mode)
1. ws_client.py delivers `change_published`.
2. If your file is unchanged since its base, just write the new content.
3. If you have unpublished edits, three-way merge (Base = your base, Mine = your file, Theirs = the new main content), write the result, and update the base.

## Think about before coding (pseudocode first)
- Your save and an incoming change for the same file arrive at once. Process events one at a time, using a **queue** (a line where items are handled in arrival order) per file or one for the whole daemon?
- Conflicts: write conflict markers into the file? Keep your version and save theirs alongside it? Tell the agent through an MCP notification?
- Switching modes mid-session (later): what happens to drafts and to Incoming?
