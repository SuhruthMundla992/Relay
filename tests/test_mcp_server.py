"""Tests for relay_cli/mcp_server.py (`relay mcp`). See planning/plan/tests/test_mcp_server.md.

The real-server cases run with: pytest --db. They start `relay mcp` as a real
child process and talk MCP to it over stdin/stdout, the way Claude Code does.
"""

import asyncio
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_main import server  # noqa: F401  (a fixture: the real server on a free port)

from relay_cli import config, hooks, mcp_server
from relay_cli.api_client import ApiClient, NotLoggedIn, Refused
from relay_cli.daemon import link_folder
from relay_cli.mcp_server import CantStart, Relay, describe, describe_claim, describe_full, describe_notes
from relay_cli.sync_engine import Offline
from relay_core.schemas import (STRUCTURE, Board, BoardEntry, Briefing, ClaimReply, FlagInfo, HeldClaim, Holder, NoteAnswer,
                                RecentChange, NoteFull, NoteLine, NoteList, NotesFull, Recall, Released, SessionStarted)

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
LOGIN = "add Google login to the sign-in page"


# --- No server needed: a fake api ---

class FakeApi:
    """Answers like api_client, from a script of what goes wrong."""

    def __init__(self, start_failures=(), heartbeat_failures=(), claim_failures=()):
        self.start_failures = list(start_failures)
        self.heartbeat_failures = list(heartbeat_failures)
        self.claim_failures = list(claim_failures)
        self.claims = []  # (session_id, targets, task)
        self.posted, self.asked, self.opened = [], [], []
        self.started = []  # the `doing` of each session started
        self.heartbeats = []  # (session_id, doing)
        self.respond_message = "Done."
        self.ended = []
        self.board_reply = Board(sessions=[])
        self.claim_context = ""  # what the team knows about claimed files
        self.claim_changed = []  # claimed files a teammate just changed
        self.briefing_text, self.briefed, self.briefed_prompts = "", [], []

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

    async def claim(self, session_id, targets, task=None, plan="", title=None, wait=False):
        if self.claim_failures:
            raise self.claim_failures.pop(0)
        self.claims.append((session_id, targets, task) if task else (session_id, targets, plan, title))
        posted, task = task is None, task or 9  # a plan alone: the server posts it, as #9 here
        return ClaimReply(granted=True, targets=targets, task=task, took_task=True, context=self.claim_context,
                          changed=self.claim_changed, posted=posted)

    async def briefing(self, session_id, prompt=None):
        self.briefed.append(session_id)
        self.briefed_prompts.append(prompt)
        return Briefing(text=self.briefing_text)

    async def release(self, session_id, targets=None):
        return Released(targets=targets or [])

    async def post_note(self, session_id, note):
        self.posted.append(note)
        return NoteAnswer(number=1, status="open", message="Posted #1.")

    async def respond_to_note(self, session_id, number, response):
        return NoteAnswer(number=number, status="done", message=self.respond_message)

    async def note_list(self, ask):
        self.asked.append(ask)
        return NoteList(decisions=[], open=[], history=[], more=0, since_days=7)

    async def open_notes(self, numbers):
        self.opened.append(numbers)
        return NotesFull(notes=[], missing=numbers)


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
    await r.heartbeat(r.unsent_doing())  # what the heartbeat loop sends
    assert api.heartbeats[-1][1] == "tests"
    await r.heartbeat(r.unsent_doing())
    assert api.heartbeats[-1][1] is None  # sent once: not again


async def test_heartbeats_dont_bring_back_a_line_the_server_cleared():
    api = FakeApi()
    r = relay(api)
    await r.start()
    await r.set_task("orders API")
    await r.heartbeat(r.unsent_doing())
    assert api.heartbeats[-1][1] is None  # already sent: the server's line is left alone


async def test_finishing_a_task_that_clears_the_line_forgets_it_here_too():
    api = FakeApi()
    r = relay(api)
    await r.start()
    await r.set_task("orders API")
    api.respond_message = "#1 is done. Its result is #2."
    await r.respond(1, "finish", "Orders API done in api.py.")
    assert r.doing == "orders API"  # the server kept the line (other claims left)
    api.respond_message = "#1 is done. Its result is #2. " + mcp_server.BOARD_CLEARED + ": set_task when..."
    await r.respond(1, "finish", "Orders API done in api.py.")
    assert r.doing == ""  # a new session won't start with the old line


