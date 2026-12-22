"""Tests for relay_server/notes.py: the blackboard and the team's memory. See planning/plan/tests/test_notes.md.

The database tests run with: pytest --db
"""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from test_database import World

from relay_core.schemas import (STRUCTURE, ClaimRequest, FlagNote, PostNote, ProjectSettings, Recall,
                                RespondToNote, SessionStart)
from relay_server import claims, notes, sessions
from relay_server.auth import project_member

real_db = pytest.mark.real_db


# --- No database needed ---

def test_every_notes_route_checks_membership():
    routes = [r for r in notes.router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 6
    for route in routes:
        assert "{project_id}" in route.path
        assert project_member in [d.call for d in route.dependant.dependencies], route.path


@pytest.mark.parametrize("mode, size, status", [
    ("free", "small", "active"), ("free", "big", "active"),
    ("mixed", "small", "active"), ("mixed", "big", "waiting"),
    ("strict", "small", "waiting"), ("strict", "big", "waiting"),
])
def test_who_settles_decisions_in_each_mode(mode, size, status):
    assert notes._decision_status(mode, size) == status


def test_relevance_by_file_folder_and_structure():
    assert notes._related(["src/auth.py"], ["src/auth.py"])
    assert notes._related(["src/"], ["src/auth.py"])  # a note about a folder covers its files
    assert notes._related(["src/auth.py"], ["src"])  # asking about a folder covers its files
    assert notes._related([], ["src/auth.py"])  # a note about no file is about everything
    assert notes._related([STRUCTURE], ["web/app.js"])
    assert notes._related(["src/auth.py"], [])  # no files asked: everything
    assert not notes._related(["src/auth.py"], ["web/app.js"])
    assert not notes._related(["src/authx.py"], ["src/auth.py"])


def test_folders_can_end_in_a_slash():
    assert notes._files(["src/", "web/app.js", "src"]) == ["src", "web/app.js"]


def test_a_long_result_keeps_its_full_text():
    title, rest = notes._title_from("word " * 50)
    assert title.endswith("...") and len(title) <= notes.TITLE_MAX and rest.startswith("word")
    assert notes._title_from("Done: added /login/google.") == ("Done: added /login/google.", "")


def test_a_cut_result_title_shows_more_of_its_text_in_lists():
    text = "Added qqq_opens.py. It fetches QQQ daily opens and prints a tally of count, first and last open, " \
           "net change, average, high, and low for the week, then saves them."
    title, body = notes._title_from(text)
    assert title.endswith("...") and "saves them" not in title  # the stored title is cut (the database's limit)
    shown = notes.shown_title(title, body)
    assert shown.endswith("then saves them.")  # lists show the text instead (Dec 20: "averag...")
    assert notes.shown_title("Short result", "") == "Short result"
    assert notes.shown_title("A title that ends... but isn't cut", "some text") == "A title that ends... but isn't cut"


def test_searches_match_percent_and_underscore_literally():
    assert notes._like("50%_off") == "%50\\%\\_off%"


# --- With a database ---

@pytest.fixture
async def w(db):
    world = await World(db).setup()
    world.a = await start(world, world.alex)
    world.s = await start(world, world.sam)
    return world


async def start(w, who):
    return (await sessions.start(w.db, who, SessionStart(agent="Claude Code"))).session_id


WHY = "It keeps every agent on the same page about this."
SOURCE = "tests/test_notes.py, by construction"


async def post(w, who, session_id, kind, title, **more):
    if kind in ("idea", "decision"):
        more.setdefault("body", WHY)  # ideas and decisions must say why (migration 006)
    if kind == "fact":
        more.setdefault("source", SOURCE)  # facts need a source (migration 008)
    return await notes.post(w.db, who, session_id, PostNote(kind=kind, title=title, **more))


async def act(w, who, session_id, number, action, text="", **more):
    return await notes.respond(w.db, who, session_id, number, RespondToNote(action=action, text=text, **more))


async def listed(w, who=None, **ask):
    """{section: [(number, title)]} from recall's short list."""
    found = await notes.recall(w.db, who or w.alex, Recall(**ask))
    return {s: [(n.number, n.title) for n in getattr(found, s)] for s in ("decisions", "open", "history")}


async def full(w, number, who=None):
    [note] = (await notes.recall(w.db, who or w.alex, Recall(notes=[number]))).notes
    return note


async def refused(work, status):
    with pytest.raises(HTTPException) as e:
        await work
    assert e.value.status_code == status
    return e.value.detail


async def mode(w, decision_mode):
    await notes.change_settings(w.db, w.alex, ProjectSettings(decision_mode=decision_mode))


async def age(w, number, days):
    await w.val("UPDATE notes SET created_at = created_at - make_interval(days => $3), "
                "updated_at = updated_at - make_interval(days => $3) WHERE project_id = $1 AND number = $2 "
                "RETURNING 1", w.id, number, days)


@real_db
async def test_posting_numbers_notes_and_the_list_has_three_parts(w):
    assert (await post(w, w.alex, w.a, "decision", "Use Postgres, not SQLite")).number == 1
    assert (await post(w, w.alex, w.a, "task", "Add Google sign-in", files=["src/auth.py"])).number == 2
    assert (await post(w, w.sam, w.s, "fact", "The email API allows 100 calls a minute")).number == 3
    assert await listed(w) == {
        "decisions": [(1, "Use Postgres, not SQLite")],
        "open": [(2, "Add Google sign-in")],
        "history": [(3, "The email API allows 100 calls a minute")]}


@real_db
async def test_titles_are_one_line_and_bodies_are_checked(w):
    reply = await post(w, w.alex, w.a, "fact", "  Dates are\n  ISO 8601  ")
    assert (await full(w, reply.number)).line.title == "Dates are ISO 8601"
    await refused(post(w, w.alex, w.a, "fact", "ok"), 422)
    await refused(post(w, w.alex, w.a, "fact", "A fact", body="bad\x00byte"), 422)
    await refused(post(w, w.alex, w.a, "task", "A task", files=["../outside.py"]), 422)
    await refused(post(w, w.alex, w.a, "idea", "An idea", to="Sam"), 422)  # only questions and tasks are aimed
    await refused(post(w, w.alex, w.a, "task", "A task", size="big"), 422)


@real_db
@pytest.mark.parametrize("kind", ["idea", "decision"])
async def test_ideas_and_decisions_must_say_why(w, kind):
    for body in ("", "because", " " * 40, "short reason here"):
        detail = await refused(post(w, w.alex, w.a, kind, "Use Postgres", body=body), 422)
        assert "needs a why" in detail
    assert (await post(w, w.alex, w.a, kind, "Use Postgres", body="We need several writers at once.")).number
    # Tasks, questions and facts can leave the text out: their title often says enough.
    for other in ("task", "question", "fact"):
        assert (await post(w, w.alex, w.a, other, f"A {other} with no text")).number


@real_db
async def test_the_database_refuses_an_idea_or_decision_without_a_why(w):
    with pytest.raises(Exception, match="notes_need_a_why"):
        await w.val("INSERT INTO notes (project_id, number, kind, status, title, body, size, author, agent) "
                    "VALUES ($1, 99, 'decision', 'active', 'No reason', '   ', 'small', $2, 'Claude Code') "
                    "RETURNING id", w.id, w.alex.id)


@real_db
async def test_decision_modes(w):
    assert (await post(w, w.alex, w.a, "decision", "Small default decision")).status == "active"
    big = await post(w, w.alex, w.a, "decision", "Switch to Rust", size="big")
    assert big.status == "waiting" and "person's OK" in big.message
    await mode(w, "free")
    assert (await post(w, w.alex, w.a, "decision", "Anything goes", size="big")).status == "active"
    await mode(w, "strict")
    assert (await post(w, w.alex, w.a, "decision", "Even small ones wait")).status == "waiting"
    # Waiting decisions show, marked, so nobody acts as if they were settled or forgets them.
    statuses = {n.title: n.status for n in (await notes.recall(w.db, w.alex, Recall())).decisions}
    assert statuses["Switch to Rust"] == "waiting" and statuses["Anything goes"] == "active"


@real_db
async def test_a_person_approves_a_waiting_decision(w):
    big = await post(w, w.alex, w.a, "decision", "Switch to Rust", size="big")
    approved = await act(w, w.sam, w.s, big.number, "approve")
    assert approved.status == "active" and (await full(w, big.number)).approved_by == "Sam"
    await refused(act(w, w.sam, w.s, big.number, "approve"), 409)


@real_db
async def test_bumping_a_settled_decision_sends_it_back_for_an_ok(w):
    small = await post(w, w.alex, w.a, "decision", "Use Redis for sessions")
    bumped = await act(w, w.sam, w.s, small.number, "bump")
    assert bumped.status == "waiting" and "OK" in bumped.message
    assert (await full(w, small.number)).line.size == "big"


@real_db
async def test_taking_finishing_and_the_result(w):
    task = await post(w, w.alex, w.a, "task", "Todos API", files=["server/todos.py"])
    await act(w, w.sam, w.s, task.number, "take")
    assert (await notes.recall(w.db, w.alex, Recall())).open[0].taken_by == "Sam"
    assert "already taken by Sam" in await refused(act(w, w.alex, w.a, task.number, "take"), 409)
    await refused(act(w, w.alex, w.a, task.number, "finish", "Alex can't finish Sam's task"), 409)
    await refused(act(w, w.sam, w.s, task.number, "finish", "done"), 422)  # a result needs a sentence

    done = await act(w, w.sam, w.s, task.number, "finish", "CRUD for todos at /api/todos; dates are ISO 8601.",
                     files=["server/models.py"])
    assert done.status == "done" and done.created
    # Tidied: the finished task leaves the list and its result speaks for it.
    found = await notes.recall(w.db, w.alex, Recall(files=["server/todos.py"]))
    assert found.open == [] and [(n.number, n.result_of) for n in found.history] == [(done.created, task.number)]
    result = await full(w, done.created)
    assert set(result.line.files) == {"server/todos.py", "server/models.py"}
    assert (await full(w, task.number)).results == [done.created]


@real_db
async def test_two_agents_taking_one_task_at_the_same_instant(w):
    task = await post(w, w.alex, w.a, "task", "Todos API")
    results = await asyncio.gather(act(w, w.alex, w.a, task.number, "take"), act(w, w.sam, w.s, task.number, "take"),
                                   return_exceptions=True)
    assert sorted(type(r).__name__ for r in results) == ["HTTPException", "NoteAnswer"]


@real_db
async def test_dropping(w):
    mine = await post(w, w.alex, w.a, "task", "Maybe later")
    await refused(act(w, w.sam, w.s, mine.number, "drop"), 409)  # not Sam's
    assert (await act(w, w.alex, w.a, mine.number, "drop", "not needed after all")).status == "dropped"
    assert (await listed(w))["open"] == []
    assert (await full(w, mine.number)).closed_reason == "not needed after all"


@real_db
async def test_questions_answers_and_questions_for_someone(w):
    q = await post(w, w.sam, w.s, "question", "What date format does the API return?", files=["server/todos.py"])
    await act(w, w.alex, w.a, q.number, "answer", "ISO 8601 in UTC, e.g. 2026-12-16T10:00:00Z. See server/todos.py")
    [line] = (await notes.recall(w.db, w.sam, Recall())).history
    assert line.status == "answered" and line.answer.startswith("ISO 8601")
    assert (await full(w, q.number)).answered_by == "Alex"
    await refused(act(w, w.alex, w.a, q.number, "answer", "again"), 409)

    await refused(post(w, w.sam, w.s, "question", "Who knows this?", to="Nobody"), 422)
    aimed = await post(w, w.sam, w.s, "question", "Why JWT cookies?", to="alex", files=["src/auth.py"])
    # Shown to Alex first, even when Alex asks about other files; to Sam it's just another open item.
    [line] = (await notes.recall(w.db, w.alex, Recall(files=["web/app.js"]))).open
    assert line.number == aimed.number and line.for_me and line.to == "Alex"
    assert (await notes.recall(w.db, w.sam, Recall(files=["web/app.js"]))).open == []


@real_db
async def test_ideas_become_decisions_when_a_teammate_agrees(w):
    idea = await post(w, w.alex, w.a, "idea", "Use Postgres instead of SQLite",
                      body="Two agents writing at once keeps locking the SQLite file.", files=["server/db.py"])
    assert "can't agree to your own idea" in await refused(act(w, w.alex, w.a, idea.number, "agree"), 409)
    agreed = await act(w, w.sam, w.s, idea.number, "agree")
    assert agreed.status == "agreed" and agreed.created
    decision = await full(w, agreed.created)
    assert (decision.line.kind, decision.line.status, decision.line.author, decision.body, decision.line.files) == \
        ("decision", "active", "Alex", "Two agents writing at once keeps locking the SQLite file.",
         ["server/db.py"])
    assert (await full(w, idea.number)).became == agreed.created
    assert await listed(w) == {"decisions": [(agreed.created, "Use Postgres instead of SQLite")],
                               "open": [], "history": []}  # the agreed idea is tidied away


@real_db
async def test_a_big_idea_agreed_still_waits_for_a_person_in_mixed_mode(w):
    idea = await post(w, w.alex, w.a, "idea", "Rewrite the frontend in Svelte", size="big")
    agreed = await act(w, w.sam, w.s, idea.number, "agree")
    assert (await full(w, agreed.created)).line.status == "waiting"


@real_db
async def test_turning_ideas_and_waiting_decisions_down(w):
    idea = await post(w, w.alex, w.a, "idea", "Use MongoDB")
    assert (await act(w, w.sam, w.s, idea.number, "reject", "We need joins")).status == "rejected"
    assert (await full(w, idea.number)).closed_reason == "We need joins"
    assert (await listed(w))["history"] == [(idea.number, "Use MongoDB")]  # so nobody proposes it again
    settled = await post(w, w.alex, w.a, "decision", "Use Postgres")
    await refused(act(w, w.sam, w.s, settled.number, "reject"), 409)  # settled: replace it instead


@real_db
async def test_a_newer_decision_replaces_an_older_one(w):
    old = await post(w, w.alex, w.a, "decision", "Use SQLite")
    new = await post(w, w.sam, w.s, "decision", "Use Postgres, not SQLite", replaces=[old.number])
    assert (await listed(w))["decisions"] == [(new.number, "Use Postgres, not SQLite")]
    assert (await full(w, old.number)).replaced_by == new.number
    assert (await full(w, new.number)).replaces == [old.number]
    await refused(post(w, w.alex, w.a, "decision", "Use MySQL", replaces=[old.number]), 422)  # not current
    task = await post(w, w.alex, w.a, "task", "A task")
    await refused(post(w, w.alex, w.a, "decision", "Something", replaces=[task.number]), 422)


@real_db
async def test_a_waiting_replacement_replaces_only_once_approved(w):
    old = await post(w, w.alex, w.a, "decision", "Use SQLite")
    new = await post(w, w.sam, w.s, "decision", "Move to Postgres", size="big", replaces=[old.number])
    assert {n.number for n in (await notes.recall(w.db, w.alex, Recall())).decisions} == {old.number, new.number}
    await act(w, w.alex, w.a, new.number, "approve")
    assert (await listed(w))["decisions"] == [(new.number, "Move to Postgres")]


@real_db
async def test_flagging_warns_and_the_author_can_agree(w):
    fact = await post(w, w.sam, w.s, "fact", "Email limit is 100/day")
    flagged = await notes.flag(w.db, w.alex, w.a, fact.number, FlagNote(reason="we upgraded the plan last week"))
    assert "warning" in flagged.message
    [line] = (await notes.recall(w.db, w.sam, Recall())).history
    assert [(f.by, f.reason) for f in line.flags] == [("Alex", "we upgraded the plan last week")]
    await refused(notes.flag(w.db, w.alex, w.a, fact.number, FlagNote(reason="saying it twice now")), 409)
    await refused(act(w, w.alex, w.a, fact.number, "agree_flag"), 409)  # only the author

    await act(w, w.sam, w.s, fact.number, "agree_flag")
    assert (await listed(w))["history"] == []
    assert (await full(w, fact.number)).hidden


@real_db
async def test_the_author_can_disagree_and_a_person_dismisses_the_flag(w):
    fact = await post(w, w.sam, w.s, "fact", "Email limit is 100/day")
    await notes.flag(w.db, w.alex, w.a, fact.number, FlagNote(reason="we upgraded the plan last week"))
    await act(w, w.sam, w.s, fact.number, "disagree_flag", "The upgrade hasn't gone through yet")
    [line] = (await notes.recall(w.db, w.alex, Recall())).history
    assert line.flags[0].response == "The upgrade hasn't gone through yet"
    await act(w, w.alex, w.a, fact.number, "dismiss_flag")
    [line] = (await notes.recall(w.db, w.alex, Recall())).history
    assert line.flags == []  # settled: the warning is gone and the note is back to normal


@real_db
async def test_a_second_person_flagging_hides_the_note(w):
    third, third_token = await w.join("Kim")
    k = await start(w, third)
    fact = await post(w, w.alex, w.a, "fact", "The API is rate limited at 10/s")
    await notes.flag(w.db, w.sam, w.s, fact.number, FlagNote(reason="it's 100 per second now"))
    hidden = await notes.flag(w.db, third, k, fact.number, FlagNote(reason="the limit was raised to 100"))
    assert "second person" in hidden.message and (await full(w, fact.number)).hidden
    open_flags = await w.val("SELECT count(*) FROM note_flags WHERE project_id = $1 AND status = 'open'", w.id)
    assert open_flags == 0  # settled flags are closed


@real_db
async def test_flagging_your_own_note_hides_it_and_a_person_can_uphold(w):
    mine = await post(w, w.alex, w.a, "fact", "Wrong thing I wrote")
    assert "hidden" in (await notes.flag(w.db, w.alex, w.a, mine.number, FlagNote(reason="I got this one wrong"))).message
    other = await post(w, w.alex, w.a, "fact", "Another wrong thing")
    await notes.flag(w.db, w.sam, w.s, other.number, FlagNote(reason="this is not right at all"))
    await act(w, w.sam, w.s, other.number, "uphold_flag")
    assert (await full(w, other.number)).hidden
    await refused(act(w, w.sam, w.s, other.number, "take"), 409)  # hidden notes can't be changed


@real_db
async def test_recall_by_files_keeps_decisions_and_drops_unrelated(w):
    await post(w, w.alex, w.a, "decision", "Use Postgres")
    await post(w, w.alex, w.a, "task", "Fix the login bug", files=["src/auth.py"])
    await post(w, w.alex, w.a, "task", "Restyle the header", files=["web/header.css"])
    await post(w, w.alex, w.a, "fact", "Folder rule", files=["src/"])
    await post(w, w.alex, w.a, "fact", "Layout: src/ for the server", files=[STRUCTURE])
    found = await listed(w, files=["src/auth.py"])
    assert found["decisions"] == [(1, "Use Postgres")]
    assert found["open"] == [(2, "Fix the login bug")]
    assert sorted(found["history"]) == [(4, "Folder rule"), (5, "Layout: src/ for the server")]


@real_db
async def test_old_history_needs_a_wider_window_or_a_search(w):
    old_fact = await post(w, w.alex, w.a, "fact", "The 100% legacy_rate is in config")
    old_decision = await post(w, w.alex, w.a, "decision", "Use Postgres")
    old_task = await post(w, w.alex, w.a, "task", "Still open after ages")
    for n in (old_fact.number, old_decision.number, old_task.number):
        await age(w, n, 10)
    found = await listed(w)
    assert found["history"] == []  # older than the project's 7 days
    assert found["decisions"] and found["open"]  # decisions and open work always show
    assert (await listed(w, since_days=30))["history"] == [(old_fact.number, "The 100% legacy_rate is in config")]
    assert (await listed(w, search="100% legacy_"))["history"] == [(old_fact.number, "The 100% legacy_rate is in config")]
    assert (await listed(w, search="10_% legacy"))["history"] == []  # _ isn't a wildcard
    await notes.change_settings(w.db, w.alex, ProjectSettings(history_days=30))
    assert (await listed(w))["history"] == [(old_fact.number, "The 100% legacy_rate is in config")]


@real_db
async def test_pinned_notes_always_show_and_come_first(w):
    first = await post(w, w.alex, w.a, "decision", "Use Postgres")
    await post(w, w.alex, w.a, "decision", "Use pytest")
    old = await post(w, w.alex, w.a, "fact", "Deploys go through Railway")
    await age(w, old.number, 30)
    await act(w, w.alex, w.a, first.number, "pin")
    await act(w, w.alex, w.a, old.number, "pin")
    found = await notes.recall(w.db, w.sam, Recall())
    assert found.decisions[0].number == first.number and found.decisions[0].pinned
    assert [n.number for n in found.history] == [old.number]
    await act(w, w.alex, w.a, old.number, "unpin")
    assert (await listed(w))["history"] == []


@real_db
async def test_only_some_kinds(w):
    await post(w, w.alex, w.a, "decision", "Use Postgres")
    await post(w, w.alex, w.a, "task", "A task")
    assert await listed(w, kinds=["decision"]) == {"decisions": [(1, "Use Postgres")], "open": [], "history": []}


@real_db
async def test_the_list_is_capped_and_says_how_many_more(w):
    for i in range(notes.LIST_LIMIT + 5):
        await post(w, w.alex, w.a, "fact", f"Fact number {i}")
    found = await notes.recall(w.db, w.alex, Recall())
    assert len(found.history) == notes.LIST_LIMIT and found.more == 5


@real_db
async def test_opening_notes_in_full_reports_missing_ones(w):
    note = await post(w, w.alex, w.a, "fact", "A fact", body="With more detail here.")
    found = await notes.recall(w.db, w.sam, Recall(notes=[note.number, 999]))
    assert found.notes[0].body == "With more detail here." and found.missing == [999]
    assert not found.notes[0].line.mine and (await full(w, note.number, w.alex)).line.mine


@real_db
async def test_writing_about_a_claimed_file_keeps_the_claim_in_use(w):
    mine = await post(w, w.alex, w.a, "task", "Google sign-in", body="add Google sign-in to auth.py")
    await claims.claim(w.db, w.alex, w.a, ClaimRequest(targets=["src/auth.py"], task=mine.number))
    await w.val("UPDATE claims SET claimed_at = claimed_at - interval '30 minutes', "
                "renewed_at = renewed_at - interval '30 minutes' WHERE project_id = $1 RETURNING 1", w.id)
    await post(w, w.alex, w.a, "fact", "auth.py needs the GOOGLE_ID variable", files=["src/auth.py"])
    theirs = await post(w, w.sam, w.s, "task", "Login typo", body="fix a typo in the login error message")
    reply = await claims.claim(w.db, w.sam, w.s, ClaimRequest(targets=["src/auth.py"], task=theirs.number))
    assert not reply.granted


@real_db
async def test_a_fact_needs_a_source(w):
    for source in (None, "", "   ", "the docs"):
        detail = await refused(post(w, w.alex, w.a, "fact", "Email limit is 100 a day", source=source), 422)
        assert "source" in detail
    reply = await post(w, w.alex, w.a, "fact", "Email limit is 100 a day", source="  mailer.py,\n send() stops at 100 ")
    assert "unconfirmed" in reply.message
    note = await full(w, reply.number)
    assert note.source == "mailer.py, send() stops at 100" and note.line.confirmed_by is None
    # Other kinds may give a source too, but needn't.
    task = await post(w, w.alex, w.a, "task", "Raise the limit", source="Resend pricing page")
    assert (await full(w, task.number)).source == "Resend pricing page"


@real_db
async def test_the_database_refuses_a_fact_without_a_source(w):
    with pytest.raises(Exception, match="facts_need_a_source"):
        await w.val("""INSERT INTO notes (project_id, number, kind, status, title, author, agent)
                       VALUES ($1, 1, 'fact', 'active', 'No source', $2, 'Claude Code') RETURNING id""",
                    w.id, w.alex.id)


@real_db
async def test_a_teammate_confirms_a_fact_once(w):
    fact = await post(w, w.alex, w.a, "fact", "Dates are ISO 8601", source="api/dates.py, to_iso()")
    assert "different person" in await refused(act(w, w.alex, w.a, fact.number, "confirm"), 409)

    reply = await act(w, w.sam, w.s, fact.number, "confirm", "read to_iso(): it returns isoformat()")
    assert "confirmed" in reply.message
    note = await full(w, fact.number)
    assert note.line.confirmed_by == "Sam" and note.confirm_note == "read to_iso(): it returns isoformat()"
    [line] = [n for n in (await notes.recall(w.db, w.alex, Recall())).history if n.number == fact.number]
    assert line.confirmed_by == "Sam"

    assert "already confirmed by Sam" in await refused(act(w, w.sam, w.s, fact.number, "confirm"), 409)


@real_db
async def test_only_current_facts_can_be_confirmed(w):
    task = await post(w, w.alex, w.a, "task", "A task")
    await refused(act(w, w.sam, w.s, task.number, "confirm"), 409)
    old = await post(w, w.alex, w.a, "fact", "Limit is 100", source="mailer.py, send()")
    new = await post(w, w.alex, w.a, "fact", "Limit is 1000", source="Resend upgrade email", replaces=[old.number])
    assert f"replaced by #{new.number}" in await refused(act(w, w.sam, w.s, old.number, "confirm"), 409)
    await w.val("UPDATE notes SET hidden_at = now() WHERE project_id = $1 AND number = $2 RETURNING 1",
                w.id, new.number)
    await refused(act(w, w.sam, w.s, new.number, "confirm"), 409)  # hidden as wrong


@real_db
async def test_the_database_refuses_self_confirmation(w):
    fact = await post(w, w.alex, w.a, "fact", "Dates are ISO 8601")
    with pytest.raises(Exception, match="not_confirmed_by_its_author"):
        await w.val("UPDATE notes SET confirmed_by = author, confirmed_at = now() "
                    "WHERE project_id = $1 AND number = $2 RETURNING 1", w.id, fact.number)


@real_db
async def test_sessions_must_be_yours_and_running(w):
    await refused(post(w, w.sam, w.a, "fact", "Using Alex's session"), 404)
    await refused(post(w, w.alex, uuid.uuid4(), "fact", "A made-up session"), 404)
    await sessions.end(w.db, w.alex, w.a)
    await refused(post(w, w.alex, w.a, "fact", "After quitting"), 410)


@real_db
async def test_notes_never_cross_projects(w, db):
    other = await World(db).setup()
    await post(w, w.alex, w.a, "decision", "Use Postgres")
    assert await listed(other, other.alex) == {"decisions": [], "open": [], "history": []}
    await refused(act(other, other.alex, await start(other, other.alex), 1, "take"), 404)


@real_db
async def test_only_the_owner_changes_settings_when_there_is_one(w):
    account = await w.val("INSERT INTO accounts (auth_id, email, name) VALUES ($1, 'a@example.com', 'Alex') "
                          "RETURNING id", f"test-{uuid.uuid4()}")
    await w.val("UPDATE projects SET owner = $2 WHERE id = $1 RETURNING 1", w.id, account)
    await w.val("UPDATE members SET account_id = $2 WHERE id = $1 RETURNING 1", w.alex.id, account)
    await refused(notes.change_settings(w.db, w.sam, ProjectSettings(decision_mode="free")), 403)
    assert (await notes.change_settings(w.db, w.alex, ProjectSettings(decision_mode="free"))).decision_mode == "free"
    assert (await notes.settings(w.db, w.id)).history_days == 7
    # The settings say who owns it, and whether the member asking may change them (so the app shows owner settings).
    as_alex, as_sam = await notes.settings(w.db, w.id, w.alex), await notes.settings(w.db, w.id, w.sam)
    assert (as_alex.owner, as_alex.you_can_change) == ("Alex", True)
    assert (as_sam.owner, as_sam.you_can_change) == ("Alex", False)


@real_db
async def test_with_no_owner_anyone_may_change_the_settings(w):
    found = await notes.settings(w.db, w.id, w.sam)
    assert found.owner is None and found.you_can_change


# --- Over HTTP ---

@pytest.fixture
async def http(w):
    app = FastAPI()
    app.state.db = w.db
    app.include_router(notes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@real_db
async def test_notes_over_http(w, http):
    alex = {"Authorization": f"Bearer {w.alex_token}"}
    sam = {"Authorization": f"Bearer {w.sam_token}"}
    base = f"/projects/{w.id}"
    reply = await http.post(f"{base}/sessions/{w.a}/notes", json={"kind": "task", "title": "Todos API"}, headers=alex)
    assert reply.status_code == 200 and reply.json()["number"] == 1
    reply = await http.post(f"{base}/sessions/{w.s}/notes/1/respond", json={"action": "take"}, headers=sam)
    assert reply.json()["status"] == "taken"
    reply = await http.post(f"{base}/notes/recall", json={}, headers=alex)
    assert reply.json()["open"][0]["taken_by"] == "Sam"
    reply = await http.post(f"{base}/notes/recall", json={"notes": [1]}, headers=alex)
    assert reply.json()["notes"][0]["line"]["title"] == "Todos API"
    reply = await http.post(f"{base}/sessions/{w.a}/notes/1/flag", json={"reason": "short"}, headers=alex)
    assert reply.status_code == 422
    reply = await http.patch(f"{base}/settings", json={"decision_mode": "strict"}, headers=sam)
    assert reply.json() == {"decision_mode": "strict", "history_days": 7, "restore_approval": "everyone", "owner": None,
                            "you_can_change": True}
    assert (await http.post(f"{base}/notes/recall", json={})).status_code == 401


@real_db
async def test_a_task_can_be_handed_to_one_person(w):
    """Dec 22 test: an agent couldn't hand the polish work to its teammate as a task."""
    lee, _ = await w.join("Lee")
    lees = await start(w, lee)
    handed = await post(w, w.alex, w.a, "task", "Polish the bird animation", body="Smooth the flap in polish.js.",
                        to="sam")
    [line] = (await notes.recall(w.db, w.sam, Recall())).open
    assert line.number == handed.number and line.for_me and line.to == "Sam"
    assert "is for Sam" in await refused(act(w, lee, lees, handed.number, "take"), 409)
    assert "is for Sam" in await refused(act(w, w.alex, w.a, handed.number, "take"), 409)
    assert (await act(w, w.sam, w.s, handed.number, "take")).status == "taken"
    assert (await full(w, handed.number)).line.to == "Sam"


@real_db
async def test_handing_a_task_about_files_you_hold_says_to_release_them(w):
    await notes.post(w.db, w.alex, w.a, PostNote(kind="task", title="Core loop", body="the game loop in game.js"))
    await claims.claim(w.db, w.alex, w.a, ClaimRequest(targets=["style.css", "game.js"], task=1))
    handed = await post(w, w.alex, w.a, "task", "Styling", files=["style.css"], to="Sam")
    assert "You still hold style.css, so Sam's agent can't claim it: release it" in handed.message
    assert "release" not in (await post(w, w.alex, w.a, "task", "Docs", files=["README.md"], to="Sam")).message
    assert "release" not in (await post(w, w.alex, w.a, "task", "Later", files=["style.css"])).message
