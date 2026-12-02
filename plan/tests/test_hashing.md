# test_hashing.py

**Status:** MVP. Written; all 7 pass.

## Cases covered
- The same bytes always give the same marker.
- Changing one character changes most of the marker, not just one character of it.
- Changing a file back gives its old marker again.
- The marker is always 64 hex characters.
- It matches the official SHA-256 test values for `b""` and `b"abc"`, which proves it's the real algorithm.
- `\r\n` and `\n` give different markers (raw bytes are hashed as-is).
- Passing text instead of bytes raises `TypeError`.
