# offline_queue.py

**Status:** MVP (simple version).

## What it is
When the network is down, saves wait here instead of being lost. When the connection returns, they're published in order.

## What will go in it
- `enqueue(change)`, saved into `.relay/` on disk so it survives the daemon restarting.
- `flush()`: publish everything in order once reconnected.
- **Coalescing** (merging several queued items into one): if `app.py` was saved 10 times while offline, only the latest content needs sending, though it still needs the original base for the merge.

## Think about before coding
- You come back online after an hour and the main version has moved a lot. Each queued change merges against the current main using its base. Does flush need to pull first?
