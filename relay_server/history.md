# history.py

**Status:** Later (Phase 5). The MVP already records every change in the `changes` table, so nothing is lost; this file adds features on top.

## What it is
Version history, like Google Docs.

## What will go in it
- **Checkpoints:** named points in history ("demo working"). Made by hand, automatically before each agent's change, and every few minutes.
- **Undo** a single change: apply its reverse, merged with everything that came after it.
- **Roll back** to a checkpoint: publish a new version equal to that old one, so nothing is erased.
- **Git export** (`relay export --git`): turn the checkpoints into **commits** (saved snapshots in a git repository), so the project becomes a normal git repo.
