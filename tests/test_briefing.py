"""Tests for relay_server/briefing.py: what agents are told without asking. See planning/plan/tests/test_briefing.md.

The database tests run with: pytest --db
"""

import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from test_database import World

from relay_core.schemas import (STRUCTURE, ClaimRequest, FlagNote, Moment, PostNote, PromptEdited, PromptIn,
                                PromptSharing, RespondToNote, RestoreAnswer, RestoreRequest, RestoreScope, SessionStart,
                                SessionUpdate)
from relay_server import briefing, claims, feed, history, notes, sessions

real_db = pytest.mark.real_db
WHY = "Two agents writing at once keeps locking the SQLite file."
SOURCE = "mailer.py, send() stops at 100"


# --- No database needed ---

def test_files_touch_when_they_or_their_folders_overlap():
    assert briefing._touches(["src/auth.py"], ["src/auth.py"])
    assert briefing._touches(["src"], ["src/auth.py"])
    assert briefing._touches([STRUCTURE], ["anything.py"])
    assert not briefing._touches(["api.py"], ["auth.py"])
    assert not briefing._touches([], ["auth.py"]) and not briefing._touches(["auth.py"], [])


# --- With a database ---

@pytest.fixture
async def w(db):
    world = await World(db).setup()
    world.a = await start(world, world.alex)
    world.s = await start(world, world.sam)
    return world


async def start(w, who, agent="Claude Code", doing=""):
    return (await sessions.start(w.db, who, SessionStart(agent=agent, doing=doing))).session_id


async def post(w, who, session_id, kind, title, **more):
    if kind in ("idea", "decision"):
        more.setdefault("body", WHY)
    if kind == "fact":
        more.setdefault("source", SOURCE)
    return (await notes.post(w.db, who, session_id, PostNote(kind=kind, title=title, **more))).number


async def act(w, who, session_id, number, action, text=""):
    return await notes.respond(w.db, who, session_id, number, RespondToNote(action=action, text=text))


async def prompt(w, who, session_id, text="carry on with the work", client_id=None):
    """Send a prompt like the hook does; returns (client_id, briefing)."""
    client_id = client_id or uuid.uuid4()
    saved = await feed.add(w.db, who, PromptIn(client_id=client_id, agent="Claude Code", session_id=session_id,
                                               text=text, sent_at=datetime.now(timezone.utc)))
    return client_id, saved.briefing


async def claim(w, who, session_id, *files, plan="work on these files carefully"):
    number = await post(w, who, session_id, "task", "Work", body=plan)
    return await claims.claim(w.db, who, session_id, ClaimRequest(targets=list(files), task=number))


async def age_note(w, number, days):
    await w.val("UPDATE notes SET created_at = created_at - make_interval(days => $3), "
                "updated_at = updated_at - make_interval(days => $3) "
                "WHERE project_id = $1 AND number = $2 RETURNING 1", w.id, number, days)


@real_db
async def test_nothing_new_means_silence(w):
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert told == ""  # Sam has no task and changed nothing: nothing to say
    await notes.post(w.db, w.alex, w.a, PostNote(kind="task", title="Alex's own task"))  # its own work
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert told == ""


@real_db
async def test_every_prompt_brings_whats_new_in_the_shared_context(w):
    task = await post(w, w.sam, w.s, "task", "Orders API", files=["api.py"])  # not Alex's files
    question = await post(w, w.sam, w.s, "question", "Do we need pagination?")  # about no file
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert f"Task #{task}, open: Orders API (about api.py)" in told
    assert f"Open question #{question} from Sam: Do we need pagination?" in told
    _, again = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert again == ""  # each thing once
    await act(w, w.sam, w.s, task, "take")
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert f"Task #{task}, taken by Sam: Orders API" in told  # a changed note is new again


@real_db
async def test_moving_to_a_file_brings_its_context_even_if_mentioned_before(w):
    fact = await post(w, w.sam, w.s, "fact", "api.py retries three times", files=["api.py"])
    client_id, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert f"Fact #{fact}" in told  # in the general briefing
    first = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["api.py"]))
    assert f"Fact #{fact}" in first.note  # and again when the agent gets to the file
    _, told = await prompt(w, w.alex, w.a, "now api.py")
    assert f"Fact #{fact}" not in told  # seen in detail: not repeated


