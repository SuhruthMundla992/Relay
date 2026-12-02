# watcher.py

**Status:** MVP. Written and tested (`tests/test_watcher.py`, 30 cases).

## What it is
Notices every time a file in the project folder is created, changed, deleted or moved, and reports it to sync_engine.py.

## Why
Some agents will never call Relay's tools; they just write files. The watcher catches those saves anyway, so every change syncs no matter who made it.

## Library
**watchdog**: asks the operating system to tell the program when files change, instead of re-checking every file constantly.

## The big idea: events are hints, the disk is the truth
The operating system's events are messy. One save in VS Code can be "created `app.py.tmp`, modified it, moved it onto `app.py`, modified `app.py`". Some editors delete and re-create the file. OneDrive adds its own events. Folder deletes may or may not come with an event per file.

So the watcher **never trusts what an event says happened**. An event only means "this path might have changed: look at it soon". Then:
1. **Mark** the path dirty (for a move: both the old and the new path).
2. **Wait** until it's been quiet for ~200 ms (debounce).
3. **Look** at the disk: does the file exist, how big is it, what's its hash?
4. **Report** what's true now, if it's worth reporting.

That one rule handles the temp-file dance for free: `app.py.tmp` is gone by the time we look (and was never synced, so nothing to report), and `app.py` has new content (report one change).

## What the watcher does and doesn't do
| Does | Doesn't |
| --- | --- |
| Turn OS events into one clean report per file | Talk to the network |
| Skip ignored paths (`ignore.py`) and its own writes (`loop_guard.py`) | Decide what to do (publish, merge, hold): that's `sync_engine.py` |
| Read the file's bytes and hash them | Write any files |
| List every file with its hash at startup (for `base_tracker.scan`) | Remember anything between runs |

## What it reports to sync_engine
```
Changed(path, decision, hash, data)   # exists; decision is TEXT / BINARY / ASK / SECRET / TOO_BIG
Gone(path)                            # missing, and it had a base (was synced before)
```
A **rename** is reported as `Gone(old)` + `Changed(new)`. Simple, and always correct. (Spotting "same hash, new name" to show "renamed" in the feed is a later nicety.)

## Pseudocode
```
SETTLE   = 0.2 s     # quiet time before we look
MAX_WAIT = 2.0 s     # look anyway if events never stop (a log being written, a big copy)

class Watcher(root, rules, loop_guard, report, has_base, bases_under, clock):
    # has_base(path) / bases_under(folder): asked of base_tracker, passed in so tests can fake them
    dirty = {}       # path -> (first_seen, last_seen)

    # ---- 1. watchdog's thread ------------------------------------------------
    on_os_event(event):                    # runs on watchdog's thread, NOT the daemon's
        loop.call_soon_threadsafe(notice_event, event)   # hand it over safely; do nothing else here

    # ---- 2. the daemon's thread: mark ----------------------------------------
    notice_event(event):
        paths = [event.src_path] + ([event.dest_path] if it's a move else [])
        for p in paths:
            rel = path relative to root, with "/"
            if rel is inside .relay/ or .git/:  skip          # cheap check first: our own state and temp files
            if event is for a FOLDER:
                if deleted or moved away:  mark every bases_under(rel)   # files that were inside it
                if created or moved in:    mark every file found walking rel (skipping ignored folders)
            else:
                mark(rel)
        if ".relayignore" was one of them:  reload rules

    mark(rel):
        now = clock()
        first = dirty[rel].first_seen if rel in dirty else now
        dirty[rel] = (first, now)

    # ---- 3. the daemon's thread: settle, look, report ------------------------
    every 50 ms:  flush()

    flush():
        now = clock()
        for rel, (first, last) in dirty:
            if now - last >= SETTLE or now - first >= MAX_WAIT:
                remove rel from dirty
                look(rel)

    look(rel):
        file = root / rel
        if file doesn't exist (or is a folder):
            if loop_guard.is_own_write(rel, None):  return   # we deleted it ourselves
            if has_base(rel):  report(Gone(rel))
            return                                            # a temp file that came and went: nothing
        try:
            size = file size
            head = first 8 KB
            decision = classify(rel, size, head, rules)
            if decision == IGNORE:  return
            if decision == TOO_BIG: report(Changed(rel, TOO_BIG, None, None)); return   # don't read 50 MB+
            data = read all bytes
        except file locked / vanished while reading:       # Windows: an editor, antivirus or OneDrive has it open
            mark(rel); return                                # try again after the next quiet period
        h = hash_bytes(data)
        if loop_guard.is_own_write(rel, h):  return          # the echo of a write we made
        report(Changed(rel, decision, h, data))

    # ---- startup -------------------------------------------------------------
    snapshot() -> {path: hash}:            # for base_tracker.scan, before watching starts
        walk the folder:
            don't go into ignored folders at all (node_modules/, .venv/, .relay/, .git/ ...)
            for each file: classify; skip IGNORE; hash the rest (TOO_BIG: no hash)
        return the dict

    start(): begin watching the root and all subfolders (recursive); start the flush timer
    stop():  stop watchdog and the timer
```

