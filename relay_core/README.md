# relay_core/

## What this folder is
The pure logic that both the server and the daemon need. "Pure" means it never touches the network, the database or the disk: you give a function inputs and it returns outputs. That makes it the easiest code to test, which matters because the merge engine is the riskiest part of Relay.

## `__init__.py`
An empty file that tells Python "this folder is a **package**" (a folder of Python files you can import from, e.g. `from relay_core.merge import merge`).

## Rule for this folder
Nothing here imports from `relay_server` or `relay_cli`. Those two import from here, never the other way round. This keeps the core reusable, for example by a future VS Code extension's backend or by the benchmark.

## Files
| File | Purpose | Status |
| --- | --- | --- |
| `schemas.py` | Shapes of the data passed between server and daemon | MVP, first group written |
| `merge.py` | Three-way merge engine | MVP, build first |
| `hashing.py` | Content fingerprints | MVP |
| `ignore.py` | Sorts files: ignore, secret, text, binary, ask, too big | MVP |
| `scrub.py` | Removes secrets from prompts before sharing | Written and tested |
| `symbols.py` | Find functions and classes in code | Later |
