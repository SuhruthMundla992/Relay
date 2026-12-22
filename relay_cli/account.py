"""Google sign-in, shared by the terminal (`relay login`) and the relay app page. See planning/plan/relay_cli/account.md.

Sign-in goes through Supabase with PKCE: the browser does the Google part and comes back to this computer
(127.0.0.1) with a one-time code. Only a sign-in started here counts: its `state` is random and used once,
and the code is useless without the verifier, which never leaves this computer.
The account's token is kept in ~/.relay/account.json, never in a project folder.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import webbrowser
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from relay_cli import config, tls
from relay_cli.daemon import relay_home

ACCOUNT_FILE = "account.json"  # in ~/.relay/: who is signed in with Google, and the account's token
SIGN_IN_WAIT = 600.0  # seconds a Google sign-in may take before it has to start again

DONE_PAGE = """<!doctype html><meta charset="utf-8"><title>Relay</title>
<body style="font-family:system-ui;max-width:32rem;margin:4rem auto;line-height:1.5">
<h2>{title}</h2><p>{text}</p></body>"""


class SignInFailed(Exception):
    """Sign-in didn't finish. The message says why, in plain words."""


# --- Who is signed in on this computer ---

def signed_in(url: str) -> dict | None:
    """{server_url, account_token, email, name} if this computer is signed in to that server."""
    account = config.load(relay_home(), ACCOUNT_FILE, None)
    return account if account and account.get("server_url") == url else None


def save_account(url: str, token: str, email: str, name: str) -> None:
    config.save(relay_home(), ACCOUNT_FILE, {"server_url": url, "account_token": token, "email": email, "name": name})


def forget_account() -> None:
    config.save(relay_home(), ACCOUNT_FILE, None)


# --- The Google sign-in itself ---

def pkce() -> tuple[str, str]:
    """(verifier, challenge): proves the sign-in that comes back is the one this computer started."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(supabase_url: str, back: str, challenge: str, choose: bool = False) -> str:
    """choose: Google asks which account, instead of going on with the one it already knows."""
    query = urlencode({"provider": "google", "redirect_to": back, "code_challenge": challenge,
                       "code_challenge_method": "s256", **({"prompt": "select_account"} if choose else {})})
    return f"{supabase_url}/auth/v1/authorize?{query}"


async def supabase_access_token(supabase_url: str, anon_key: str, code: str, verifier: str) -> str:
    """Swap the code Google sign-in sent back for Supabase's access token."""
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, verify=tls.context(supabase_url)) as http:
            reply = await http.post(f"{supabase_url}/auth/v1/token", params={"grant_type": "pkce"},
                                    json={"auth_code": code, "code_verifier": verifier}, headers={"apikey": anon_key})
    except httpx.HTTPError:
        raise SignInFailed("Couldn't reach Google sign-in. Check the internet connection and try again.") from None
    if reply.status_code != 200 or "access_token" not in reply.json():
        raise SignInFailed("Google sign-in didn't finish. Try again.")
    return reply.json()["access_token"]


Exchange = Callable[[str, str, str, str], Awaitable[str]]


async def code_from_browser(supabase_url: str, challenge: str, *, open_browser: Callable[[str], object],
                            say: Callable[[str], object], wait: float = SIGN_IN_WAIT) -> str:
    """Open Google sign-in in the browser and wait for it to come back to this computer with a code.

    A tiny one-time web server on 127.0.0.1 (a free port) receives it. Anything but the one expected
    address is turned away, and it stops as soon as the sign-in comes back.
    """
    state = secrets.token_urlsafe(24)
    path = f"/sign-in/done/{state}"
    came_back: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
            while (await asyncio.wait_for(reader.readline(), 10)) not in (b"\r\n", b"\n", b""):
                pass  # the headers: not needed
            method, target, *_ = request_line.split() + ["", ""]
            parts = urlsplit(target)
            found = None
            if method != "GET" or parts.path != path or came_back.done():
                status, title, text = "404 Not Found", "Nothing here", "This address isn't waiting for a sign-in."
            else:
                found = {k: v[-1] for k, v in parse_qs(parts.query).items()}
                if found.get("code"):
                    status, title, text = "200 OK", "Signed in to Relay", "You can close this tab and go back to the terminal."
                else:
                    status, title, text = "200 OK", "Sign-in didn't finish", "Go back to the terminal to try again."
            body = DONE_PAGE.format(title=title, text=text).encode()
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
                         f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await writer.drain()
            if found is not None and not came_back.done():
                came_back.set_result(found)  # after the page is sent, so the tab always says what happened
        except (TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()

    listener = await asyncio.start_server(answer, "127.0.0.1", 0)
    try:
        port = listener.sockets[0].getsockname()[1]
        url = authorize_url(supabase_url, f"http://127.0.0.1:{port}{path}", challenge)
        say("Opening Google sign-in in your browser. If it doesn't open, go to:\n" + url)
        open_browser(url)
        try:
            found = await asyncio.wait_for(came_back, wait)
        except TimeoutError:
            raise SignInFailed("Sign-in took too long. Run relay login again.") from None
    finally:
        listener.close()
        await listener.wait_closed()
    if not found.get("code"):
        raise SignInFailed(found.get("error_description") or "Sign-in was cancelled.")
    return found["code"]


async def sign_in(url: str, *, open_browser: Callable[[str], object] | None = None,
                  say: Callable[[str], object] = print, exchange: Exchange | None = None,
                  wait: float = SIGN_IN_WAIT):
    """The whole `relay login`: Google in the browser, then the Relay server's own account token. Saved here."""
    from relay_cli.api_client import ApiClient, Refused  # here, so the fast `relay hook` path never loads it

    open_browser = open_browser or webbrowser.open  # looked up now, so tests can stand in for the browser
    exchange = exchange or supabase_access_token

    async with ApiClient(url) as api:
        try:
            setup = await api.sign_in_setup()
        except Refused:
            setup = None
        if setup is None or not setup.google:
            raise SignInFailed("This Relay server doesn't use Google sign-in, so there's nothing to sign in to.")
        verifier, challenge = pkce()
        code = await code_from_browser(setup.supabase_url, challenge, open_browser=open_browser, say=say, wait=wait)
        access = await exchange(setup.supabase_url, setup.anon_key, code, verifier)
        signed = await api.sign_in(access)
    save_account(url, signed.account_token, signed.account.email, signed.account.name)
    return signed.account