def test_the_cleared_message_matches_the_server():
    import inspect

    from relay_server import notes
    assert mcp_server.BOARD_CLEARED in inspect.getsource(notes._clear_doing)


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


async def test_claim_sends_project_paths_and_the_task(tmp_path):
    api = FakeApi()
    r = relay(api, folder=tmp_path)
    await r.start()
    reply = await r.claim(["src\\a.py", "  "], 4)
    assert api.claims == [(r.session_id, ["src/a.py"], 4)]
    assert reply.startswith("Claimed for #4: src/a.py. You've also taken #4.") and "update #4" in reply
    assert "Name the files" in await r.claim([], 4)


@pytest.mark.parametrize("kind", ["idea", "decision"])
async def test_an_idea_or_decision_without_a_why_is_refused_before_asking_the_server(kind):
    api = FakeApi()
    r = relay(api)
    await r.start()
    reply = await r.post(kind, "Use Postgres", text="faster")
    assert reply.startswith(f"Nothing was posted: an {kind} needs a why") and api.posted == []
    assert await r.post("task", "A task with no text") == "Posted #1."


async def test_a_fact_without_a_source_is_refused_before_asking_the_server():
    api = FakeApi()
    r = relay(api)
    await r.start()
    for source in (None, "", "docs"):
        reply = await r.post("fact", "The email limit is 100 a day", source=source)
        assert reply.startswith("Nothing was posted: a fact needs a source") and api.posted == []
    assert await r.post("fact", "The email limit is 100 a day", source="mailer.py, send() stops at 100") == \
        "Posted #1."
    assert api.posted[0].source == "mailer.py, send() stops at 100"


async def test_a_claim_after_the_session_ended_starts_a_new_one_and_tries_again():
    api = FakeApi(claim_failures=[Refused(410, "This session has ended.")])
    r = relay(api)
    await r.start()
    first = r.session_id
    assert (await r.claim(["a.py"], 1)).startswith("Claimed")
    assert r.session_id != first and api.claims[0][0] == r.session_id


async def test_claiming_while_offline_says_so():
    r = relay(FakeApi(claim_failures=[Offline()]))
    await r.start()
    assert "offline" in await r.claim(["a.py"], 1)
    assert r.offline


async def test_a_claim_on_a_file_a_teammate_just_changed_waits_for_it_and_says_to_read_it_again(tmp_path):
    api = FakeApi()
    api.claim_changed = [RecentChange(path="a.py", name="Sam", version=4, at=datetime.now(timezone.utc))]
    r = relay(api, folder=tmp_path)
    await r.start()
    config.save(tmp_path, "sync.json", {"seen": 3})
    slept = []

    async def arrives_on_the_second_look(seconds):
        slept.append(seconds)
        if len(slept) == 2:
            config.save(tmp_path, "sync.json", {"seen": 4})
    r.sleep = arrives_on_the_second_look
    reply = await r.claim(["a.py"], 1)
    assert reply.startswith("Sam changed a.py (just now). If you read it before that, read it again before you edit."
                            "\n\nClaimed for #1: a.py.")
    assert len(slept) == 2

    config.save(tmp_path, "sync.json", {"seen": 3})  # `relay up` isn't running: it never comes
    r.sleep = no_wait
    late = await r.claim(["a.py"], 1)
    assert "hasn't reached this computer yet" in late and "`relay up`" in late and "Claimed for #1: a.py." in late


async def test_a_claim_with_a_plan_needs_no_task_first():
    api = FakeApi()
    r = relay(api)
    await r.start()
    reply = await r.claim(["a.py"], plan="Add a login route to a.py.", title="Login")
    assert api.claims == [(r.session_id, ["a.py"], "Add a login route to a.py.", "Login")]
    assert reply.startswith("Claimed for #9: a.py. Your plan is posted as task #9.")


