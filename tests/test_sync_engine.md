# test_sync_engine.py

**Status:** MVP (live mode). Written; all 38 pass. Mode tests come later.

## Technique
Each test runs one or two **laptops** (a folder, a watcher, a base tracker, a loop guard and an engine) against one **`FakeServer`** (`tests/fake_server.py`). The fake follows the publish contract and **really merges** with `relay_core/merge.py`, so a test can have Alex and Sam edit the same file and check what ends up on both laptops and on the server.

Events are handed to the engine directly (`engine.handle(...)`), and a fake clock is moved by hand, so nothing waits on real time. The fake server has switches for the awkward cases: `offline`, `fail_next`, `lose_next_reply`, and `during_publish` (run something in the middle of a publish).

## Cases covered
**Your save**
- Published after the delay, as a new file (no base); the base moves to the new version.
- A burst of saves is one publish; a file saved non-stop still publishes (max wait).
- A save with no real change (same text, Windows line endings) publishes nothing.
- Text goes out with `\n` endings; binary goes out byte for byte.
- Secrets are never published (told once); files with conflict markers are never published.

**A teammate's change**
- Written to your folder; the engine's own write isn't echoed back.
- Your own change, pushed back by the server, is skipped.
- Written in your file's line-ending style (Windows `\r\n` kept).
- Your edits and theirs on different lines both survive, on both laptops and the server.
- Deletes sync; deleting a never-synced file publishes nothing.

**Conflicts**
- Same-line edits: the file is held, left untouched (no markers), main keeps the first arrival, you're told.
- Saves to a held file stay local; other files keep syncing.
- Resolved "theirs": your file is replaced and un-held. Resolved "mine": yours is kept, and the other laptop gets it.
- Edits made while held, then the other version wins: your file is backed up in `.relay/backups/` first.
- Held files survive a restart.

**The server's other answers**
- You save again while a publish is on its way: your newest edit is never overwritten, it's merged onto the server's result, and every edit reaches the server with no false conflict.
- A non-retryable failure is told once and not retried; a server error is retried on reconnect.

**Offline**
- Saves made offline are sent on reconnect and reach the teammate.
- A lost reply: the retry reuses the `request_id`, and the server gives its first answer again (no second version).
- A retry after more edits is a new request with the newest content.
- Unsent files survive a restart.
- Missed pushes are caught up; a failed fetch is retried by catch-up.

**Startup**
- Edits and new files made while the daemon was off are published.
- Catch-up happens before your offline edits go out, so both sides' changes end up merged.

**The worker loop**
- `Stop` publishes what's pending; `run()` handles queued events in order; one bad event doesn't stop syncing.

**Helpers**
- `stored_form` (text normalized, binary and non-UTF-8 as-is) and the conflict-marker check.
