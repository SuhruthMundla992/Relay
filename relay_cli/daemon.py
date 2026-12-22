"""Runs Relay for one folder: watcher, sync engine and live updates together. See planning/plan/relay_cli/daemon.md.

main.py's `relay up` calls run_folder(). It's kept apart from the commands so
tests can run several folders at once.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import UUID

from relay_cli import config
from relay_cli.api_client import ApiClient
from relay_cli.base_tracker import BaseTracker
from relay_cli.loop_guard import LoopGuard
from relay_cli.sync_engine import Stop, SyncEngine
from relay_cli.watcher import Watcher
from relay_cli.ws_client import LiveConnection

log = logging.getLogger(__name__)

SETTINGS_FILE = "settings.json"
STOP_TIMEOUT = 15.0  # on Ctrl+C, how long to spend sending what's pending


class NotLinked(Exception):
    """This folder isn't linked to a project yet."""


@dataclass(frozen=True)
class Link:
    """Which project a folder belongs to, and this laptop's key for it."""

    project_id: UUID
    server_url: str
    token: str


def relay_home() -> Path:
    """Where login.json lives. RELAY_HOME lets one computer act as several people (for testing)."""
    return Path(os.environ["RELAY_HOME"]) if os.environ.get("RELAY_HOME") else Path.home()


def link_folder(folder: Path, project_id: UUID, server_url: str, token: str, home: Path | None = None) -> None:
    """Remember the project in the folder, and the token in login.json (never in the folder)."""
    config.save_login(str(project_id), token, server_url, home=home or relay_home())
    settings = config.load(folder, SETTINGS_FILE, {})
    settings.update({"project_id": str(project_id), "server_url": config.check_server_url(server_url)})
    config.save(folder, SETTINGS_FILE, settings)


def read_link(folder: Path, home: Path | None = None) -> Link:
    settings = config.load(folder, SETTINGS_FILE, {})
    if "project_id" not in settings:
        raise NotLinked(f"{folder} isn't linked to a project. Run `relay create` or `relay join` here first.")
    found = config.load_token(settings["project_id"], home=home or relay_home())
    if found is None:
        raise NotLinked("This computer has no key for that project. Run `relay join` again.")
    server_url, token = found
    return Link(UUID(settings["project_id"]), server_url, token)


async def run_folder(folder: Path, notify: Callable[[str], None] = print, home: Path | None = None,
                     alert: Callable[[str, str], None] | None = None) -> None:
    """Sync the folder until cancelled (Ctrl+C), then send what's pending and stop cleanly.

    notify(text): every message, for the log. alert(title, text): the few that need the
    person (a conflict), shown as a pop-up on the screen.
    """
    folder = Path(folder).absolute()
    link = read_link(folder, home)
    config.claim_daemon(folder, port=0)  # one Relay per folder
    api = ApiClient(link.server_url, link.token, link.project_id)
    try:
        bases = BaseTracker(folder)
        guard = LoopGuard()
        engine: SyncEngine | None = None
        watcher = Watcher(folder, lambda report: engine.submit(report), guard, bases)
        engine = SyncEngine(folder, api, bases, guard, watcher, notify=notify)
        live = LiveConnection(link.server_url, link.token, link.project_id, engine.submit, notify=notify,
                              alert=alert)

        watcher.start()
        working = asyncio.create_task(engine.run())
        listening = asyncio.create_task(live.run())
        try:
            done, _ = await asyncio.wait({working, listening}, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()  # a refusal (NotLoggedIn, NotAllowed) stops Relay with its reason
        finally:
            watcher.stop()
            listening.cancel()
            if not working.done():
                engine.submit(Stop())  # send what's pending before stopping
                try:
                    await asyncio.wait_for(asyncio.shield(working), STOP_TIMEOUT)
                except (TimeoutError, asyncio.CancelledError):
                    working.cancel()
            await asyncio.gather(listening, working, return_exceptions=True)
    finally:
        await api.close()
        config.release_daemon(folder)
