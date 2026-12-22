"""Remembers which version each file was last synced from. See planning/plan/relay_cli/base_tracker.md.

The "base" is the Base in the three-way merge: how a file looked when you last
synced it. Kept in memory, saved to .relay/bases.json on every change (state,
not history: one entry per file, overwritten). Base contents are cached in
.relay/bases/<hash>, so merges don't need the network.

Crash rule for callers: write the file FIRST, then call set(). The base must
never be ahead of the file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from relay_cli import config
from relay_cli.files import STATE_DIR, write_atomic
from relay_core.hashing import hash_bytes

BASES_FILE = "bases.json"
CACHE_DIR = "bases"  # .relay/bases/<hash>


@dataclass(frozen=True)
class Base:
    version: int  # the project version this file was last synced from
    hash: str  # hash of the stored content (normalized to \n for text)


@dataclass(frozen=True)
class Scan:
    """What changed while the daemon wasn't watching."""

    new: list[str]  # on disk, never synced
    changed: list[str]  # on disk, different from its base
    deleted: list[str]  # has a base, but gone from disk


class BaseTracker:
    def __init__(self, project_root: Path, fetch: Callable[[str], bytes] | None = None):
        """fetch(hash) -> bytes gets content from the server when it isn't cached.

        It's passed in because api_client.py doesn't exist yet, and so tests
        can count how often the network would be used.
        """
        self._root = project_root
        self._fetch = fetch
        raw = config.load(project_root, BASES_FILE, {})
        self._bases = {path: Base(entry["version"], entry["hash"]) for path, entry in raw.items()}

    def get(self, path: str) -> Base | None:
        """The file's base, or None for a file that was never synced."""
        return self._bases.get(_key(path))

    def paths(self) -> list[str]:
        return sorted(self._bases)

    def content(self, path: str) -> bytes:
        """The base content: from the cache, or fetched from the server and cached."""
        base = self._bases.get(_key(path))
        if base is None:
            raise KeyError(f"no base for {path!r}")

        cached = self._cache_path(base.hash)
        if cached.exists():
            data = cached.read_bytes()
            if hash_bytes(data) == base.hash:
                return data
            cached.unlink()  # damaged cache: throw it away and fetch again

        if self._fetch is None:
            raise LookupError(f"base content for {path!r} isn't cached and there's no server to ask")
        data = self._fetch(base.hash)
        if hash_bytes(data) != base.hash:
            raise ValueError(f"the server sent the wrong content for {path!r}")
        self._cache(base.hash, data)
        return data

    def set(self, path: str, version: int, data: bytes, keep_content: bool = True) -> str:
        """Record the new base. Call only AFTER the file itself was written.

        data: the stored content (for text: UTF-8 with \\n line endings).
        keep_content=False for binary files: they're never merged, so only the hash is needed.
        Returns the hash.
        """
        content_hash = hash_bytes(data)
        if keep_content:
            self._cache(content_hash, data)  # cache first: an extra blob is harmless
        self._bases[_key(path)] = Base(version, content_hash)
        self._save()
        return content_hash

    def remove(self, path: str) -> None:
        """The file was deleted, and that synced."""
        if self._bases.pop(_key(path), None) is not None:
            self._save()

    def scan(self, on_disk: dict[str, str]) -> Scan:
        """Compare files on disk {path: hash} with the bases, e.g. when the daemon starts."""
        on_disk = {_key(p): h for p, h in on_disk.items()}
        new, changed = [], []
        for path, current in sorted(on_disk.items()):
            base = self._bases.get(path)
            if base is None:
                new.append(path)
            elif base.hash != current:
                changed.append(path)
        deleted = [p for p in sorted(self._bases) if p not in on_disk]
        return Scan(new, changed, deleted)

    # --- helpers ---

    def _save(self) -> None:
        raw = {path: {"version": b.version, "hash": b.hash} for path, b in self._bases.items()}
        config.save(self._root, BASES_FILE, raw)
        self._prune()

    def _cache_path(self, content_hash: str) -> Path:
        return self._root / STATE_DIR / CACHE_DIR / content_hash

    def _cache(self, content_hash: str, data: bytes) -> None:
        target = self._cache_path(content_hash)
        if not target.exists():  # stored by hash: the same content is only kept once
            write_atomic(self._root, target, data)

    def _prune(self) -> None:
        """Delete cached contents no base points to any more."""
        cache_dir = self._root / STATE_DIR / CACHE_DIR
        if not cache_dir.exists():
            return
        in_use = {b.hash for b in self._bases.values()}
        for blob in cache_dir.iterdir():
            if blob.name not in in_use:
                blob.unlink(missing_ok=True)


def _key(path: str) -> str:
    return path.replace("\\", "/")
