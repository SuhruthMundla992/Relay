# test_loop_guard.py

**Status:** MVP. Written; all 14 pass.

Uses a `FakeClock` the test moves by hand, so expiry is tested without waiting.

## Cases covered
- The daemon's own write is skipped; your save (no note) is not.
- The daemon writes, then you edit before the watcher fires: the hash differs, so it's not skipped.
- A note is used up: a second event with the same content counts as real.
- The same content written twice skips both events, and no more.
- Two quick writes with different content (A then B) are both skipped.
- A note expires after 10 seconds; just before that it still works.
- Notes for one file don't affect another.
- Deletes: the daemon's own delete is skipped; your delete of a file the daemon expected to write is not.
- `src\app.py` and `src/app.py` are the same file.
- Expired notes are forgotten, so memory doesn't grow.
- The full flow with real bytes and `hash_bytes`.
