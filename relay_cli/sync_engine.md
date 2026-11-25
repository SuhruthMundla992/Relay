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
4. If the server merged it with others' changes, write the merged result back (telling loop_guard.py first) and update the base. All writes go through `files.py`.

## A teammate's change (live mode)
1. ws_client.py delivers `change_published`.
2. If your file is unchanged since its base, just write the new content.
3. If you have unpublished edits, three-way merge (Base = your base, Mine = your file, Theirs = the new main content), write the result, and update the base.

## Conflicts (decided; full design in relay.md, Component 4b)
- **Your save is rejected as a conflict:** keep your file exactly as it is (no conflict markers), mark the file **held** in `.relay/`, and hand the conflict to `conflicts.py` to notify you. While held, your saves to that file are kept locally and not published; every other file syncs normally.
- **An incoming change conflicts with your unpublished edits:** same thing: keep your version, hold the file, notify.
- **The conflict is decided** (by you, your agent, or the other person): write the chosen version (telling loop_guard.py first), update the base, and un-hold the file. If you made more edits while it was held, merge them on top as a normal save.
- **Never publish a file that contains conflict markers.** A safety check, in case someone pastes them in by hand.

## By file kind (from `relay_core/ignore.py`)
- `TEXT`: everything above.
- `BINARY` (images, audio, video, big text): sent and received as a whole file. There's no merge: if both sides changed it, it's a conflict with only **Keep mine** / **Use theirs** (no agent's advice; it can't read a `.png`).
- `ASK`: hold the file until someone answers "Sync it?". Then it's `BINARY` (or `IGNORE` for "Never").
- `SECRET`: hand to `env_share.py`. Never published here.
- `IGNORE` / `TOO_BIG`: nothing (`TOO_BIG` tells you once).

## Think about before coding (pseudocode first)
- Your save and an incoming change for the same file arrive at once. Process events one at a time, using a **queue** (a line where items are handled in arrival order) per file or one for the whole daemon?
- Switching modes mid-session (later): what happens to drafts and to Incoming?
