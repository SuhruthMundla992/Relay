"""A short fingerprint of Relay's laptop code, so the website can tell if a computer has the right files.

The server and each laptop work it out the same way, from the code they have installed (the server installs
the same package laptops download). Same fingerprint: same files. Line ends don't count, so a Windows
checkout and the package agree. Reads the files without importing them.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

PACKAGES = ("relay_cli", "relay_core")
KINDS = (".py", ".html")


def _folder(package: str) -> Path | None:
    spec = find_spec(package)
    if spec is None or not spec.submodule_search_locations:
        return None
    return Path(next(iter(spec.submodule_search_locations)))


@lru_cache(maxsize=1)
def fingerprint() -> str:
    """12 hex characters naming exactly which laptop code is installed here."""
    digest = hashlib.sha256()
    for package in PACKAGES:
        folder = _folder(package)
        if folder is None:
            digest.update(f"{package}: missing\n".encode())
            continue
        for path in sorted(p for p in folder.rglob("*") if p.suffix in KINDS and "__pycache__" not in p.parts):
            digest.update(f"{package}/{path.relative_to(folder).as_posix()}\n".encode())
            digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
            digest.update(b"\n")
    return digest.hexdigest()[:12]


# Where the website looks for Relay on a computer: `relay app` listens here when it can (see local_app.run).
LOCAL_APP_PORT = 47621
