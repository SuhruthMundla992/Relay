# claims.py

**Status:** Written and tested (`tests/test_claims.py`). Needs `004_claims.sql` and `007_claim_tasks.sql`. Milestone 2 of the agent layer. Files and `project:structure`; folder and function-level claims later.

## What it is
A **claim** says "my agent is working on this file; please don't edit it", with the agent's **plan** for it. Anyone can still read. Claims are a courtesy, not enforced on the files: an agent that ignores them can still edit, and the merge engine in `sync.py` still protects against overwrites.

## Routes
| Route | What |
| --- | --- |
| `POST /projects/{id}/sessions/{session_id}/claims` | `{targets, task}`. **All or nothing:** granted, or refused with who has each taken target, their plan and their task. Refused is a normal answer (200), not an error. Claiming your own again renews it. Also counts as a heartbeat |
| `POST /projects/{id}/sessions/{session_id}/claims/release` | `{targets}` gives those back; no targets gives back everything the session holds |

Both check `project_member`, and that the session is the caller's (else 404); an ended session gets 410. Ending a session releases all its claims. The board lists each session's claims.

## When a claim counts (decided Dec 15, 2026)
Worked out when it's read, never stored, like "offline" for sessions:
1. not released, and its session hasn't ended;
2. its session is **online**: a heartbeat in the last 4 minutes. A crashed laptop frees its files within 4 minutes; one that comes back gets them back if nobody took them;
3. it was **used in the last 20 minutes**: claimed again, or the claimer's laptop synced a change to that file. Later (milestone 4), shared prompts that mention the file will count too.

## Every claim is for a task (decided Dec 16, 2026; replaces "a plan is required" from Dec 15)
Before claiming, the agent **posts a task** whose text is its plan: what it'll change, in which files, and why. Then it claims files **for that task** (`task` = its number). If the plan changes, it **updates the task** (`respond` with `update`), and the board shows the new plan at once.

1. **The task must be yours:** taken by you, or open and posted by you (claiming then takes it for you). A teammate's open task must be taken first (and the agent asks its person before taking teammates' work). Done, dropped or hidden tasks, and notes that aren't tasks, are refused.
2. **The task must have a plan:** at least 20 characters of text. If it has none, the answer says to add one with `update`.
3. **The claim's plan is read from the task, live,** shown as "#12 Title: text" (at most 500 characters). So the board, and anyone who's refused, always see the latest plan. Claims made before 007 keep their own plan.
4. **Claiming links the task to the files** (`about` links): the knowledge graph learns which files the task touches.
5. **Finishing or dropping the task releases its claims** (`claims.release_for_task`, called by `notes.py`); the answer lists the files freed.
6. **Updating the plan keeps the old one** (in `note_edits`) and counts as using the task's claims (the 20 idle minutes start over).

Checked in the server for every client, and in the database (`claims_need_a_task`: new claims must have a task). Releasing needs none.

**The answer carries the files' context (Dec 17, 2026):** a granted claim's `context` is what the team knows about the claimed files (decisions, open work, results and facts however old, teammates working in the same folders), from `briefing.for_files`. Each thing is shown once per session.

**"Read it again" (Dec 21, 2026):** a granted claim's `changed` lists claimed files (or files in a claimed folder, 10 at most) whose newest version is a teammate's, from the last 15 minutes. The agent's copy may be from before that: in the two-computer test Grok read `todo.py`, then claimed it one second after Claude's edit. `relay mcp` puts it first in the answer ("Main PC changed todo.py (just now). If you read it before that, read it again before you edit."), and first waits up to 5 seconds until this computer has downloaded that version (`seen` in `.relay/sync.json`). If it doesn't arrive, the answer says so. Older laptops ignore the field.

**Lock order:** a claim may take its task, so it takes the claims lock, then the notes lock. `notes.py` never takes the claims lock, so the two can't deadlock.

**One step (Dec 21, 2026):** a claim can carry the plan itself (`plan`, `title`) instead of a task's number. The server posts the task and claims the files in one transaction (`_plan`), so it's one call instead of two; every call makes the model read its whole conversation again. If the files are taken, the task stays open with the plan, the answer gives its number, and asking again with the same plan uses the same task. `task` with a `plan` updates that task's plan first. Claiming for an existing task by number still works.

## When something is taken
Nothing is granted. The reply lists each taken file with the holder's name, agent, plan and task, and the tool tells the agent to rethink with that context (leave those files, build on the other plan, or pick others) and claim again with only what's free. The agent repeats until it settles.

**Since Dec 21, 2026** Claude Code, Codex and Grok Build are told when the file is free, so they finish by themselves: see `plan/relay_cli/waits.md`.

## The race, and why there's a lock
Two agents claim the same free file at the same instant. Without care, both check "is it free?", both see yes, and both insert a claim: a **race condition**. So each claim first takes the project's claims lock, a Postgres **advisory lock** (`pg_advisory_xact_lock`, a named lock the database holds until the transaction ends). Claims in one project take turns; claims in different projects don't wait for each other. A unique index couldn't do it alone, because whether a claim counts depends on the time.

Tested with 50 sessions claiming one file at the same instant: exactly one wins.

## The "project structure" claim
`project:structure` is a project-wide claim. The first agent to lay out folders, frameworks or the app skeleton claims it for a task holding its layout; others are refused, see the plan, and build on it. Two agents asking at the same instant: exactly one wins (tested).

## Talks to
`sessions.py` (liveness, and `end` releases claims; the board shows them), `notes.py` (the task a claim is for; finishing or dropping it releases its claims), `sync.valid_path` (what counts as a path), the `changes` table (synced changes keep a claim in use).
