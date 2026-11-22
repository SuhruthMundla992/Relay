# hashing.py

**Status:** MVP.

## What it is
Computes a **content hash** for file contents: a short fingerprint, e.g. 64 characters from **SHA-256** (a standard hashing algorithm). The same bytes always produce the same hash, and different bytes practically never do.

## Why it exists
Hashes are used in three places:
- **Loop guard** (`relay_cli/loop_guard.py`): "I just wrote content with this hash, so this save event is my own write. Ignore it."
- **Dedup** (deduplication: storing identical things only once) in `relay_server/storage.py`: contents are stored under their hash, so three copies of the same file take the space of one.
- **Quick comparisons:** two files are identical if their hashes match, without comparing them byte by byte.

## What will go in it
- `hash_bytes(data: bytes) -> str`
- Maybe `hash_file(path) -> str`, reading in chunks so big files don't fill memory. (That touches disk, so strictly it could live in `relay_cli` instead. Your call.)

## Talks to
Python's built-in `hashlib`. Used by storage, the loop guard and the sync engine.

## Think about before coding
- Hash the raw bytes, or the text after normalizing line endings? If one laptop runs Windows, this decides whether the loop guard works.
