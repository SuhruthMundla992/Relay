# loop_guard.py

**Status:** MVP. Written and tested (`tests/test_loop_guard.py`, 14 cases).

## What it is
Stops changes bouncing back and forth forever.

## The problem
1. A teammate's change arrives, and the daemon writes it into `app.py`.
2. The watcher sees `app.py` change and thinks *you* saved it.
3. The daemon publishes it back to the server.
4. The server broadcasts it again, other daemons write it, their watchers fire... and so on forever.

## The fix
Right before writing a file, the daemon records the **content hash** (fingerprint) of what it's about to write. When the watcher reports a change, the loop guard hashes the file. If it matches a hash the daemon just wrote, it's the daemon's own write, so it's skipped.

## What's in it
A `LoopGuard` class holding a dict: **path → list of (hash, expires_at)**. Each entry is a "note" the daemon leaves right before it writes.
- `expect_write(path, hash)`: call right **before** the daemon writes a file. Pass `None` as the hash before the daemon deletes a file.
- `is_own_write(path, current_hash) -> bool`: call when the watcher reports a change. `current_hash` is `None` if the file is gone. `True` means ignore it.

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| Is a note used up when it matches? | **Yes.** One write, one skipped event. | Writing the same file twice leaves two notes, so both events are skipped, and nothing more. |
| A list per path, not one hash? | **A list.** | The daemon can write a file twice (A, then B) before the watcher reports either. |
| How long does a note last? | **10 seconds.** | The watcher reports within ~0.3 s. If it never fires (OneDrive can swallow events), the note mustn't block a real edit forever. |
| Which clock? | **`time.monotonic`, passed in.** | It never jumps backwards when the computer's time changes. Passing it in lets tests fake "11 seconds later" instantly. |
| Deletes? | **The same notes, with `None` as the hash.** | A delete is just "the file now has no content". One mechanism covers both. |
| `\` vs `/` in paths? | **Normalized to `/`.** | Windows and the watcher may spell the same path differently. |
| Old notes piling up? | **Dropped on every call.** | The dict stays small without a background cleanup job. |
| A lock for threads? | **Not needed.** | The watcher's thread hands events to the daemon's async loop (`call_soon_threadsafe`), so only one thread ever touches the loop guard. |

## The edge case
You edit the file in the tiny gap between the daemon's write and the watcher firing. The hash won't match, so it's treated as your edit and syncs. That's the safe outcome: an edit is never dropped.

## The second safety net
If a stray echo ever got through, `sync_engine` sees "this file equals its base" and has nothing to publish. So echoes can't bounce forever.

## Why a hash rather than "ignore events for 1 second after writing"
Timing rules break when you happen to save at that same moment: your edit gets silently dropped. A hash only matches the exact content the daemon wrote.