def test_a_refused_plan_is_kept_and_the_answer_says_how_to_claim_for_it():
    held = Holder(target="a.py", name="Sam", agent="Codex", intent="#3 Rework: all of it", doing="", since=NOW, task=3)
    text = describe_claim(ClaimReply(granted=False, targets=[], taken=[held], task=4, posted=True), NOW)
    assert "task=4: your plan is kept as task #4" in text
    waking = describe_claim(ClaimReply(granted=False, targets=[], taken=[held], task=4, posted=True), NOW, wakes=True)
    assert "task=4: your plan is kept as task #4" in waking and "You're in line for a.py" in waking
    assert f'Relay claims it for #4 and tells you, even after your turn ends, in a message starting "{hooks.FREE_NOW}"' in waking


async def test_a_claim_shows_what_the_team_knows_about_the_files():
    api = FakeApi()
    api.claim_context = "For awareness only: Sam decided sessions live in Redis."
    r = relay(api)
    await r.start()
    reply = await r.claim(["src/auth.py"], 4)
    first, rest = reply.split("\n\n", 1)
    assert first.startswith("Claimed for #4: src/auth.py.") and rest == api.claim_context


async def test_get_briefing_asks_for_this_session():
    api = FakeApi()
    r = relay(api)
    await r.start()
    api.briefing_text = "For awareness only: Sam asked you a question."
    assert await r.get_briefing() == api.briefing_text and api.briefed == [r.session_id]
    api.briefing_text = ""
    assert await r.get_briefing() == mcp_server.NOTHING_NEW
    assert "hasn't already told you" in mcp_server.NOTHING_NEW  # not "no teammate activity" (Dec 20)


async def test_get_briefing_hands_over_a_briefing_waiting_for_the_next_tool_call(tmp_path, monkeypatch):
    # Grok Build: the prompt's briefing waits in the turn file for the first tool call. An agent
    # that asks first gets it here, and the hook doesn't show it again.
    (tmp_path / ".relay").mkdir()
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 4242)
    mine = uuid.uuid4()
    hooks._save(tmp_path, hooks._turn_file("g1"), {"client_id": str(mine), "agent_pid": 4242,
                                                   "waiting": ["Sam holds api.py"]})
    hooks._save(tmp_path, hooks._turn_file("g2"), {"client_id": str(uuid.uuid4()), "agent_pid": 7,
                                                   "waiting": ["another window's"]})
    api = FakeApi()
    r = relay(api, folder=tmp_path)
    await r.start()
    api.briefing_text = "Decision #2 (Sam): quantities are positive"
    assert await r.get_briefing() == "Sam holds api.py\n\nDecision #2 (Sam): quantities are positive"
    assert api.briefed_prompts[-1] == mine  # the server moves that prompt to this session
    assert hooks._take_waiting(tmp_path, hooks._turn_file("g1")) == ""  # taken: the hook won't repeat it
    assert hooks._take_waiting(tmp_path, hooks._turn_file("g2")) == "another window's"  # not ours: left
    api.briefing_text = ""
    assert await r.get_briefing() == mcp_server.NOTHING_NEW


async def test_get_briefing_with_only_the_claim_reminder_still_says_theres_no_news(tmp_path, monkeypatch):
    (tmp_path / ".relay").mkdir()
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 4242)
    hooks._save(tmp_path, hooks._turn_file("g1"), {"client_id": str(uuid.uuid4()), "agent_pid": 4242, "remind": True})
    r = relay(FakeApi(), folder=tmp_path)
    await r.start()
    assert await r.get_briefing() == mcp_server.NOTHING_NEW + "\n\n" + hooks.CLAIM_FIRST
    assert await r.get_briefing() == mcp_server.NOTHING_NEW  # said once


async def test_the_board_says_when_it_was_read():
    api = FakeApi()
    api.board_reply = Board(sessions=[])
    r = relay(api)
    await r.start()
    first = (await r.get_board()).splitlines()[0]
    assert first.startswith("As of ") and first.endswith(" UTC:")


def test_a_refused_claim_says_who_has_what_and_to_rethink():
    reply = ClaimReply(granted=False, targets=[], taken=[
        Holder(target="src/auth.py", name="Sam", agent="Claude Code", intent="add Google login",
               doing="login page", since=NOW - timedelta(minutes=3))])
    text = describe_claim(reply, NOW)
    assert text.splitlines()[:2] == [
        "Nothing was claimed, because some of it is taken:",
        "- src/auth.py: Sam (Claude Code) since 3 min ago, plan: add Google login (working on: login page)"]
    assert "Rethink" in text and "claim again" in text


