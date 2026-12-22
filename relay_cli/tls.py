"""The security certificates for https, loaded once. See planning/plan/relay_cli/api_client.md.

Every httpx client loads the whole list of trusted certificates unless it's handed one. That took about
1.4 seconds each time on the user's computer (Dec 21), and the relay app makes a client for every request.
"""

from __future__ import annotations

import ssl
from functools import lru_cache


@lru_cache(maxsize=1)
def _trusted() -> ssl.SSLContext:
    import httpx

    return httpx.create_ssl_context()


@lru_cache(maxsize=1)
def _nothing_trusted() -> ssl.SSLContext:
    return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # checks certificates, and accepts none


def context(url: str) -> ssl.SSLContext:
    """What to give httpx as `verify` for this address. An http address (only this computer: see
    config.check_server_url) uses no certificates, so none are loaded; if it ever met https, it would fail."""
    return _nothing_trusted() if url.lower().startswith("http://") else _trusted()


def load() -> None:
    """Load them now, so the first https request doesn't wait. Slow: run it in a thread."""
    _trusted()
