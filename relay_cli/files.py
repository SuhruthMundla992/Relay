"""Safe file writes for the daemon. See planning/plan/relay_cli/files.md.

How sync_engine uses it:
    target = project_path(root, "src/app.py")   # 1. a safe path inside the project
    data = encode_for_disk(target, merged_text)  # 2. the exact bytes to write
    loop_guard.expect_write("src/app.py", hash_bytes(data))  # 3. "this next write is mine"
    write_atomic(root, target, data)             # 4. swap it into place
"""

from __future__ import annotations

import os
import time
from pathlib import Path

STATE_DIR = ".relay"


def project_path(project_root: Path, rel_path: str) -> Path:
    """Turn a project-relative path into a real path, refusing anything outside the project.

    Stops a path like "../../Documents/x" (or an absolute path) from writing
    somewhere else on the laptop, and keeps .git/, .relay/, agent settings and .env
    files off limits, however they're spelled (relay_core.ignore.off_limits).
    """
    root = project_root.resolve()
    target = (root / rel_path).resolve()
    if target == root or not target.is_relative_to(root):
        raise ValueError(f"path is outside the project: {rel_path!r}")
    if target.relative_to(root).parts[0] == STATE_DIR:
        raise ValueError(f"path is inside {STATE_DIR}/: {rel_path!r}")
    # Loaded here: pathspec is slow to load, and the hooks load this file.
    from relay_core.ignore import off_limits

    # Windows reads ".GIT." as .git: check the name as given and as it resolved on disk.
    if off_limits(rel_path) or off_limits(target.relative_to(root).as_posix()):
        raise ValueError(f"Relay never writes this path: {rel_path!r}")
    return target


def encode_for_disk(target: Path, text: str) -> bytes:
    """The bytes to write: `text` in the line-ending style the file already uses.

    Merged text uses "\\n". If the file on disk uses Windows "\\r\\n", convert back,
    so the user's editor and git don't see every line as changed. New files get "\\n".
    """
    text = text.replace("\r\n", "\n")
    if target.exists() and b"\r\n" in target.read_bytes():
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def write_atomic(project_root: Path, target: Path, data: bytes, retries: int = 5) -> None:
    """Replace target's contents with data, all at once.

    Writes a temporary file first, then swaps it into place with os.replace, which
    is all-or-nothing: anyone reading the file sees the old version or the new one,
    never half of each. The temp file lives in .relay/tmp/ so the watcher ignores it
    and it's on the same drive as the target (a swap can't cross drives).
    """
    tmp_dir = project_root / STATE_DIR / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)

    import tempfile  # here: slow to load, and the hooks (hooks.py) load this file

    fd, tmp_name = tempfile.mkstemp(dir=tmp_dir, suffix=".tmp")
    try:
        # Binary mode: Python won't silently turn "\n" into "\r\n" on Windows.
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())  # make sure the bytes are on disk, not just in memory
        if target.exists():
            import shutil

            shutil.copymode(target, tmp_name)  # keep permissions, e.g. executable scripts
        _replace_with_retry(tmp_name, target, retries)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)  # never leave temp files behind
        raise


def _replace_with_retry(src: str, dst: Path, retries: int) -> None:
    """os.replace, retrying briefly if the file is locked.

    On Windows, an editor, antivirus or OneDrive can hold a file open for a moment,
    which makes the swap fail with PermissionError. Waits 0.05s, 0.1s, 0.2s, ...
    """
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == retries - 1:
                raise
            time.sleep(0.05 * 2**attempt)