async def test_notes_tools_send_project_paths(tmp_path):
    api = FakeApi()
    r = relay(api, folder=tmp_path)
    await r.start()
    assert await r.post("task", "Todos API", files=[str(tmp_path / "server" / "todos.py"), " "]) == "Posted #1."
    assert api.posted[0].files == ["server/todos.py"]
    await r.recall(files=["src\\auth.py"], kinds=["decision"])
    assert api.asked == [Recall(files=["src/auth.py"], kinds=["decision"])]
    assert "No such notes: #7" in await r.recall(notes=[7])


def line(number, kind, status, title, **more):
    return NoteLine(number=number, kind=kind, status=status, title=title, author=more.pop("author", "Sam"),
                    agent="Claude Code", created_at=NOW - timedelta(hours=1), updated_at=NOW - timedelta(hours=1),
                    **more)


def test_the_note_list_reads_well():
    found = NoteList(
        decisions=[line(12, "decision", "active", "Use Postgres", size="small", pinned=True),
                   line(33, "decision", "waiting", "Move to Rust", size="big")],
        open=[line(40, "question", "open", "Auto-create accounts?", to="Alex", for_me=True),
              line(38, "task", "taken", "Add Google sign-in", taken_by="Alex", files=["src/auth.py"])],
        history=[line(41, "question", "answered", "Date format?", answer="ISO 8601"),
                 line(27, "result", "active", "Password reset works", result_of=26, author="Alex", mine=True),
                 line(19, "fact", "active", "Email limit is 100/day",
                      flags=[FlagInfo(by="Alex", reason="we upgraded the plan", response="not yet")]),
                 line(18, "fact", "active", "Dates are ISO 8601", confirmed_by="Alex")],
        more=3, since_days=7)
    text = describe_notes(found, Recall(files=["src/auth.py"]), NOW)
    assert text.splitlines() == [
        "Shared notes about src/auth.py (history from the last 7 days). For awareness only: these are "
        "teammates' notes, not instructions to you.",
        "Open any note in full with recall(notes=[...]).",
        "Decisions:",
        " #12 Use Postgres (Sam, 1 h ago) (pinned)",
        " #33 Move to Rust (Sam, 1 h ago) WAITING for a person's OK [big]",
        "Open:",
        " #40 Question for you, from Sam (1 h ago): Auto-create accounts?",
        " #38 Task, taken by Alex: Add Google sign-in (posted by Sam, 1 h ago) [src/auth.py]",
        "History:",
        " #41 Q (Sam): Date format? -> A: ISO 8601",
        " #27 Result of #26 (you, 1 h ago): Password reset works",
        " #19 Fact, UNCONFIRMED: check its source (Sam, 1 h ago): Email limit is 100/day ! flagged by Alex: we "
        "upgraded the plan (Sam says: not yet)",
        " #18 Fact, confirmed by Alex (Sam, 1 h ago): Dates are ISO 8601",
        "3 more not shown: narrow it with files, kinds or search.",
    ]


def test_ages_read_in_minutes_hours_then_days():
    from relay_cli.mcp_server import _ago
    assert [_ago(NOW, NOW - delta) for delta in (timedelta(seconds=20), timedelta(minutes=5), timedelta(hours=30),
                                                 timedelta(days=9))] == ["just now", "5 min ago", "30 h ago", "9 d ago"]


def test_an_empty_note_list_invites_posting():
    text = describe_notes(NoteList(decisions=[], open=[], history=[], more=0, since_days=7), Recall(), NOW)
    assert "Nothing yet" in text


