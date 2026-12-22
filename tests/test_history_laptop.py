"""Tests for file history and restores on the laptop: relay_cli/history.py, the relay mcp tools
file_history and restore, the api_client methods, and the relay history / copy / restore
commands. See planning/plan/tests/test_history_laptop.md.

The real-server cases run with: pytest --db
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from test_commands import relay, runner, server_url  # noqa: F401  (server_url: a fixture)
from test_commands import own_home  # noqa: F401  (autouse: each test gets its own login.json)

from relay_cli import config, history
from relay_cli.api_client import ApiClient
from relay_cli.main import app
from relay_cli.mcp_server import Relay
from relay_core.hashing import hash_bytes
from relay_core.schemas import (FileHistory, FileVersion, Moment, PublishChange, RestoreFile, RestoreList,
                                RestoreState, RestoreVote, SessionStarted, Snapshot, SnapshotFile)

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
CONTENT = {"app.py": b"print('old')\n", "src/util.py": b"x = 1\n"}


def snapshot_of(files, moment="version 3", at=3):
    return Snapshot(moment=moment, at_version=at, files=[
        SnapshotFile(path=p, hash=hash_bytes(d), size=len(d), version=1, author="Sam", at=NOW - timedelta(hours=3))
        for p, d in files.items()])


def state(status="waiting", **more):
    base = dict(number=3, status=status, requested_by="Alex", scope="files", moment="version 18", at_version=18,
                delete_new=False, approval="everyone",
                files=[RestoreFile(path="app.py", action="restore", back_to="content", to_version=18, undoes=["Sam"]),
                       RestoreFile(path="new.py", action="keep_new", note="made since then: kept"),
                       RestoreFile(path="auth.py", action="skip_claimed", note="held by Sam's Claude Code for #14")],
                votes=[RestoreVote(name="Sam", approve=None), RestoreVote(name="Kim", approve=True)])
    base.update(more)
    return RestoreState(**base)


class FakeApi:
    """Answers like api_client's history methods."""

    def __init__(self, files=CONTENT, wrong_hash=False):
        self.files = dict(files)
        self.wrong_hash = wrong_hash
        self.snapshots, self.asked, self.looked_up = [], [], []
        self.reply = state()

    async def start_session(self, agent, doing=""):
        return SessionStarted(session_id=uuid.uuid4(), heartbeat_every=60)

    async def snapshot(self, moment, path=None):
        self.snapshots.append((moment, path))
        files = {p: d for p, d in self.files.items() if path is None or p == path}
        return snapshot_of(files)

    async def fetch(self, content_hash):
        if self.wrong_hash:
            return b"something else"
        return next(d for d in self.files.values() if hash_bytes(d) == content_hash)

    async def file_history(self, path, limit=None):
        return FileHistory(path=path, versions=[
            FileVersion(version=5, kind="write", hash="h", size=10, author="Sam", summary="", at=NOW, prompt=52),
            FileVersion(version=2, kind="delete", hash=None, size=None, author="Alex", summary="", at=NOW)])

    async def ask_restore(self, request):
        self.asked.append(request)
        if request.preview_only:
            return state("preview", number=None, votes=[RestoreVote(name="Sam", approve=None)])
        return self.reply

    async def restore(self, number):
        self.looked_up.append(number)
        return state(number=number)


# --- Moments ---

def test_a_moment_is_one_thing_and_a_time_without_a_zone_is_this_computers():
    assert history.moment() is None
    assert history.moment(version=3) == Moment(version=3)
    assert history.moment(before_task=14).before_task == 14
    local = history.moment(time="2026-12-17 15:00").time
    assert local.tzinfo is not None and (local.hour, local.minute) == (15, 0)
    assert history.moment(time="2026-12-17T15:00:00+00:00").time == datetime(2026, 12, 17, 15, tzinfo=timezone.utc)
    with pytest.raises(history.BadMoment, match="one moment only"):
        history.moment(version=3, before_prompt=2)
    with pytest.raises(history.BadMoment, match="isn't a date and time"):
        history.moment(time="yesterday")
    with pytest.raises(history.BadMoment):
        history.moment(version=-1)


# --- Plain words ---

def test_a_files_history_says_who_when_and_which_prompt():
    text = history.describe_history(asyncio.run(FakeApi().file_history("app.py")), now=NOW + timedelta(hours=2))
    assert text.splitlines()[0] == "History of app.py, newest first:"
    assert "- version 5, 2 h ago, Sam: 10 bytes (from prompt #52)" in text
    assert "- version 2, 2 h ago, Alex: deleted" in text


def test_a_snapshot_lists_the_files_and_says_when_some_are_left_out():
    text = history.describe_snapshot(snapshot_of(CONTENT), now=NOW, limit=1)
    assert "The project as of version 3 (version 3): 2 files." in text
    assert "- app.py (version 1, Sam, 3 h ago, 13 bytes)" in text and "1 more not shown." in text


