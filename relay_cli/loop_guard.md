# loop_guard.py

**Status:** MVP. Must have tests.

## What it is
Stops changes bouncing back and forth forever.

## The problem
1. A teammate's change arrives, and the daemon writes it into `app.py`.
2. The watcher sees `app.py` change and thinks *you* saved it.
3. The daemon publishes it back to the server.
4. The server broadcasts it again, other daemons write it, their watchers fire... and so on forever.

## The fix
Right before writing a file, the daemon records the **content hash** (fingerprint) of what it's about to write. When the watcher reports a change, the loop guard hashes the file. If it matches a hash the daemon just wrote, it's the daemon's own write, so it's skipped.

## What will go in it
- `expect_write(path, hash)`: call right before the daemon writes a file.
- `is_own_write(path, current_hash) -> bool`: call when the watcher fires.
- Expiry, so stale expectations get cleared.

## Think about before coding
- Why a hash rather than "ignore events for 1 second after writing"? Timing rules break when you happen to save at that same moment: your edit gets silently dropped.
- You edit the file in the tiny gap between the daemon's write and the watcher firing. The hash won't match, so it's treated as your edit. Is that the right outcome?