## Answers to "Think about before coding"
- **watchdog's thread vs the async daemon:** watchdog calls `on_os_event` from its own thread. That function does exactly one thing: `loop.call_soon_threadsafe(...)`, which asks the daemon's event loop to run `notice_event` on *its* thread. Every other step (the `dirty` dict, reading, reporting) then happens on one thread, so nothing needs a lock.
- **OneDrive:** it fires extra events and briefly locks files while uploading. Extra events are harmless (they just mark a path dirty again). Locks are handled by "mark and try again". Still test with a project folder outside OneDrive.

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| Trust the event type? | **No. Mark, wait, look at the disk.** | Editors and OneDrive make event types unreliable; the disk never lies. |
| Debounce how long? | **200 ms quiet, 2 s max.** | Long enough for a save's burst of events. The max stops a constantly-written file from never syncing. |
| Renames? | **Gone(old) + Changed(new).** | Always correct; no guessing which events pair up. |
| Folder deleted? | **Mark every synced file that was inside it.** | Some systems send one event for the folder, not one per file. |
| Who decides Gone vs nothing? | **The watcher, using `has_base`.** | Saves sync_engine from a stream of "temp file vanished" reports. |
| Loop guard check where? | **After hashing what's really on disk.** | The note says "I wrote *these bytes*". If someone else saved in between, the hash differs and it's correctly reported. |
| Testable without the OS? | **Yes:** tests call `notice_event` / `flush` / `look` directly with a fake clock. | Real file events are slow and differ per OS. One small test can use the real watchdog. |

## Written differently from the pseudocode
- **`bases` is the real `BaseTracker`**, not two separate `has_base` / `bases_under` functions. Tests use a real one on a temp folder.
- **`check(path)` is public.** It's `look` without the reporting, so `sync_engine` can use it after the startup scan to get the full `Changed` / `Gone` for each new or changed file. A locked file makes it raise `OSError`.
- **An early skip for ignored names** (`node_modules/...`, `*.log`) at event time, before the path is even marked, so `npm install` doesn't make the watcher open 30,000 files. Size rules still need the file, so those are checked in `check`. `.env` files are never skipped early, matching `classify()`.
- **Retries are capped:** a file still locked after 10 looks is skipped until its next event, with a warning, instead of being retried forever.
- **Lost events:** if the OS drops events (too many at once; watchdog sends `events_lost`), every file and every synced path is checked again.
- **`.relayignore` changes** reload the rules once the file settles, then re-check every file, so newly un-ignored files get picked up. Newly ignored files simply stop being reported: they are **not** reported `Gone`, so ignoring a file never deletes it for teammates.
- **Symlinks are never followed:** a link could point outside the project.
- **A "touch" or a save with identical content is still reported.** The watcher can't compare with the base cheaply (text bases are stored with `\n` endings), so `sync_engine` must skip a `Changed` whose content equals the base.
- **One failing report never stops the watcher:** errors are logged and the next path is looked at.
- `report` is a plain function. The daemon will pass `queue.put_nowait` so `sync_engine` handles reports one at a time.

## Known gaps (fine for the MVP)
- A big file still being copied in can be looked at mid-copy, after `MAX_WAIT`. Its hash will be wrong for a moment, and the next event marks it again, so it settles. A later fix: wait until the size stops changing.
- Hard limits like Linux's inotify watch count matter only for huge folders. Ignored folders are pruned from `snapshot()`'s walk, but watchdog still watches everything inside the root.
