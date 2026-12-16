"""Tests for relay_cli/mcp_server.py (`relay mcp`). See plan/tests/test_mcp_server.md.

The real-server cases run with: pytest --db. They start `relay mcp` as a real
child process and talk MCP to it over stdin/stdout, the way Claude Code does.
"""

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_main import server  # noqa: F401  (a fixture: the real server on a free port)

from relay_cli import mcp_server
from relay_cli.api_client import ApiClient, NotLoggedIn, Refused
from relay_cli.daemon import link_folder
from relay_cli.mcp_server import CantStart, Relay, describe, describe_claim
from relay_cli.sync_engine import Offline
from relay_core.schemas import (STRUCTURE, Board, BoardEntry, ClaimReply, HeldClaim, Holder, Released,
                                SessionStarted)

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
LOGIN = "add Google login to the sign-in page"


# --- No server needed: a fake api ---

class FakeApi:
    """Answers like api_client, from a script of what goes wrong."""

    def __init__(self, start_failures=(), heartbeat_failures=(), claim_failures=()):
        self.start_failures = list(start_failures)
        self.heartbeat_failures = list(heartbeat_failures)
        self.claim_failures = list(claim_failures)
        self.claims = []  # (session_id, targets, intent)
        self.started = []  # the `doing` of each session started
        self.heartbeats = []  # (session_id, doing)
        self.ended = []
        self.board_reply = Board(sessions=[])

    async def start_session(self, agent, doing=""):
        if self.start_failures:
            raise self.start_failures.pop(0)
        self.started.append(doing)
        return SessionStarted(session_id=uuid.uuid4(), heartbeat_every=60)

    async def heartbeat(self, session_id, doing=None):
        await asyncio.sleep(0)  # let other calls run in between, like a real request
        if self.heartbeat_failures:
            raise self.heartbeat_failures.pop(0)
        self.heartbeats.append((session_id, doing))

    async def end_session(self, session_id):
        self.ended.append(session_id)

    async def board(self):
        return self.board_reply

    async def claim(self, session_id, targets, intent=""):
        if self.claim_failures:
            raise self.claim_failures.pop(0)
        self.claims.append((session_id, targets, intent))
        return ClaimReply(granted=True, targets=targets)

    async def release(self, session_id, targets=None):
        return Released(targets=targets or [])


class Alerts(list):
    def __call__(self, title, text):
        self.append(title)


async def no_wait(seconds):
    waits.append(seconds)


waits = []


def relay(api, alerts=None, folder=None):
    waits.clear()
    return Relay(api, alert=alerts if alerts is not None else Alerts(), sleep=no_wait, folder=folder)


async def test_start_retries_twice_then_works():
    api = FakeApi(start_failures=[Offline(), Offline()])
    r = relay(api)
    await r.start()
    assert r.session_id is not None and waits == [2, 4]


async def test_start_gives_up_after_three_tries():
    r = relay(FakeApi(start_failures=[Offline()] * 3))
    with pytest.raises(CantStart, match="Can't reach"):
        await r.start()


async def test_start_does_not_retry_a_lost_login():
    api = FakeApi(start_failures=[NotLoggedIn(401, "We don't know you.")])
    with pytest.raises(CantStart, match="don't know you"):
        await relay(api).start()
    assert waits == []


async def test_a_server_without_sessions_gives_a_reason_not_a_crash():
    api = FakeApi(start_failures=[Refused(404, "Not Found")])
    with pytest.raises(CantStart, match="404.*restarting"):
        await relay(api).start()
    assert waits == []


async def test_offline_then_back_shows_one_popup_each():
    alerts = Alerts()
    api = FakeApi(heartbeat_failures=[Offline(), Offline()])
    r = relay(api, alerts)
    await r.start()
    await r.heartbeat()
    await r.heartbeat()
    assert r.offline and alerts == ["Relay lost its connection"]
    await r.heartbeat()
    assert not r.offline and alerts == ["Relay lost its connection", "Relay reconnected"]


async def test_an_ended_session_is_replaced_and_keeps_its_task():
    api = FakeApi(heartbeat_failures=[Refused(410, "This session has ended.")])
    r = relay(api)
    await r.start()
    first = r.session_id
    r.doing = "fixing login"
    await r.heartbeat()
    assert r.session_id != first and api.started == ["", "fixing login"]


async def test_two_calls_seeing_an_ended_session_start_only_one_new_one():
    ended = Refused(410, "This session has ended.")
    api = FakeApi(heartbeat_failures=[ended, ended])
    r = relay(api)
    await r.start()
    await asyncio.gather(r.heartbeat(), r.heartbeat())
    assert len(api.started) == 2  # the first session and one replacement


async def test_set_task_tidies_the_text_and_sends_it():
    api = FakeApi()
    r = relay(api)
    await r.start()
    reply = await r.set_task("  fixing\nthe   login  ")
    assert api.heartbeats == [(r.session_id, "fixing the login")]
    assert "fixing the login" in reply and r.doing == "fixing the login"
    assert "short description" in await r.set_task("   ")