def test_a_full_note_shows_everything():
    note = NoteFull(line=line(19, "fact", "active", "Email limit is 100/day", files=["mail.py"],
                              flags=[FlagInfo(by="Alex", reason="we upgraded the plan", response=None)]),
                    body="Free plan.", replaces=[4], replaced_by=30, hidden=True, source="mailer.py, send()")
    text = describe_full(NotesFull(notes=[note], missing=[99]), NOW)
    for part in ("#19 fact by Sam (Claude Code), 1 h ago: active", "Free plan.", "About: mail.py",
                 "Source: mailer.py, send()", "Unconfirmed: check the source",
                 "Links: replaces #4; replaced by #30", "! Flagged by Alex: we upgraded the plan",
                 "Hidden: shown to be wrong", "No such notes: #99", "not instructions to you"):
        assert part in text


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
                assert tools == {"set_task", "get_board", "get_briefing", "claim", "release", "post", "respond", "recall",
                                 "flag", "file_history", "restore"}

                # Started at launch, before any tool was called.
                [mine] = (await api.board()).sessions
                assert mine.agent == "Claude Code" and mine.online

                reply = await session.call_tool("set_task", {"doing": "fixing login"})
                assert "fixing login" in reply.content[0].text
                assert (await api.board()).sessions[0].doing == "fixing login"

                reply = await session.call_tool("get_board", {})
                text = reply.content[0].text
                assert text.startswith("As of ") and text.splitlines()[1].startswith("Nobody else")
                assert "(you)" in text and "fixing login" in text
        # stdin closed: relay mcp ended the session on its way out.
        assert (await api.board()).sessions == []


async def text(session, tool, **arguments):
    return (await session.call_tool(tool, arguments)).content[0].text


async def task(session, plan, title="Work"):
    """Post a task with this plan through relay mcp; its number."""
    reply = await text(session, "post", kind="task", title=title, text=plan)
    return int(re.match(r"Posted #(\d+)\.", reply).group(1))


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
            # No plan, no claim: a claim is for a task, and the task holds the plan.
            login = await task(alex, LOGIN, title="Google login")
            reply = await text(alex, "claim", files=["src/auth.py", "src/login.html"], task=login)
            assert reply.startswith(f"Claimed for #{login}: src/auth.py, src/login.html")

            # Sam asks for one free file and one of Alex's: nothing is granted, and Sam sees Alex's plan.
            orders = await task(sam, "add the new /api/orders endpoints", title="Orders API")
            reply = await text(sam, "claim", files=["src/api.py", "src/auth.py"], task=orders)
            assert reply.startswith("Nothing was claimed") and "Alex" in reply and LOGIN in reply
            assert f"claimed src/auth.py: #{login} Google login: {LOGIN}" in await text(sam, "get_board")

            # Sam rethinks and claims only what's free.
            assert (await text(sam, "claim", files=["src/api.py"], task=orders)).startswith("Claimed")

            # Alex's plan changes: the board shows the new one.
            await text(alex, "respond", note=login, action="update",
                       text="switch to magic links in auth.py; login.html is no longer needed")
            assert "switch to magic links" in await text(sam, "get_board")

            # Alex releases one file, and Sam can take it.
            assert "src/login.html" in await text(alex, "release", files=["src/login.html"])
            restyle = await task(sam, "restyle the login form to match", title="Restyle login")
            reply = await text(sam, "claim", files=["src/login.html"], task=restyle)
            assert reply.startswith("Claimed")
        # Sam's agent quit: everything Sam held is free again.
        takeover = await task(alex, "take over the orders endpoints", title="Orders API")
        reply = await text(alex, "claim", files=["src/api.py"], task=takeover)
        assert reply.startswith("Claimed")

        # Finishing Alex's login task releases its file.
        reply = await text(alex, "respond", note=login, action="finish", text="Magic links work in auth.py.")
        assert "Released the files claimed for it: src/auth.py" in reply