def test_a_restore_says_what_goes_back_whats_left_alone_and_who_must_answer():
    text = history.describe_restore(state())
    assert text.startswith("Restore #3: waiting for Sam.")
    assert "Asked by Alex: files, back to version 18 (version 18)." in text
    assert "- app.py: back to version 18, undoing later changes by Sam" in text
    assert "- new.py: kept (made since then: kept)" in text
    assert "- auth.py: left alone (held by Sam's Claude Code for #14)" in text
    assert "Votes: Kim: approved; Sam: not answered yet" in text or "Sam: not answered yet; Kim: approved" in text

    preview = history.describe_restore(state("preview", number=None, scope="prompt", moment="before prompt #52"))
    assert preview.startswith("Preview of a restore (nothing was stored or changed)")
    assert "undo everything prompt #52 changed" in preview

    done = history.describe_restore(state("applied", first_version=40, last_version=41, approval="none", votes=[]))
    assert "done, as versions 40 to 41" in done and "nobody else's OK is needed" in done
    declined = history.describe_restore(state("declined", status_reason="Sam: I still need it"))
    assert "Restore #3: declined. Sam: I still need it" in declined


def test_the_restore_list_shows_each_ones_state():
    assert history.describe_restores(RestoreList(restores=[])) == "No restores in this project yet."
    text = history.describe_restores(RestoreList(restores=[
        state(), state("cancelled", number=2, scope="project", status_reason="app.py changed since it was asked for")]))
    assert "#3 waiting: Alex asked to files back to version 18 (waiting for Sam)" in text
    assert "#2 cancelled: Alex asked to the whole project back to version 18 (app.py changed" in text


def test_old_content_is_shown_as_text_and_binary_or_long_files_say_so():
    assert history.as_text(b"hello") == "hello"
    assert "Not a text file: 3 bytes" in history.as_text(b"\xff\xfe\x00")
    long = history.as_text(b"a" * 50, limit=10)
    assert long.startswith("a" * 10) and "40 more characters" in long


# --- Open as a copy ---

async def test_a_copy_goes_next_to_the_project_and_never_syncs(tmp_path):
    project = tmp_path / "shop"
    project.mkdir()
    snap, folder = await history.open_copy(FakeApi(), project, Moment(version=3))
    assert folder == tmp_path / "shop (version 3)" and not folder.is_relative_to(project)
    assert (folder / "app.py").read_bytes() == CONTENT["app.py"]
    assert (folder / "src" / "util.py").read_bytes() == CONTENT["src/util.py"]
    assert not (folder / ".relay").exists()  # not linked to Relay: nothing in it syncs
    _, second = await history.open_copy(FakeApi(), project, Moment(version=3))
    assert second == tmp_path / "shop (version 3) 2"  # never into an existing folder


async def test_a_copy_of_one_file(tmp_path):
    project = tmp_path / "shop"
    project.mkdir()
    api = FakeApi()
    snap, folder = await history.open_copy(api, project, Moment(version=3), to=tmp_path / "old", path="app.py")
    assert [f.name for f in folder.iterdir()] == ["app.py"] and api.snapshots[-1][1] == "app.py"


async def test_a_copy_refuses_the_project_folder_a_full_folder_and_wrong_content(tmp_path):
    project = tmp_path / "shop"
    (project / "sub").mkdir(parents=True)
    for inside in (project, project / "sub", tmp_path):
        with pytest.raises(history.CantCopy):
            await history.open_copy(FakeApi(), project, Moment(version=3), to=inside)
    full = tmp_path / "full"
    full.mkdir()
    (full / "keep.txt").write_text("mine")
    with pytest.raises(history.CantCopy, match="isn't empty"):
        await history.open_copy(FakeApi(), project, Moment(version=3), to=full)
    with pytest.raises(history.CantCopy, match="wrong content"):
        await history.open_copy(FakeApi(wrong_hash=True), project, Moment(version=3), to=tmp_path / "x")
    with pytest.raises(history.CantCopy, match="had no files"):
        await history.open_copy(FakeApi(files={}), project, Moment(version=3), to=tmp_path / "y")


# --- The relay mcp tools ---

async def started(api, tmp_path=None):
    relay = Relay(api, alert=lambda *a: None, folder=tmp_path)
    await relay.start()
    return relay


async def test_file_history_lists_versions_reads_old_content_or_lists_the_project(tmp_path):
    relay = await started(FakeApi(), tmp_path)
    assert "History of app.py" in await relay.file_history("app.py")
    old = await relay.file_history(str(tmp_path / "app.py"), version=3)  # a full path works too
    assert "app.py as of version 3: version 1, by Sam" in old and "print('old')" in old
    assert "2 files" in await relay.file_history(version=3)
    assert "Give a file's path" in await relay.file_history()
    assert "one moment only" in await relay.file_history("app.py", version=1, before_task=2)
    missing = await started(FakeApi(files={}), tmp_path)
    assert "new.py didn't exist then" in await missing.file_history("new.py", version=3)


