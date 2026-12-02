# hashing.py

**Status:** MVP. Written and tested (`tests/test_hashing.py`, 7 cases).

## What it is
Computes a **content hash** for file contents: a short fingerprint, e.g. 64 characters from **SHA-256** (a standard hashing algorithm). The same bytes always produce the same hash, and different bytes practically never do.

## Why it exists
Hashes are used in three places:
- **Loop guard** (`relay_cli/loop_guard.py`): "I just wrote content with this hash, so this save event is my own write. Ignore it."
- **Dedup** (deduplication: storing identical things only once) in `relay_server/storage.py`: contents are stored under their hash, so three copies of the same file take the space of one.
- **Quick comparisons:** two files are identical if their hashes match, without comparing them byte by byte.

## What's in it
- `hash_bytes(data: bytes) -> str`: `hashlib.sha256(data).hexdigest()`. Returns 64 **hex** characters (hexadecimal: digits 0–9 and letters a–f).

That's all. One line of real code, but it's used everywhere.

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| Which algorithm? | **SHA-256** | Built into Python, fast, and two different contents giving the same hash (a **collision**) is so unlikely it never happens in practice. Git is moving to SHA-256 too. |
| Raw bytes or normalized text? | **Raw bytes, exactly as given.** The caller decides which bytes. | The loop guard hashes the exact bytes `files.encode_for_disk` produced (with `\r\n` on Windows), because it has to match what's on disk. The server hashes the stored, `\n`-normalized content for storage. Same function, different bytes. |
| Accept text (`str`) too? | **No.** Text raises `TypeError`. | Text has to become bytes somehow, and *how* (encoding, line endings) changes the hash. Making the caller do `.encode("utf-8")` keeps that choice visible. |
| `hash_file(path)`? | **Not here.** | `relay_core` never touches disk. The daemon reads the file's bytes and calls `hash_bytes`. Files are capped in size, so reading a whole file into memory is fine. |

## Talks to
Python's built-in `hashlib`. Used by storage, the loop guard and the sync engine.
