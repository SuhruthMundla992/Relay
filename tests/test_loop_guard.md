# test_loop_guard.py

**Status:** MVP.

## Cases to cover
- The daemon writes a file, and the watcher event for it is skipped.
- You save a file the daemon never wrote → not skipped.
- The daemon writes, then you edit before the watcher fires → not skipped (the hash differs).
- The daemon writes the same content twice → both events skipped.
- An old expectation expires and doesn't block a later, real edit with the same content.