async def test_restore_previews_first_and_only_asks_when_told():
    api = FakeApi()
    relay = await started(api)
    preview = await relay.restore(files=["app.py"], version=18, reason="the login broke")
    assert "Preview of a restore" in preview and "ask=true" in preview
    [first] = api.asked
    assert first.preview_only and first.scope.files == ["app.py"] and first.moment == Moment(version=18)
    assert first.reason == "the login broke" and first.session_id == relay.session_id

    asked = await relay.restore(files=["app.py"], version=18, ask=True)
    assert not api.asked[-1].preview_only
    assert "Restore #3: waiting for Sam" in asked and "don't answer for them" in asked

    assert "Say what to restore" in await relay.restore(version=18)
    assert "Say what to restore" in await relay.restore(files=["a.py"], prompt=2)
    assert "Restore #7" in await relay.restore(number=7) and api.looked_up == [7]


async def test_undoing_a_prompt_sends_no_moment():
    api = FakeApi()
    relay = await started(api)
    await relay.restore(prompt=52)
    assert api.asked[-1].scope.prompt == 52 and api.asked[-1].moment is None


# --- api_client: what goes over the wire ---

async def test_the_snapshot_and_restore_requests():
    seen = []

    def reply(request):
        seen.append(request)
        if request.url.path.endswith("/snapshot"):
            return httpx.Response(200, content=snapshot_of({}).model_dump_json())
        if request.url.path.endswith("/restores"):
            return httpx.Response(200, content=RestoreList(restores=[]).model_dump_json())
        return httpx.Response(200, content=state().model_dump_json())

    project = uuid.uuid4()
    async with ApiClient("https://relay.example", "tok", project, transport=httpx.MockTransport(reply)) as api:
        await api.snapshot(Moment(time=datetime(2026, 12, 17, 15, tzinfo=timezone.utc)), "app.py")
        await api.restores(waiting_only=True)
        await api.cancel_restore(3)
    snap, listed, cancelled = seen
    assert snap.url.params["time"] == "2026-12-17T15:00:00Z" and snap.url.params["path"] == "app.py"
    assert "version" not in snap.url.params
    assert listed.url.params["waiting"] == "true"
    assert (cancelled.method, cancelled.url.path) == ("POST", f"/projects/{project}/restores/3/cancel")


# --- The commands, with the real server ---

def test_the_commands_need_a_moment_and_one_only(tmp_path):
    from test_commands import linked_here

    folder = linked_here(tmp_path)
    assert "Say which moment" in relay("copy", "--folder", folder).output
    assert "one moment only" in relay("restore", "project", "--version", 1, "--before-task", 2,
                                      "--folder", folder).output
    assert "everyone, affected or owner" in relay("settings", "--restores", "nobody", "--folder", folder).output


@pytest.mark.real_db
def test_history_copy_and_restore_from_the_terminal(server_url, tmp_path):  # noqa: F811
    alex = tmp_path / "alex"
    made = relay("create", "demo", "--name", "Alex", "--folder", alex, "--server", server_url)
    assert made.exit_code == 0, made.output
    link = config.load(alex, "settings.json", {})
    project_id = uuid.UUID(link["project_id"])
    token = config.load(tmp_path / "home", "login.json", {})["projects"][str(project_id)]

    async def write_twice():
        async with ApiClient(server_url, token, project_id) as api:
            for n, data in enumerate((b"one\n", b"two\n")):
                await api.publish(PublishChange(request_id=uuid.uuid4(), path="app.py", kind="write",
                                                base_version=n or None, content=data, content_hash=hash_bytes(data)))

    asyncio.run(write_twice())

    shown = relay("history", "app.py", "--folder", alex)
    assert shown.exit_code == 0 and "- version 2" in shown.output and "- version 1" in shown.output, shown.output

    copied = relay("copy", "--version", 1, "--to", tmp_path / "old", "--folder", alex)
    assert copied.exit_code == 0, copied.output
    assert (tmp_path / "old" / "app.py").read_bytes() == b"one\n"
    inside = relay("copy", "--version", 1, "--to", alex / "old", "--folder", alex)
    assert inside.exit_code == 1 and "inside the project folder" in inside.output

    no = runner.invoke(app, ["restore", "files", "app.py", "--version", "1", "--folder", str(alex)], input="n\n")
    assert no.exit_code == 1 and "Preview of a restore" in no.output and "Nothing was asked for" in no.output
    done = relay("restore", "files", "app.py", "--version", 1, "--reason", "two was wrong", "--yes",
                 "--folder", alex)
    assert done.exit_code == 0 and "Restore #1: done, as version 3" in done.output, done.output
    assert "#1 applied" in relay("restore", "list", "--folder", alex).output
    assert "Why: two was wrong" in relay("restore", "show", 1, "--folder", alex).output
    assert "can't be cancelled" in relay("restore", "cancel", 1, "--folder", alex).output

    settings = relay("settings", "--restores", "affected", "--folder", alex)
    assert settings.exit_code == 0 and "Restores:   affected" in settings.output
