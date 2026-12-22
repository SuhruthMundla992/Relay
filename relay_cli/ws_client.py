"""Live updates from the server, handed to the sync engine. See planning/plan/relay_cli/ws_client.md.

Keeps one WebSocket open to the hub (relay_server/hub.py). Every time it
connects, it tells the engine `Reconnected`, and the engine catches up on
anything missed while disconnected. So a dropped connection never loses a
change, it only delays it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import socket
from typing import Callable
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from pydantic import ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from relay_cli.api_client import NotAllowed, NotLoggedIn
from relay_cli.config import check_server_url
from relay_cli.sync_engine import Event, Reconnected
from relay_core.schemas import ChangePublished, ConflictOpened, ConflictResolved, server_event

log = logging.getLogger(__name__)

FIRST_WAIT = 1.0  # seconds before the first retry; doubles each time...
LONGEST_WAIT = 30.0  # ...up to this, so a server that's down isn't hammered
OPEN_TIMEOUT = 10.0
PING_EVERY = 20.0  # small "still there?" messages, so a dead connection is noticed

# The hub's close codes (relay_server/hub.py).
UNKNOWN_TOKEN = 4401
NOT_A_MEMBER = 4403


class _NoRedirects(connect):
    """A redirect could send the token to another address, so never follow one."""

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def live_url(server_url: str, project_id: UUID) -> str:
    """https://host -> wss://host/ws/projects/{id} (and http -> ws for this computer)."""
    parts = urlsplit(check_server_url(server_url))
    scheme = "wss" if parts.scheme == "https" else "ws"
    return urlunsplit((scheme, parts.netloc, f"{parts.path.rstrip('/')}/ws/projects/{project_id}", "", ""))


class LiveConnection:
    def __init__(self, server_url: str, token: str, project_id: UUID, submit: Callable[[Event], None],
                 notify: Callable[[str], None] = print, sleep: Callable = asyncio.sleep,
                 alert: Callable[[str, str], None] | None = None):
        self.url = live_url(server_url, project_id)
        # The computer's name, so its owner can tell their laptops apart (and revoke an old one).
        self._headers = {"Authorization": f"Bearer {token}", "X-Relay-Laptop": socket.gethostname().encode("ascii", "ignore").decode()[:60]}
        self._submit = submit  # SyncEngine.submit
        self._notify = notify
        self._alert = alert  # (title, text): a pop-up on the screen, for things that need the person
        self._sleep = sleep  # tests replace it, so waiting takes no real time
        self.connected = False

    async def run(self) -> None:
        """Stay connected until stopped. Raises NotLoggedIn or NotAllowed: retrying can't fix those."""
        wait = FIRST_WAIT
        while True:
            try:
                async with _NoRedirects(self.url, additional_headers=self._headers, open_timeout=OPEN_TIMEOUT,
                                        ping_interval=PING_EVERY, max_size=2**20) as websocket:
                    self.connected = True
                    wait = FIRST_WAIT
                    self._submit(Reconnected())  # catch up on anything missed while disconnected
                    async for message in websocket:
                        self._hand_over(message)
                close = websocket.close_code
            except ConnectionClosed as e:
                close = e.rcvd.code if e.rcvd else None
            except (OSError, TimeoutError, InvalidHandshake) as e:
                log.info("Can't reach the server for live updates (%s). Retrying in %.0fs.", type(e).__name__, wait)
                close = None
            finally:
                self.connected = False

            if close == UNKNOWN_TOKEN:
                raise NotLoggedIn(401, "The server doesn't know this laptop any more. Join the project again.")
            if close == NOT_A_MEMBER:
                raise NotAllowed(403, "This laptop isn't a member of that project.")
            await self._sleep(wait * random.uniform(0.8, 1.2))  # a little randomness, so laptops don't all retry at once
            wait = min(wait * 2, LONGEST_WAIT)

    def _hand_over(self, message: str | bytes) -> None:
        try:
            event = server_event.validate_json(message)
        except (ValidationError, ValueError):
            kind = _kind(message)
            if kind:
                log.debug("Ignoring a %r event this version doesn't know.", kind)  # a newer server's event
            else:
                log.warning("Ignoring a message from the server that isn't an event.")
            return
        if isinstance(event, (ChangePublished, ConflictResolved)):
            self._submit(event)
        elif isinstance(event, ConflictOpened):
            names = " and ".join(p.name for p in event.between)
            self._notify(f"{names} both changed {event.path}. It stays as it is until one of them decides.")
            if self._alert is not None:
                self._alert(f"Conflict in {event.path}",
                            f"{names} both changed the same lines. Open Relay to choose which version to keep.")


def _kind(message: str | bytes) -> str | None:
    try:
        found = json.loads(message)
    except ValueError:
        return None
    return found.get("type") if isinstance(found, dict) else None
