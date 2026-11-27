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
1. watcher.py reports `Changed(app.py, ...)`. It has already skipped the daemon's own writes (loop_guard.py).
2. **Skip saves that changed nothing.** The watcher reports every write, including Ctrl+S with no edits, a formatter that found nothing to fix, or `git checkout` of the same content. Normalize the line endings to `\n`, hash, and compare with the base from base_tracker.py. If they're equal, do nothing. (The watcher can't do this itself: text bases are stored with `\n`, so a Windows `\r\n` file would never match.)
3. **Wait for the burst to end (publish delay).** Start or restart a per-file timer, `PUBLISH_DELAY` ≈ 1.5 s. Publish only when a file has had no new saves for that long, reading the file again at that moment. See below.
4. Publish through api_client.py, or queue it in offline_queue.py if the network is down.
5. If the server merged it with others' changes, write the merged result back (telling loop_guard.py first) and update the base. All writes go through `files.py`.

## Publish delay: one publish per burst of saves
Editors save often: VS Code's auto-save (`afterDelay`) saves every time you pause typing for 1 s, and agents may rewrite a file several times in a few seconds. Publishing each save would mean:
- **half-written code reaching teammates** (and their agents) mid-thought;
- **lots of tiny versions** in the history and the feed;
- more small merges on shared files.

So, per file:
```
on Changed(path) that differs from its base:
    pending[path] = now                      # restart this file's timer
every ~100 ms:
    for path whose last save was ≥ PUBLISH_DELAY ago:
        re-read the file (watcher.check)     # publish what's on disk NOW, not the first save
        publish it
```
- Five auto-saves within a few seconds → **one** publish.
- The delay is **per file**: a burst on `auth.py` doesn't hold back `routes.py`.
- Same idea as the watcher's 200 ms debounce, one level up. The watcher merges *events* into one save; this merges *saves* into one publish.
- `MAX_PUBLISH_WAIT` ≈ 10 s: a file saved non-stop still publishes at least that often, so teammates never fall far behind.
- **An incoming change for a file with a pending publish:** merge it in as usual ("A teammate's change", step 3). Your edits stay unpublished and go out when the timer fires.
- **Stopping the daemon:** publish everything pending first (or queue it), so nothing is lost.
- Trade-off: teammates see your save ~1.5 s later instead of ~0.2 s. Still feels live.

**The feed** groups the same way: "Alex edited `auth.py`" once per burst, not once per save.

**Half-finished code still syncs** once you pause for 1.5 s; that's live mode. Anyone who wants their saves kept local until they're ready uses **review mode** (auto-share off) and `relay publish`.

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
- `PUBLISH_DELAY`: 1.5 s is a guess. Try 1 s and 2 s with a real agent and VS Code auto-save, and pick what feels live without flooding the feed.