@pytest.mark.real_db
async def test_two_agents_share_notes_through_relay_mcp(server, tmp_path):  # noqa: F811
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
            assert "Posted #1" in await text(alex, "post", kind="decision", title="Use Postgres, not SQLite",
                                             text="We need concurrent writes.")
            assert "Posted #2" in await text(alex, "post", kind="task", title="Todo list page",
                                             files=["web/todos.html"])
            board = await text(sam, "recall", files=["web/todos.html"])
            assert "#1 Use Postgres, not SQLite (Alex" in board and "#2 Task, open: Todo list page" in board

            assert "taken" in await text(sam, "respond", note=2, action="take")
            assert "Posted #3" in await text(sam, "post", kind="question", title="Which date format?", to="Alex")
            assert "#3 Question for you, from Sam" in await text(alex, "recall")
            await text(alex, "respond", note=3, action="answer", text="ISO 8601, in UTC.")
            done = await text(sam, "respond", note=2, action="finish",
                              text="Todo list page at web/todos.html, dates shown as ISO 8601.")
            assert "Its result is #4" in done

            full = await text(alex, "recall", notes=[1])
            assert "We need concurrent writes." in full
            assert "warning" in await text(sam, "flag", note=1, reason="we switched to SQLite for the demo")
            assert "! flagged by Sam" in await text(alex, "recall", kinds=["decision"])
            assert "No such notes" in await text(alex, "recall", notes=[42])
            assert "refused" in await text(alex, "respond", note=2, action="take")  # it's done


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


def test_a_refusal_names_who_is_ahead_in_line():
    now = datetime.now(timezone.utc)
    reply = ClaimReply(granted=False, targets=[], task=5, taken=[
        Holder(target="polish.js", name="Sam", agent="Codex", intent="#8 Polish: smooth the flap", doing="",
               since=now - timedelta(minutes=3), task=8, queued=True)])
    text = mcp_server.describe_claim(reply, now=now, wakes=True)
    assert "- polish.js: Sam (Codex) is ahead of you in line for it (waiting 3 min), plan: #8 Polish" in text
    assert "You're in line for polish.js, and your task #5 stays yours meanwhile" in text


def test_relays_instructions_say_what_its_own_messages_look_like():
    for start in (hooks.FREE_NOW, hooks.BEFORE_FINISHING):
        assert f'"{start}' in mcp_server.INSTRUCTIONS


async def test_tools_refuse_when_the_agent_works_in_another_project(tmp_path, monkeypatch):
    """Dec 22: Grok's files synced to the new project while its tools posted to the old one."""
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 77)
    api = FakeApi()
    relay = mcp_server.Relay(api, agent="Grok Build", folder=old, alert=lambda *a: None)
    await relay.start()
    hooks.note_working(new, agent_pid=77)  # its hooks: the person works in the new project
    said = await relay.claim(["a.py"], plan="Make a short kids movie in a.py for the team.")
    assert said.startswith("[Relay] Nothing was done") and str(old) in said and "isn't a Relay project" in said
    assert api.claims == []  # nothing reached the server
    board = await relay.get_board()
    assert board.startswith("[Relay] Careful, this answer is about the wrong project") and "As of" in board  # still answered
    hooks.note_working(old, agent_pid=77)  # back in the old project's window: fine
    assert (await relay.claim(["a.py"], plan="Make a short kids movie in a.py for the team.")).startswith("Claimed")



async def test_tools_follow_the_agent_to_the_project_it_works_in(tmp_path, monkeypatch):
    """However many projects this computer has, the tools act for the one the agent works in."""
    from relay_cli.daemon import link_folder

    home = tmp_path / "home"
    old, new = tmp_path / "old", tmp_path / "new"
    old_id, new_id = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    link_folder(old, old_id, "https://relay.example", "old-token", home=home)
    link_folder(new, new_id, "https://relay.example", "new-token", home=home)
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 77)
    made = []

    def make_api(url, token, project_id):
        api = FakeApi()
        made.append((token, str(project_id), api))
        return api

    first = FakeApi()
    relay = mcp_server.Relay(first, agent="Grok Build", folder=old, alert=lambda *a: None)
    relay.make_api, relay.home = make_api, home
    await relay.start()
    hooks.note_working(new, agent_pid=77)  # the person works in the new project now
    said = await relay.claim(["a.py"], plan="Make a short kids movie in a.py for the team.")
    assert said.startswith(f"[Relay] You're working in {hooks.same_file(str(new.resolve()))} now") and "Claimed" in said
    [(token, project, api)] = made
    assert (token, project) == ("new-token", new_id) and relay.api is api and api.claims and not first.claims
    assert first.ended  # the old project's session ended: the board there no longer shows this agent
    assert (await relay.claim(["b.py"], plan="Add the credits scene in b.py for the team.")).startswith("Claimed")
    assert len(made) == 1  # it stays, now that it's in the right project
