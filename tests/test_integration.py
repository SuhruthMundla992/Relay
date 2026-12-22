"""Three folders stay byte-identical through one real server. See planning/plan/tests/test_integration.md.

This is the "done" test for syncing: the real server, three real daemons
(watcher, sync engine, live updates), real files, and waiting on real time.

Run with: pytest --db
"""

import asyncio
import time
from pathlib import Path

import pytest
from test_main import server  # noqa: F401  (a fixture: the real server on a free port)

from relay_cli.api_client import ApiClient
from relay_cli.daemon import link_folder, run_folder

pytestmark = pytest.mark.real_db

WAIT = 30.0  # seconds to wait for every folder to match


def snapshot(folder: Path) -> dict[str, bytes]:
    """Every file in the folder (not Relay's own .relay/) and its exact bytes."""
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file() and ".relay" not in p.relative_to(folder).parts}


async def all_match(folders, expected: dict[str, bytes] | None = None):
    """Wait until every folder holds exactly the same files (and, if given, exactly `expected`)."""
    deadline = time.monotonic() + WAIT
    while True:
        shots = [snapshot(f) for f in folders]
        if all(s == shots[0] for s in shots) and (expected is None or shots[0] == expected):
            return shots[0]
        if time.monotonic() > deadline:
            raise AssertionError(f"folders didn't match: {[sorted(s) for s in shots]}")
        await asyncio.sleep(0.1)


@pytest.fixture
async def three(server, tmp_path):  # noqa: F811
    """Alex makes a project; Sam and Kim join. Each has their own folder, login.json and running Relay."""
    url = f"http://{server}"
    people = {}
    async with ApiClient(url) as anyone:
        made = await anyone.create_project("demo", "Alex")
        people["alex"] = made
        people["sam"] = await anyone.join(made.code, "Sam")
        people["kim"] = await anyone.join(made.code, "Kim")
    folders, notes, tasks = [], [], []
    for name, joined in people.items():
        folder, home = tmp_path / name, tmp_path / f"{name}-home"
        folder.mkdir()
        link_folder(folder, joined.project_id, url, joined.device_token, home=home)
        folders.append(folder)
        tasks.append(asyncio.create_task(run_folder(folder, notify=notes.append, home=home)))
    await asyncio.sleep(1.0)  # everyone connected and caught up
    try:
        yield folders, notes
    finally:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        problems = [r for r in results if isinstance(r, Exception) and not isinstance(r, asyncio.CancelledError)]
        assert not problems, problems


async def test_three_folders_stay_identical(three):
    (alex, sam, kim), notes = three

    # Different files, saved by different people at about the same time.
    (alex / "app.py").write_bytes(b"def main():\n    print('hi')\n")
    (sam / "README.md").write_bytes(b"# Demo\n")
    (kim / "src").mkdir()
    (kim / "src" / "util.py").write_bytes(b"x = 1\n")
    await all_match([alex, sam, kim], {"app.py": b"def main():\n    print('hi')\n", "README.md": b"# Demo\n",
                                       "src/util.py": b"x = 1\n"})

    # The same file, different lines, nearly at once: both edits survive everywhere.
    base = b"one\ntwo\nthree\nfour\nfive\nsix\nseven\n"
    (alex / "list.txt").write_bytes(base)
    await all_match([alex, sam, kim])
    (sam / "list.txt").write_bytes(base.replace(b"one", b"ONE"))
    (kim / "list.txt").write_bytes(base.replace(b"seven", b"SEVEN"))
    shot = await all_match([alex, sam, kim])
    assert shot["list.txt"] == base.replace(b"one", b"ONE").replace(b"seven", b"SEVEN")

    # A binary file and a delete.
    (kim / "logo.png").write_bytes(bytes(range(256)))
    (alex / "README.md").unlink()
    shot = await all_match([alex, sam, kim])
    assert "README.md" not in shot and shot["logo.png"] == bytes(range(256))


async def test_a_folder_that_starts_with_files_shares_them(server, tmp_path):  # noqa: F811
    """`relay up` in a folder that already has code: it's sent to the project for the others."""
    url = f"http://{server}"
    async with ApiClient(url) as anyone:
        made = await anyone.create_project("demo", "Alex")
        joined = await anyone.join(made.code, "Sam")
    alex, sam = tmp_path / "alex", tmp_path / "sam"
    alex.mkdir()
    sam.mkdir()
    (alex / "existing.py").write_bytes(b"print('already here')\n")
    tasks = []
    for folder, person in ((alex, made), (sam, joined)):
        home = tmp_path / f"{folder.name}-home"
        link_folder(folder, person.project_id, url, person.device_token, home=home)
        tasks.append(asyncio.create_task(run_folder(folder, notify=lambda _: None, home=home)))
    try:
        await all_match([alex, sam], {"existing.py": b"print('already here')\n"})
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
