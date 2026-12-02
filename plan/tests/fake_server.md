# fake_server.py

**Status:** MVP. Used by `test_sync_engine.py`.

## What it is
An in-memory stand-in for the Relay server, so the daemon can be tested before the real server exists, and without a network. It keeps every version of every file, merges with `relay_core/merge.py`, and answers publishes exactly as the contract in `plan/relay_core/schemas.md` says: `Accepted` (with `merged_content` when it merged), `Conflict`, or `Failed`.

## What it does like the real server
- One version counter for the project; every accepted change becomes the next version.
- Merges from the base version the publish names, against the current main.
- Keeps the first arrival live on a conflict, and refuses publishes to a file with an open conflict (`file_held`).
- Stores each answer by `request_id` and repeats it for a retry, except `server_error`.
- Records a `ChangePublished` event for every accepted change; `resolve()` adds a `ConflictResolved`.
- `changes_since(n)` and `fetch(hash)`.

## Switches for awkward cases
`offline`, `fail_next`, `lose_next_reply` (do the work, then lose the answer), `during_publish` (run a callback mid-publish, e.g. a save racing the publish).

## Why it matters
`relay_server/sync.py` must give the same answers in the same situations. When the real server exists, the integration test runs the same scenarios against it.
