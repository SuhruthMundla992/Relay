"""What every request passes before any route sees it, and every answer on its way out.

1. A size cap: a request bigger than it may be is refused from its headers, before its body is read.
   Without it, anyone could send 100 MB (no sign-in needed: the token is checked only after
   the body is read) and a few at once would run the server out of memory.
2. Browser safety headers on every answer: no framing of our pages by other sites, https only.

Pure ASGI (not @app.middleware): it must answer before FastAPI reads the body.
"""

from __future__ import annotations

import re

from relay_core.ignore import HARD_MAX

MB = 1024 * 1024
SMALL = 1 * MB  # every request that carries no file: notes, prompts, claims (the biggest is ~100 KB)
# A file travels as base64 inside JSON: 4/3 of its size, plus a little for the rest of the request.
BIG = HARD_MAX * 4 // 3 + 1 * MB
BIG_ROUTES = re.compile(r"/projects/[^/]+/(publish|conflicts/[^/]+/resolve)")
WITH_BODY = {"POST", "PUT", "PATCH", "DELETE"}

SAFE_HEADERS = [
    (b"strict-transport-security", b"max-age=31536000"),  # https only, for a year
    (b"x-frame-options", b"DENY"),  # no other site may show our pages inside its own
    (b"content-security-policy", b"frame-ancestors 'none'"),  # the same, for newer browsers
    (b"x-content-type-options", b"nosniff"),  # a file is what its type says it is
    (b"referrer-policy", b"same-origin"),  # our addresses aren't sent to other sites
]


def cap_for(path: str) -> int:
    return BIG if BIG_ROUTES.fullmatch(path) else SMALL


class Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        refusal = _refusal(scope)
        if refusal is not None:
            status, text = refusal
            return await _answer(send, status, text)

        async def with_headers(message):
            if message["type"] == "http.response.start":
                have = {name.lower() for name, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [
                    (name, value) for name, value in SAFE_HEADERS if name not in have]
            await send(message)

        await self.app(scope, receive, with_headers)


def _refusal(scope) -> tuple[int, str] | None:
    """(status, text) if the request is too big, judged from its headers alone; None to let it in."""
    if scope["method"] not in WITH_BODY:
        return None
    headers = dict(scope.get("headers", []))
    length = headers.get(b"content-length")
    if length is None:
        if headers.get(b"transfer-encoding"):  # a body of unknown size: can't be capped up front
            return 411, "Send the request's size (Content-Length)."
        return None  # no body
    if not length.isdigit():
        return 400, "The request's size isn't a number."
    if int(length) > cap_for(scope["path"]):
        return 413, "That request is too big."
    return None


async def _answer(send, status: int, text: str) -> None:
    body = ('{"detail": "' + text + '"}').encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close"), *SAFE_HEADERS]})
    await send({"type": "http.response.body", "body": body})
