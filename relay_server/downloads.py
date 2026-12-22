"""The Get Relay page, the install scripts and the package laptops install. See planning/plan/relay_server/downloads.md.

Nothing here needs signing in: it's what people use before they have Relay at all.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse

from relay_core.fingerprint import LOCAL_APP_PORT, fingerprint

FILES = Path(__file__).parent / "install"
# A plain host name or IP address, with an optional port: nothing that could break out of a script or the page.
PLAIN_HOST = re.compile(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?")

router = APIRouter()


def package(request: Request) -> Path | None:
    """The newest Relay package (.whl) in RELAY_DOWNLOADS, or None if this server offers none."""
    folder = request.app.state.settings.downloads
    if folder is None or not folder.is_dir():
        return None
    wheels = sorted(folder.glob("relay-*.whl"), key=lambda p: p.stat().st_mtime)
    return wheels[-1] if wheels else None


def server_address(request: Request) -> str:
    """This server as people outside reach it: the setting if there is one, else the request's own address.

    The request's Host header is whatever the caller typed, so it's only used when it's a plain host name."""
    public = request.app.state.settings.public_url
    if public:
        return public
    host = request.headers.get("host", "")
    if not PLAIN_HOST.fullmatch(host):
        raise HTTPException(400, "That isn't a plain server address.")
    return f"{request.url.scheme}://{host}"


def _filled(name: str, request: Request, wheel: Path) -> str:
    text = (FILES / name).read_text(encoding="utf-8").replace("\r\n", "\n")  # sh can't run Windows line ends
    server, package = server_address(request), wheel.name
    if name.endswith(".html"):
        server, package = html.escape(server), html.escape(package)
    return (text.replace("__SERVER__", server).replace("__PACKAGE__", package)
            .replace("__FINGERPRINT__", fingerprint()).replace("__PORT__", str(LOCAL_APP_PORT)))


def _offered(request: Request) -> Path:
    wheel = package(request)
    if wheel is None:
        raise HTTPException(404, "This server doesn't offer Relay to install.")
    return wheel


@router.get("/", response_class=HTMLResponse)
async def welcome(request: Request) -> HTMLResponse:
    """Install Relay, start it, then sign in: the sign-in button waits until this computer has the right Relay."""
    return HTMLResponse(_filled("welcome.html", request, _offered(request)), headers={"Cache-Control": "no-store"})


@router.get("/get", include_in_schema=False)
async def get_relay() -> RedirectResponse:
    return RedirectResponse("/", status_code=307)  # the old address of the install page


@router.get("/fingerprint")
async def code_fingerprint() -> dict:
    """Which laptop code this server hands out (see relay_core/fingerprint.py)."""
    return {"fingerprint": fingerprint()}


@router.get("/install.ps1", response_class=PlainTextResponse)
async def windows_script(request: Request) -> PlainTextResponse:
    return PlainTextResponse(_filled("install.ps1", request, _offered(request)))


@router.get("/install.sh", response_class=PlainTextResponse)
async def unix_script(request: Request) -> PlainTextResponse:
    return PlainTextResponse(_filled("install.sh", request, _offered(request)))


@router.get("/download/{name}")
async def download(name: str, request: Request) -> FileResponse:
    wheel = _offered(request)
    if name != wheel.name:  # only the one package; never any other file in the folder
        raise HTTPException(404, "No such download.")
    return FileResponse(wheel, media_type="application/octet-stream", filename=wheel.name)