async def test_set_task_while_offline_says_so_and_is_sent_later():
    api = FakeApi(heartbeat_failures=[Offline()])
    r = relay(api)
    await r.start()
    assert "offline" in await r.set_task("tests")
    await r.heartbeat(r.doing or None)  # what the heartbeat loop sends
    assert api.heartbeats[-1][1] == "tests"


async def test_a_lost_login_stops_relay_and_the_tools_say_why():
    alerts = Alerts()
    r = relay(FakeApi(heartbeat_failures=[NotLoggedIn(401, "We don't know you.")]), alerts)
    await r.start()
    await r.heartbeat()
    assert alerts == ["Relay stopped"]
    assert "don't know you" in await r.get_board()
    assert "don't know you" in await r.set_task("anything")


async def test_ending_says_goodbye_once_and_never_raises():
    api = FakeApi()
    r = relay(api)
    await r.end()  # never started: nothing to end
    await r.start()
    await r.end()
    assert api.ended == [r.session_id]

    async def broken(session_id):
        raise Offline()
    api.end_session = broken
    await r.end()


def test_paths_become_project_paths(tmp_path):
    r = relay(FakeApi(), folder=tmp_path)
    assert r.project_path("src\\auth.py") == "src/auth.py"
    assert r.project_path("./src/auth.py") == "src/auth.py"
    assert r.project_path(str(tmp_path / "src" / "auth.py")) == "src/auth.py"
    assert r.project_path(f" {STRUCTURE} ") == STRUCTURE


async def test_claim_sends_project_paths_and_a_one_line_plan(tmp_path):
    api = FakeApi()
    r = relay(api, folder=tmp_path)
    await r.start()
    reply = await r.claim(["src\\a.py", "  "], "add login\nwith Google   accounts")
    assert api.claims == [(r.session_id, ["src/a.py"], "add login with Google accounts")]
    assert reply.startswith("Claimed: src/a.py")
    assert "Name the files" in await r.claim([], "a plan long enough to count")


@pytest.mark.parametrize("plan", ["", "edit", "fix the bug"])
async def test_a_claim_without_a_plan_is_refused_before_asking_the_server(plan):
    api = FakeApi()
    r = relay(api)
    await r.start()
    reply = await r.claim(["a.py"], plan)
    assert reply.startswith("Nothing was claimed: a claim needs a plan") and api.claims == []


async def test_a_claim_after_the_session_ended_starts_a_new_one_and_tries_again():
    api = FakeApi(claim_failures=[Refused(410, "This session has ended.")])
    r = relay(api)
    await r.start()
    first = r.session_id
    assert (await r.claim(["a.py"], "a plan long enough to count")).startswith("Claimed")
    assert r.session_id != first and api.claims[0][0] == r.session_id


async def test_claiming_while_offline_says_so():
    r = relay(FakeApi(claim_failures=[Offline()]))
    await r.start()
    assert "offline" in await r.claim(["a.py"], "a plan long enough to count")
    assert r.offline


def test_a_refused_claim_says_who_has_what_and_to_rethink():
    reply = ClaimReply(granted=False, targets=[], taken=[
        Holder(target="src/auth.py", name="Sam", agent="Claude Code", intent="add Google login",
               doing="login page", since=NOW - timedelta(minutes=3))])
    text = describe_claim(reply, NOW)
    assert text.splitlines()[:2] == [
        "Nothing was claimed, because some of it is taken:",
        "- src/auth.py: Sam (Claude Code) since 3 min ago, plan: add Google login (working on: login page)"]
    assert "Rethink" in text and "claim again" in text


def entry(name, online=True, doing="fixing login", started=10, seen=0, session_id=None, claims=()):
    return BoardEntry(session_id=session_id or uuid.uuid4(), name=name, agent="Claude Code", doing=doing,
                      started_at=NOW - timedelta(minutes=started), last_seen=NOW - timedelta(minutes=seen),
                      online=online, claims=list(claims))


def test_the_board_reads_well():
    me = uuid.uuid4()
    board = Board(sessions=[entry("Sam", claims=[HeldClaim(target="src/auth.py", intent="add Google login")]),
                            entry("Alex", online=False, doing="", seen=6),
                            entry("Me", session_id=me, started=0)])
    assert describe(board, me, NOW).splitlines() == [
        "- Sam (Claude Code): online, working on: fixing login. Started 10 min ago.",
        "    claimed src/auth.py: add Google login",
        "- Alex (Claude Code): offline for 6 min, was working on: no task set.",
        "- Me (Claude Code) (you): online, working on: fixing login. Started just now.",
    ]


def test_an_empty_board_says_nobody_else_is_working():
    me = uuid.uuid4()
    assert describe(Board(sessions=[entry("Me", session_id=me)]), me, NOW).startswith("Nobody else")


def test_an_unlinked_folder_is_refused(tmp_path):
    from relay_cli.daemon import NotLinked
    with pytest.raises(NotLinked):
        mcp_server.build_server(tmp_path, home=tmp_path)


# --- The real thing: relay mcp as a child process, the real server, the real database ---