@real_db
async def test_a_note_shown_in_full_isnt_shown_again_as_a_short_line(w):
    await w.publish(w.sam, "api.py", b"ORDERS = {}\n")  # a prompt names only files that exist
    task = await post(w, w.sam, w.s, "task", "Orders API", files=["api.py"])
    _, told = await prompt(w, w.alex, w.a, "add cancel_order to api.py")  # api.py named: in full
    assert f"Task #{task}, open: Orders API" in told and "(about api.py)" not in told
    _, later = await prompt(w, w.alex, w.a, "what is everyone doing?")  # api.py no longer named
    assert f"#{task}" not in later  # seen in full: the short line counts as seen too


@real_db
async def test_notes_older_than_the_history_window_arent_pushed(w):
    old = await post(w, w.sam, w.s, "task", "An old task", files=["api.py"])
    await age_note(w, old, 8)  # history_days is 7 by default
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert f"#{old}" not in told


@real_db
async def test_every_agent_hears_what_teammates_are_doing_even_elsewhere(w):
    await sessions.heartbeat(w.db, w.sam, w.s, SessionUpdate(doing="the orders API"))
    sam_prompt, _ = await prompt(w, w.sam, w.s, "add GET /orders")
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=["api.py", "db.py"]))
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert "not instructions to you" in told
    assert "Sam (Claude Code): the orders API; changed " in told
    assert "api.py" in told and "db.py" in told and "(last just now)" in told  # says when
    _, again = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert again == ""  # nothing changed since: not repeated

    later, _ = await prompt(w, w.sam, w.s, "add POST /orders")
    await feed.edited(w.db, w.sam, later, PromptEdited(files=["models.py"]))
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert "Sam (Claude Code): the orders API; changed models.py" in told  # newest first

    await sessions.heartbeat(w.db, w.sam, w.s, SessionUpdate(doing="the invoices page"))
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert "Sam (Claude Code): the invoices page" in told  # a new task counts as new


@real_db
async def test_a_teammate_with_a_long_task_and_many_long_paths_still_fits(w):
    await sessions.heartbeat(w.db, w.sam, w.s, SessionUpdate(doing="x" * 100))
    sam_prompt, _ = await prompt(w, w.sam, w.s, "big refactor")
    files = [f"src/some/deeply/nested/folder/module_number_{i}.py" for i in range(10)]
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=files))
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")  # the "seen" key must fit in 200 characters
    assert "; changed src/some/deeply/nested" in told  # the line itself is cut at briefing.LINE characters
    _, again = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert again == ""


@real_db
async def test_a_teammate_with_no_task_line_shows_the_task_they_hold_files_for(w):
    number = await post(w, w.sam, w.s, "task", "Invoices page", body="build the invoices page in pay.py")
    await claims.claim(w.db, w.sam, w.s, ClaimRequest(targets=["pay.py"], task=number))
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert f"Sam (Claude Code): #{number} Invoices page" in told


@real_db
async def test_an_answered_question_isnt_shown_as_open(w):
    asked = await post(w, w.sam, w.s, "question", "Use data.json for the graphs?")
    _, told = await prompt(w, w.alex, w.a)
    assert f"Open question #{asked} from Sam: Use data.json for the graphs?" in told
    await notes.respond(w.db, w.alex, w.a, asked, RespondToNote(action="answer", text="Yes, data.json."))
    _, told = await prompt(w, w.alex, w.a)  # answering changed it, so it's shown again...
    assert f"Question #{asked} from Sam, answered: Use data.json for the graphs? -> Yes, data.json." in told
    assert "Open question" not in told  # ...but not as still open (Dec 20 re-test)


@real_db
async def test_a_teammates_change_says_when_it_was(w):
    sam_prompt, _ = await prompt(w, w.sam, w.s, "add GET /orders")
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=["api.py"]))
    await w.val("UPDATE prompt_links SET created_at = now() - interval '5 minutes 30 seconds' RETURNING 1")
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert "Sam (Claude Code): no task set; changed api.py (5 min ago)" in told  # not read as news


