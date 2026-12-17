# tests/

## What this folder is
Automated tests: code that runs your code and checks the results, so you know a change didn't break anything. Run them all with:
```
uv run pytest
```

- **pytest:** the test runner. It finds files named `test_*.py`, runs every function named `test_*`, and reports which passed.
- **pytest-asyncio:** lets test functions be `async`, for testing the server and the daemon.
- **Unit test:** tests one small piece on its own (e.g. just `merge()`). Fast, and pinpoints the bug.
- **Integration test:** tests several pieces working together (a server plus three daemons). Slower, but catches problems between the pieces.

## Files
| File | Tests | Status |
| --- | --- | --- |
| `conftest.py` | Shared setup for all tests | MVP |
| `test_merge.py` | The three-way merge | MVP, write first |
| `test_files.py` | Safe file writes | MVP, written |
| `test_hashing.py` | Content fingerprints | MVP, written |
| `test_env_share.py` | Sharing `.env`: exact bytes, blank copy, adding missing keys | MVP, written |
| `test_ignore.py` | Sorting files: ignore, secret, text, binary, ask, too big | MVP, written |
| `test_config.py` | The daemon's state files, login, one daemon per folder | MVP, written |
| `test_base_tracker.py` | Base versions, the base cache, the startup scan | MVP, written |
| `test_loop_guard.py` | The loop guard | MVP, written |
| `test_schemas.py` | The messages between daemon and server | MVP, first group written |
| `test_watcher.py` | Turning messy file events into one report per file | MVP, written |
| `test_sync_engine.py` | The daemon's decisions, two laptops against a fake server | MVP, written |
| `fake_server.py` | An in-memory server that follows the publish contract and really merges | MVP, written |
| `test_claims.py` | Claim rules and races | Written |
| `test_notes.py` | Shared notes: posting, responding, flags, recall, decision modes | Written |
| `test_conflicts.py` | Holding, notifying, resolving conflicts | MVP |
| `test_permissions.py` | Role checks | MVP |
| `test_scrub.py` | Secret scrubbing | MVP |
| `test_feed.py` | Prompt feed, briefings, project-structure claim | MVP |
| `test_integration.py` | Server + three daemons end to end | MVP |

## Habit
Write a test for a bug before fixing it. Sync bugs are sneaky, so this is how you stop them coming back.
