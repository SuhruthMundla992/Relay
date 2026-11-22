# base_tracker.py

**Status:** MVP.

## What it is
Remembers, for each file in your copy, which version of the main project it was last synced from, and that version's content hash. This is the **Base** in the three-way merge (see `relay_core/merge.md`).

## Why
To merge, Relay has to know what *you* changed, and the only way to tell is to compare your file now with how it looked when you last synced. Without the base, any difference between your file and main could be yours or theirs, and there's no way to know which.

## What will go in it
- `get_base(path) -> (version, hash)`
- `set_base(path, version, hash)` after every successful publish or pull.
- Access to the base content itself: fetched from the server by hash, or cached locally in `.relay/`.

## Think about before coding
- One base version per file, or one for the whole folder? Per file is more flexible for pulling changes one at a time (review mode, later).