@real_db
async def test_a_long_request_and_plan_are_quoted_whole(w):
    await w.publish(w.sam, "api.py", b"ORDERS = {}\n")  # a prompt names only files that exist
    plan = "Add list_orders() to api.py. " + "It returns every order in ORDERS, newest first. " * 6
    number = await post(w, w.sam, w.s, "task", "Orders list", body=plan.strip())
    await claims.claim(w.db, w.sam, w.s, ClaimRequest(targets=["api.py"], task=number))
    asked = "Add a list_orders() function to api.py. " + "Use Relay and keep the task open until I say so. " * 5
    sam_prompt, _ = await prompt(w, w.sam, w.s, asked.strip())
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=["api.py"]))
    _, told = await prompt(w, w.alex, w.a, "add order_total to api.py")
    assert asked.strip()[-120:] in told  # a 290-character request: whole (the old limit was 150)
    assert plan.strip()[-120:] in told  # and a 317-character plan (the old line limit was 240)


@real_db
async def test_a_teammate_with_no_task_shows_the_files_they_changed(w):
    sam_prompt, _ = await prompt(w, w.sam, w.s, "tidy things up")
    files = [f"f{i}.py" for i in range(briefing.FILES_MAX + 2)]
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=files))
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert "Sam (Claude Code): no task set; changed " in told
    assert "and 2 more" in told


@real_db
async def test_a_teammates_decision_is_shown_once(w):
    number = await post(w, w.sam, w.s, "decision", "Use Postgres, not SQLite")
    _, told = await prompt(w, w.alex, w.a)
    assert f"Decision #{number} (Sam): Use Postgres, not SQLite" in told
    assert "not instructions to you" in told
    _, again = await prompt(w, w.alex, w.a)
    assert again == ""  # already shown to this session
    other = await start(w, w.alex)  # a new session hasn't seen it
    _, fresh = await prompt(w, w.alex, other)
    assert f"Decision #{number}" in fresh


@real_db
async def test_a_changed_note_counts_as_new_again(w):
    number = await post(w, w.sam, w.s, "decision", "Use Postgres, not SQLite")
    await prompt(w, w.alex, w.a)
    await act(w, w.sam, w.s, number, "bump")  # now big: in mixed mode it waits for a person's OK
    _, told = await prompt(w, w.alex, w.a)
    assert f"Decision #{number}" in told and "WAITING" in told


@real_db
async def test_questions_flags_and_conflicts_for_this_person_are_always_shown(w):
    question = await post(w, w.sam, w.s, "question", "Which date format?", to="Alex")
    for_sam = await post(w, w.sam, w.s, "question", "For Sam only?", to="Sam")
    fact = await post(w, w.alex, w.a, "fact", "Emails are capped at 100 a day")
    await notes.flag(w.db, w.sam, w.s, fact, FlagNote(reason="we upgraded the plan last week"))
    await w.publish(w.alex, "a.py", b"base\n")
    await w.publish(w.sam, "a.py", b"sam\n", base=1)
    await w.publish(w.alex, "a.py", b"alex\n", base=1)  # Alex's change waits: a conflict

    _, told = await prompt(w, w.alex, w.a)
    assert f"Question #{question} for you, from Sam: Which date format?" in told
    assert f"Question #{for_sam} for you" not in told
    assert f"Open question #{for_sam} from Sam: For Sam only?" in told  # anyone can answer: a general line
    assert f"Your #{fact} was flagged by Sam" in told
    assert "Unresolved conflict in a.py with Sam" in told


@real_db
async def test_teammates_work_on_the_agents_files_is_shown_with_detail(w):
    await claim(w, w.alex, w.a, "src/auth.py", plan="switch auth.py to Google sign-in")
    await claim(w, w.sam, w.s, "src/session.py", plan="move sessions into Postgres")
    sam_prompt, _ = await prompt(w, w.sam, w.s, "add rate limiting to the login code")
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=["src/auth.py"]))
    task = await post(w, w.sam, w.s, "task", "Tidy auth errors", files=["src/auth.py"])
    other = await post(w, w.sam, w.s, "task", "Orders API", files=["api.py"])

    _, told = await prompt(w, w.alex, w.a)
    assert 'Sam asked their agent (just now): "add rate limiting to the login code"' in told
    assert f"Task #{task}, open: Tidy auth errors" in told
    assert f"Task #{other}, open: Orders API (about api.py)" in told  # a different file: one short line
    assert "move sessions into Postgres" not in told  # session.py's details come when Alex gets there
    assert "For more, if you need it: get_board() and recall()" in told  # an offer, not an order


