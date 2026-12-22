"""Content hashing (fingerprints). See planning/plan/relay_core/hashing.md."""

import hashlib


def hash_bytes(data: bytes) -> str:
    """A unique marker for these exact bytes: a SHA-256 hash as 64 hex characters.

    Same bytes -> same marker, every time, on every computer.
    Change one byte anywhere -> a completely different marker.
    Raises TypeError for text (str): turn it into bytes first with .encode("utf-8").
    """
    return hashlib.sha256(data).hexdigest()
