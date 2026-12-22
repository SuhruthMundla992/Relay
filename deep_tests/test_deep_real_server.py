"""Deep tests against a real uvicorn server on a real socket (no database: lifespan off)."""

import asyncio
import socket

import httpx
import pytest
import uvicorn

from conftest import WHEEL, make_app


@pytest.fixture
async def running(offered):
    app = make_app(RELAY_DOWNLOADS=str(offered))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", port
    server.should_exit = True
    await task


async def raw(port, request: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(65536), 10)
    writer.close()
    return data


async def test_whole_install_flow_over_the_network(running):
    url, _ = running
    async with httpx.AsyncClient(base_url=url) as http:
        page = (await http.get("/", follow_redirects=True)).text
        assert f"irm {url}/install.ps1 | iex" in page
        script = (await http.get("/install.sh")).text
        assert f'server="{url}"' in script and f'package="{WHEEL}"' in script
        assert (await http.get(f"/download/{WHEEL}")).content == b"pretend wheel"


@pytest.mark.parametrize("host", [b'evil.example"><script>alert(1)</script>', b"evil.example\";rm -rf ~;\"",
                                  b"evil.example'$(whoami)'", b"a`b`c"])
async def test_made_up_host_headers_cant_inject(running, host):
    _, port = running
    for path in (b"/get", b"/install.sh", b"/install.ps1"):
        reply = await raw(port, b"GET " + path + b" HTTP/1.1\r\nHost: " + host + b"\r\nConnection: close\r\n\r\n")
        body = reply.split(b"\r\n\r\n", 1)[-1]
        assert b"<script>alert(1)</script>" not in body, (path, reply[:200])
        assert b"rm -rf ~" not in body and b"$(whoami)" not in body and b"a`b`c" not in body, (path, reply[:200])


async def test_head_requests_dont_crash(running):
    url, _ = running
    async with httpx.AsyncClient(base_url=url) as http:
        for path in ("/get", "/install.sh", f"/download/{WHEEL}", "/health"):
            assert (await http.head(path)).status_code in (200, 405), path


async def test_a_hundred_people_at_once(running):
    url, _ = running
    async with httpx.AsyncClient(base_url=url, limits=httpx.Limits(max_connections=100)) as http:
        replies = await asyncio.gather(*[http.get(p) for p in ["/get", "/install.ps1", "/install.sh",
                                                                f"/download/{WHEEL}"] * 25])
    assert all(r.status_code == 200 for r in replies)


async def test_garbage_requests_dont_take_it_down(running):
    url, port = running
    for junk in (b"\x00\x01\x02\r\n\r\n", b"GET /" + b"a" * 20000 + b" HTTP/1.1\r\nHost: x\r\n\r\n",
                 b"GET /download/%ZZ HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"):
        try:
            await raw(port, junk)
        except (ConnectionError, asyncio.TimeoutError):
            pass
    async with httpx.AsyncClient(base_url=url) as http:
        assert (await http.get("/get")).status_code == 200