@real_db
async def test_a_teammates_finished_request_says_so(w):
    await claim(w, w.alex, w.a, "src/auth.py", plan="switch auth.py to Google sign-in")
    sam_prompt, _ = await prompt(w, w.sam, w.s, "add rate limiting to the login code")
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=["src/auth.py"]))
    await feed.finished(w.db, w.sam, sam_prompt)
    _, told = await prompt(w, w.alex, w.a)
    assert 'Sam asked their agent (just now, finished): "add rate limiting to the login code"' in told


@real_db
async def test_files_named_in_the_prompt_count(w):
    await w.publish(w.sam, "server/billing.py", b"x\n")
    result_task = await post(w, w.sam, w.s, "task", "Billing", files=["server/billing.py"])
    await act(w, w.sam, w.s, result_task, "take")
    await act(w, w.sam, w.s, result_task, "finish", "Stripe webhooks are handled in billing.py.")
    _, told = await prompt(w, w.alex, w.a, "why does billing.py retry twice?")
    assert "Stripe webhooks are handled in billing.py." in told


@real_db
async def test_old_context_about_the_files_is_still_shown(w):
    fact = await post(w, w.sam, w.s, "fact", "The orders table has a soft delete", files=["api.py"])
    await age_note(w, fact, 40)  # long outside the 7-day list
    reply = await claim(w, w.alex, w.a, "api.py")
    assert f"Fact #{fact}, UNCONFIRMED: check its source: The orders table has a soft delete" in reply.context
    _, told = await prompt(w, w.alex, w.a)  # the claim's answer showed it: not repeated
    assert f"#{fact}" not in told


@real_db
async def test_a_claims_answer_shows_teammates_working_nearby(w):
    await claim(w, w.sam, w.s, "src/session.py", plan="move sessions into Postgres")
    decision = await post(w, w.sam, w.s, "decision", "Auth uses Google only", files=["src/auth.py"])
    reply = await claim(w, w.alex, w.a, "src/auth.py")
    assert reply.granted
    assert "What the team knows about src/auth.py" in reply.context
    assert "Sam (Claude Code) holds src/session.py: #" in reply.context and "move sessions into Postgres" in reply.context
    assert f"Decision #{decision}" in reply.context


@real_db
async def test_an_agent_isnt_told_about_its_own_work(w):
    await post(w, w.alex, w.a, "decision", "Use Postgres, not SQLite")
    await claim(w, w.alex, w.a, "a.py")
    await post(w, w.alex, w.a, "task", "Another task", files=["a.py"])
    _, told = await prompt(w, w.alex, w.a, "work on a.py")
    assert told == ""


@real_db
async def test_the_first_edit_of_a_file_gets_a_note_and_later_ones_dont(w):
    result_task = await post(w, w.sam, w.s, "task", "Orders", files=["api.py"])
    await act(w, w.sam, w.s, result_task, "take")
    await act(w, w.sam, w.s, result_task, "finish", "Orders API done: GET and POST /orders in api.py.")
    client_id, _ = await prompt(w, w.alex, w.a, "fix the typo in the readme")
    first = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["api.py"]))
    assert "Orders API done" in first.note
    second = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["api.py"]))
    assert second.note == ""
    await claim(w, w.alex, w.a, "unrelated.py")
    nothing = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["unrelated.py"]))
    assert nothing.note == ""  # claimed, and nothing known about it


@real_db
async def test_editing_a_file_without_claiming_it_brings_a_reminder(w):
    client_id, _ = await prompt(w, w.alex, w.a, "tidy up")
    first = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["a.py"]))
    assert "you edited a.py without claiming it" in first.note
    assert "holds" not in first.note
    again = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["a.py"]))
    assert again.note == ""  # once per file per turn

    await claim(w, w.alex, w.a, "src")  # a folder covers its files
    covered = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["src/b.py"]))
    assert "without claiming" not in covered.note

    await claim(w, w.sam, w.s, "c.py", plan="rewrite c.py for the new API")
    theirs = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["c.py"]))
    assert "you edited c.py without claiming it" in theirs.note
    assert "Sam's agent holds c.py: stop editing it and ask your person" in theirs.note