async def linked_folder(server, tmp_path, name="Alex"):  # noqa: F811
    async with ApiClient(f"http://{server}") as api:
        made = await api.create_project("demo", name)
    folder, home = tmp_path / "project", tmp_path / "home"
    folder.mkdir(parents=True)
    home.mkdir()
    link_folder(folder, made.project_id, f"http://{server}", made.device_token, home=home)
    return folder, home, ApiClient(f"http://{server}", made.device_token, made.project_id)


def relay_mcp(folder, home):
    env = {**os.environ, "RELAY_HOME": str(home), "RELAY_NO_POPUPS": "1"}
    return StdioServerParameters(command=sys.executable, args=["-m", "relay_cli.main", "mcp", "--folder", str(folder)],
                                 env=env)


@pytest.mark.real_db
async def test_an_agent_session_through_relay_mcp(server, tmp_path):  # noqa: F811
    folder, home, api = await linked_folder(server, tmp_path)
    async with api:
        async with stdio_client(relay_mcp(folder, home)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                assert tools == {"set_task", "get_board", "claim", "release"}

                # Started at launch, before any tool was called.
                [mine] = (await api.board()).sessions
                assert mine.agent == "Claude Code" and mine.online

                reply = await session.call_tool("set_task", {"doing": "fixing login"})
                assert "fixing login" in reply.content[0].text
                assert (await api.board()).sessions[0].doing == "fixing login"

                reply = await session.call_tool("get_board", {})
                text = reply.content[0].text
                assert text.startswith("Nobody else") and "(you)" in text and "fixing login" in text
        # stdin closed: relay mcp ended the session on its way out.
        assert (await api.board()).sessions == []


async def text(session, tool, **arguments):
    return (await session.call_tool(tool, arguments)).content[0].text


@pytest.mark.real_db
async def test_two_agents_claim_through_relay_mcp(server, tmp_path):  # noqa: F811
    alex_folder, alex_home, alex_api = await linked_folder(server, tmp_path / "alex")
    info = await alex_api.info()
    async with ApiClient(f"http://{server}") as anyone:
        joined = await anyone.join(info.code, "Sam")
    sam_folder, sam_home = tmp_path / "sam" / "project", tmp_path / "sam" / "home"
    sam_folder.mkdir(parents=True)
    sam_home.mkdir()
    link_folder(sam_folder, joined.project_id, f"http://{server}", joined.device_token, home=sam_home)

    async with alex_api, stdio_client(relay_mcp(alex_folder, alex_home)) as (ar, aw), ClientSession(ar, aw) as alex:
        await alex.initialize()
        async with stdio_client(relay_mcp(sam_folder, sam_home)) as (sr, sw), ClientSession(sr, sw) as sam:
            await sam.initialize()
            reply = await text(alex, "claim", files=["src/auth.py", "src/login.html"], plan=LOGIN)
            assert reply.startswith("Claimed: src/auth.py, src/login.html")

            # Sam asks for one free file and one of Alex's: nothing is granted, and Sam sees Alex's plan.
            orders = "add the new /api/orders endpoints"
            reply = await text(sam, "claim", files=["src/api.py", "src/auth.py"], plan=orders)
            assert reply.startswith("Nothing was claimed") and "Alex" in reply and LOGIN in reply
            assert "claimed src/auth.py: add Google login to the sign-in page" in await text(sam, "get_board")

            # Sam rethinks and claims only what's free.
            assert (await text(sam, "claim", files=["src/api.py"], plan=orders)).startswith("Claimed")

            # Alex releases one file, and Sam can take it.
            assert "src/login.html" in await text(alex, "release", files=["src/login.html"])
            reply = await text(sam, "claim", files=["src/login.html"], plan="restyle the login form to match")
            assert reply.startswith("Claimed")
        # Sam's agent quit: everything Sam held is free again.
        reply = await text(alex, "claim", files=["src/api.py"], plan="take over the orders endpoints")
        assert reply.startswith("Claimed")


async def test_relay_mcp_that_cannot_reach_the_server_exits_with_a_reason(tmp_path):
    folder, home = tmp_path / "project", tmp_path / "home"
    folder.mkdir()
    home.mkdir()
    link_folder(folder, uuid.uuid4(), "http://127.0.0.1:9", "a-token", home=home)  # nothing listens on port 9
    params = relay_mcp(folder, home)
    process = await asyncio.create_subprocess_exec(
        params.command, *params.args, env=params.env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(process.communicate(), 60)  # 3 tries, 2 s and 4 s apart
    assert process.returncode == 1
    assert "Can't reach the Relay server" in err.decode()
    assert out == b""  # nothing but MCP ever goes to stdout


async def test_relay_mcp_in_an_unlinked_folder_exits_with_a_reason(tmp_path):
    params = relay_mcp(tmp_path, tmp_path)
    process = await asyncio.create_subprocess_exec(
        params.command, *params.args, env=params.env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(process.communicate(), 60)
    assert process.returncode == 1 and "isn't linked" in err.decode() and out == b""
