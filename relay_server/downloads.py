"""The Get Relay page, the install scripts and the package laptops install. See plan/relay_server/downloads.md.

Nothing here needs signing in: it's what people use before they have Relay at all.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse

FILES = Path(__file__).parent / "install"
SCRIPTS = {"install.ps1": "Windows", "install.sh": "Mac and Linux"}

router = APIRouter()


def package(request: Request) -> Path | None:
    """The newest Relay package (.whl) in RELAY_DOWNLOADS, or None if this server offers none."""
    folder = request.app.state.settings.downloads
    if folder is None or not folder.is_dir():
        return None
    wheels = sorted(folder.glob("relay-*.whl"), key=lambda p: p.stat().st_mtime)
    return wheels[-1] if wheels else None


def server_address(request: Request) -> str:
    """This server as people outside reach it: the setting if there is one, else the request's own address."""
    return request.app.state.settings.public_url or str(request.base_url).rstrip("/")


def _filled(name: str, request: Request, wheel: Path) -> str:
    text = (FILES / name).read_text(encoding="utf-8").replace("\r\n", "\n")  # sh can't run Windows line ends
    return text.replace("__SERVER__", server_address(request)).replace("__PACKAGE__", wheel.name)


def _offered(request: Request) -> Path:
    wheel = package(request)
    if wheel is None:
        raise HTTPException(404, "This server doesn't offer Relay to install.")
    return wheel


@router.get("/", include_in_schema=False)
async def front_page() -> RedirectResponse:
    return RedirectResponse("/get", status_code=307)  # the website will have its own front page


@router.get("/get", response_class=HTMLResponse)
async def get_relay(request: Request) -> HTMLResponse:
    return HTMLResponse(_filled("get.html", request, _offered(request)))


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