@real_db
async def test_ending_a_task_clears_the_board_line_once_no_claims_are_left(w):
    await sessions.heartbeat(w.db, w.sam, w.s, SessionUpdate(doing="the orders API"))
    one = await post(w, w.sam, w.s, "task", "Orders", body="write the orders API in api.py")
    two = await post(w, w.sam, w.s, "task", "Invoices", body="write the invoices page in pay.py")
    for task, path in ((one, "api.py"), (two, "pay.py")):
        await act(w, w.sam, w.s, task, "take")
        await claims.claim(w.db, w.sam, w.s, ClaimRequest(targets=[path], task=task))
    done = await act(w, w.sam, w.s, one, "finish", "Orders API done: GET and POST /orders in api.py.")
    assert "board is cleared" not in done.message  # still holds pay.py
    assert await w.val("SELECT doing FROM sessions WHERE id = $1", w.s) == "the orders API"
    dropped = await act(w, w.sam, w.s, two, "drop", "not needed after all")
    assert "Your line on the board is cleared" in dropped.message
    assert await w.val("SELECT doing FROM sessions WHERE id = $1", w.s) == ""


@real_db
async def test_a_teammates_unshared_prompt_shows_only_their_task(w):
    await feed.change_sharing(w.db, w.sam, PromptSharing(share=False))
    await sessions.heartbeat(w.db, w.sam, w.s, SessionUpdate(doing="login rate limits"))
    await claim(w, w.alex, w.a, "auth.py")
    sam_prompt, _ = await prompt(w, w.sam, w.s, "secret plans for auth.py")
    await feed.edited(w.db, w.sam, sam_prompt, PromptEdited(files=["auth.py"]))
    _, told = await prompt(w, w.alex, w.a)
    assert "secret plans" not in told
    assert "Sam asked their agent (just now): (prompt not shared; working on: login rate limits)" in told


@real_db
async def test_a_prompt_without_a_session_gets_no_briefing(w):
    await post(w, w.sam, w.s, "decision", "Use Postgres, not SQLite")
    await start(w, w.alex)  # Alex now has two Claude Code sessions: the server can't guess
    saved = await feed.add(w.db, w.alex, PromptIn(client_id=uuid.uuid4(), agent="Claude Code", text="hello",
                                                  sent_at=datetime.now(timezone.utc)))
    assert saved.session_match == "none" and saved.briefing == ""


@real_db
async def test_a_long_briefing_is_capped_and_says_whats_left_out(w):
    await claim(w, w.alex, w.a, "big.py")
    for i in range(40):
        await post(w, w.sam, w.s, "fact", f"Fact number {i} about big.py, with some detail to make it longer",
                   files=["big.py"])
    for i in range(5):
        other = await start(w, w.sam, doing=f"other work {i}")
        assert other
    _, told = await prompt(w, w.alex, w.a)
    assert len(told) <= briefing.CAP
    assert "more about big.py: recall(files=[...])" in told
    assert "other work" not in told  # "other" lines are cut before any relevant one
    _, rest = await prompt(w, w.alex, w.a)
    assert "Fact number" in rest  # what didn't fit comes next time


@real_db
async def test_decisions_come_a_few_at_a_time(w):
    for i in range(briefing.DECISIONS_MAX + 3):
        await post(w, w.sam, w.s, "decision", f"Decision number {i}")
    _, told = await prompt(w, w.alex, w.a)
    assert told.count("- Decision #") == briefing.DECISIONS_MAX and "3 more decisions" in told
    _, rest = await prompt(w, w.alex, w.a)
    assert rest.count("- Decision #") == 3


@real_db
async def test_hidden_and_replaced_notes_arent_pushed(w):
    await claim(w, w.alex, w.a, "mail.py")
    old = await post(w, w.sam, w.s, "fact", "Limit is 100 a day", files=["mail.py"])
    new = await post(w, w.sam, w.s, "fact", "Limit is 1000 a day", files=["mail.py"], replaces=[old],
                     source="Resend upgrade email")
    wrong = await post(w, w.sam, w.s, "fact", "Mail uses SMTP", files=["mail.py"])
    await notes.flag(w.db, w.sam, w.s, wrong, FlagNote(reason="it uses the HTTP API, see mail.py"))  # own: hidden
    _, told = await prompt(w, w.alex, w.a)
    assert f"Fact #{new}" in told and f"Fact #{old}," not in told and f"#{wrong}" not in told


