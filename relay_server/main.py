"""Starts the server and plugs every part into it. See planning/plan/relay_server/main.md.

Wiring only: no decisions about projects or files belong here.

Run it:   relay-server            (or: python -m relay_server.main)
Once:     relay-server make-key   (adds the key that seals files and prompts to .env)
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from functools import partial

import asyncpg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from relay_server import (accounts, admin, claims, conflicts, downloads, feed, guard, history, hub, limits, notes,
                          people, projects, sessions, sync, vault)
from relay_server.config import ENV_FILE, Settings
from relay_server.db import Database
from relay_server.monitor import Monitor

log = logging.getLogger(__name__)

HOST = "127.0.0.1"  # the default (RELAY_HOST): this computer only
PORT = 8000
SCHEMA = "relay"
SIGN_INS_PER_MINUTE = 20  # from one address: plenty for a person, little for a flood


class AdminLogin(RuntimeError):
    """The server was given the database admin's login outside testing. It won't start."""


def create_app(settings: Settings | None = None, schema: str = SCHEMA) -> FastAPI:
    settings = settings or Settings()
    vault.use(settings.vault)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await app.state.db.connect()  # the database must be reachable before anyone is let in
        if settings.dev_mode:
            log.warning("Dev mode is on: anyone who can reach this server and knows a project code can join "
                        "without signing in. Never put it behind a tunnel or host it.")
        if not settings.dev_mode:
            powers = await app.state.db.admin_powers()
            if powers:  # a real server logs in as relay_app (migration 012), never as the admin
                await app.state.db.close()
                raise AdminLogin(
                    "DATABASE_URL logs in as an admin (it " + ", ".join(powers) + "). Use the relay_app login "
                    "from migration 012 (see relay_server/migrations/012_security.md); only testing "
                    "(RELAY_DEV_MODE=1) may use the admin.")
        try:
            if settings.data_key is None and not settings.dev_mode:
                raise vault.CantStart("There's no RELAY_DATA_KEY, so files and prompts would be saved unprotected. "
                                      "Make one with `relay-server make-key`, then start again.")
            await vault.prepare(app.state.db)
        except vault.CantStart:
            await app.state.db.close()
            raise
        try:
            yield
        finally:
            await app.state.hub.close_all()
            await app.state.db.close()

    # The automatic API pages are a map of every route: only while testing.
    docs = "/docs" if settings.dev_mode else None
    app = FastAPI(title="Relay", lifespan=lifespan, docs_url=docs, redoc_url=None,
                  openapi_url="/openapi.json" if docs else None)
    app.state.settings = settings
    app.state.db = Database(settings.database_url.get_secret_value(), schema=schema, role=settings.database_role)
    app.state.hub = hub.Hub()
    app.state.monitor = Monitor()  # request counts and times, for the operator's dev page
    # Who a Google sign-in belongs to. Tests swap in their own, so they never call Supabase.
    app.state.check_sign_in = partial(accounts.supabase_user, settings)
    app.state.code_guards = accounts.Guards()
    app.state.sign_in_limit = limits.Limit(SIGN_INS_PER_MINUTE, 60)  # per address

    for part in (projects, sync, conflicts, hub, accounts, sessions, claims, notes, feed, history, people, admin,
                 downloads):
        app.include_router(part.router)

    @app.get("/health")
    async def health() -> dict:
        """Is the server up? Says nothing about any project."""
        return {"ok": True}

    @app.middleware("http")
    async def timed(request: Request, call_next):
        """Counts each request by its route (never the real ids in it), how long it took and its status."""
        started, status = time.perf_counter(), 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "(no such route)")
            app.state.monitor.record(f"{request.method} {route}", (time.perf_counter() - started) * 1000, status)

    async def database_trouble(request: Request, error: Exception) -> JSONResponse:
        # A database problem is "try again soon", never "you did something wrong".
        log.error("Database problem on %s %s: %s", request.method, request.url.path, type(error).__name__)
        return JSONResponse({"detail": "The server can't reach its database right now. Try again soon."},
                            status_code=503, headers={"Retry-After": "5"})

    for error in (asyncpg.PostgresError, asyncpg.InterfaceError, OSError):  # TimeoutError is an OSError
        app.add_exception_handler(error, database_trouble)
    app.add_middleware(guard.Guard)  # added last, so it runs first: size cap and safety headers
    return app


def run() -> None:
    import sys

    import uvicorn

    if sys.argv[1:] == ["make-key"]:
        print(vault.make_key(ENV_FILE))
        return
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    uvicorn.run(create_app(settings), host=settings.host, port=PORT, proxy_headers=False)


if __name__ == "__main__":
    run()