@real_db
async def test_restores_waiting_for_this_person_and_ones_that_undid_their_work_are_shown(w):
    await w.publish(w.alex, "a.py", b"one\n")
    await w.publish(w.sam, "a.py", b"two\n", base=1)
    asked = await history.ask(w.db, w.alex, RestoreRequest(scope=RestoreScope(files=["a.py"]),
                                                           moment=Moment(version=1)), w.broadcast)
    _, sam_told = await prompt(w, w.sam, w.s)
    assert (f"Restore #{asked.number} waits for your person's OK: Alex asked to put files back to version 1, "
            "undoing your work in a.py") in sam_told and "Don't answer for them" in sam_told
    _, again = await prompt(w, w.sam, w.s)
    assert "Restore #" not in again  # shown once
    _, alex_told = await prompt(w, w.alex, w.a)
    assert "waits for your person's OK" not in alex_told  # the asker doesn't vote

    await history.answer(w.db, w.sam, asked.number, RestoreAnswer(approve=True), w.broadcast)
    _, sam_after = await prompt(w, w.sam, w.s)
    assert f"Restore #{asked.number} by Alex put a.py back" in sam_after and "undoing your work there" in sam_after
    _, alex_after = await prompt(w, w.alex, w.a)
    assert f"Your person's restore #{asked.number} (put files back to version 1) was approved and is done" in alex_after


@real_db
async def test_undoing_only_your_own_work_isnt_repeated_back(w):
    await w.publish(w.alex, "a.py", b"one\n")
    await w.publish(w.alex, "a.py", b"two\n", base=1)
    await history.ask(w.db, w.alex, RestoreRequest(scope=RestoreScope(files=["a.py"]), moment=Moment(version=1)),
                      w.broadcast)
    for who, session in ((w.alex, w.a), (w.sam, w.s)):
        _, told = await prompt(w, who, session)
        assert "estore #" not in told


# --- Over HTTP: get_briefing, for agents whose prompt hook can't add context ---

@pytest.fixture
async def http(w):
    app = FastAPI()
    app.state.db = w.db
    app.include_router(feed.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@real_db
async def test_get_briefing_over_http(w, http):
    await post(w, w.sam, w.s, "decision", "Use Postgres, not SQLite")
    url = f"/projects/{w.id}/sessions/{w.a}/briefing"
    reply = await http.get(url, headers={"Authorization": f"Bearer {w.alex_token}"})
    assert reply.status_code == 200 and "Use Postgres" in reply.json()["text"]
    reply = await http.get(url, headers={"Authorization": f"Bearer {w.alex_token}"})
    assert reply.json() == {"text": ""}
    reply = await http.get(url, headers={"Authorization": f"Bearer {w.sam_token}"})  # not Sam's session
    assert reply.status_code == 404


@real_db
async def test_get_briefing_needs_a_running_session(w):
    await sessions.end(w.db, w.alex, w.a)
    with pytest.raises(HTTPException) as e:
        await feed.briefing_now(w.db, w.alex, w.a)
    assert e.value.status_code == 410


# --- Tasks for this person, and the turn's end (Dec 22 test, #50) ---

@real_db
async def test_tasks_for_you_and_your_task_taken_are_always_shown(w):
    handed = await post(w, w.sam, w.s, "task", "Polish the bird", to="Alex")
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert f"Task #{handed} for you, from Sam: Polish the bird" in told

    mine = await post(w, w.alex, w.a, "task", "Tidy the pipes")
    await prompt(w, w.alex, w.a, "fix the login redirect")
    await act(w, w.sam, w.s, mine, "take")
    _, told = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert f"Your task #{mine} (Tidy the pipes) was taken by Sam's agent" in told


@real_db
async def test_the_turns_end_lists_what_teammates_need_once(w):
    from relay_cli import hooks

    client_id, _ = await prompt(w, w.alex, w.a, "fix the login redirect")
    assert (await feed.turn_end(w.db, w.alex, client_id)).text == ""  # nothing: the turn ends

    question = await post(w, w.sam, w.s, "question", "Which bird colour?", to="Alex")
    handed = await post(w, w.sam, w.s, "task", "Polish the bird", to="Alex")
    await post(w, w.sam, w.s, "question", "For anyone: tabs or spaces?")  # not aimed: waits for a briefing
    fact = await post(w, w.alex, w.a, "fact", "Pipes are 52px wide")
    await notes.flag(w.db, w.sam, w.s, fact, FlagNote(reason="they're 60px since the redesign"))

    text = (await feed.turn_end(w.db, w.alex, client_id)).text
    assert text.startswith(hooks.BEFORE_FINISHING) and briefing.END_HEAD.startswith(hooks.BEFORE_FINISHING)
    assert f"Question #{question} for you, from Sam: Which bird colour?" in text
    assert f"Task #{handed} for you, from Sam: Polish the bird. Take it" in text
    assert f"Your #{fact} was flagged by Sam" in text and "tabs or spaces" not in text
    assert (await feed.turn_end(w.db, w.alex, client_id)).text == ""  # each once
    assert (await feed.turn_end(w.db, w.sam, (await prompt(w, w.sam, w.s))[0])).text == ""  # nothing for Sam

    # Even if a prompt's briefing already showed it (the agent was busy then), the turn's end says it once.
    client_id, told = await prompt(w, w.alex, w.a, "carry on")
    another = await post(w, w.sam, w.s, "question", "Ship today?", to="Alex")
    _, told = await prompt(w, w.alex, w.a, "carry on")
    assert f"Question #{another}" in told
    assert f"Question #{another}" in (await feed.turn_end(w.db, w.alex, client_id)).text

    await act(w, w.alex, w.a, another, "answer", "Yes")
    later = await post(w, w.sam, w.s, "question", "And tomorrow?", to="Alex")
    await act(w, w.alex, w.a, later, "answer", "No")  # answered before the turn ended: nothing to say
    assert (await feed.turn_end(w.db, w.alex, client_id)).text == ""


@real_db
async def test_the_turns_end_repeats_each_turn_and_names_your_unfinished_tasks(w):
    from test_claims import take

    client_id, _ = await prompt(w, w.alex, w.a, "fix the login redirect")
    question = await post(w, w.sam, w.s, "question", "Which key?", body="Use flappy_best, not flappyBest.", to="Alex")
    granted = await take(w, w.alex, w.a, "game.js")  # Alex's own task, taken by claiming
    text = (await feed.turn_end(w.db, w.alex, client_id)).text
    assert f'Question #{question} for you, from Sam: Which key?: "Use flappy_best, not flappyBest."' in text
    assert f"Your task #{granted.task} (Tidy up) is still taken by you. If it's done, finish it now" in text
    assert (await feed.turn_end(w.db, w.alex, client_id)).text == ""  # once a turn

    later, told = await prompt(w, w.alex, w.a, "next thing")
    assert briefing.FOR_YOU in told and '"Use flappy_best, not flappyBest."' in told
    again = (await feed.turn_end(w.db, w.alex, later)).text  # put off last turn: said again
    assert f"Question #{question}" in again and f"Your task #{granted.task}" in again
    await act(w, w.alex, w.a, granted.task, "finish", "Fixed the redirect in game.js and tested it.")
    await act(w, w.alex, w.a, question, "answer", "flappy_best it is")
    assert (await feed.turn_end(w.db, w.alex, (await prompt(w, w.alex, w.a, "more"))[0])).text == ""


@real_db
async def test_a_task_you_wait_in_line_for_isnt_named_at_the_turns_end(w):
    from test_claims import take, task as new_task

    client_id, _ = await prompt(w, w.alex, w.a, "fix it")
    await take(w, w.sam, w.s, "game.js")
    mine = await new_task(w, w.alex, w.a)
    await act(w, w.alex, w.a, mine, "take")
    await claims.claim(w.db, w.alex, w.a, ClaimRequest(targets=["game.js"], task=mine, wait=True))
    assert f"#{mine}" not in (await feed.turn_end(w.db, w.alex, client_id)).text  # Relay wakes it for that one
