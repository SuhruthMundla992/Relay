# notes.py

**Status:** Step 1 of the shared-context plan, written and tested (`tests/test_notes.py`, Dec 16, 2026). Needs `005_notes.sql` to `008_fact_sources.sql`. The plan, in plain words, is `plan/shared_context.md`; this note is how the code does it.

## Routes
| Route | What |
| --- | --- |
| `POST /projects/{id}/sessions/{session_id}/notes` | Post a task, question, idea, decision or fact: title, text, files, size (ideas and decisions), `to` (a question for one person), `replaces` (older decisions or facts) |
| `POST .../notes/{number}/respond` | `take`, `finish` (needs a result, which becomes its own note), `drop`, `answer`, `agree` (an idea becomes a decision), `reject`, `bump`, `approve`, `pin` / `unpin`, `agree_flag` / `disagree_flag` (the author), `uphold_flag` / `dismiss_flag` (a person) |
| `POST .../notes/{number}/flag` | "This note is wrong", with a reason |
| `POST /projects/{id}/notes/recall` | The short list for some files (decisions, open, history), or chosen notes in full (`notes`) |
| `GET` / `PATCH /projects/{id}/settings` | The decision mode (`free`, `mixed`, `strict`) and the history window; only the owner changes them, if the project has one |

Everything checks `project_member`; posting, responding and flagging also need the caller's own running session (404 / 410), and count as a heartbeat.

## How the rules are done
- **Numbers** (`#12`) are per project: the next one is taken under the project's notes lock, a Postgres advisory lock held until the transaction ends. The same lock means two agents taking one task at once can't both get it (tested).
- **A why for ideas and decisions:** their text must be at least 20 characters after tidying spaces (`WHY_MIN`), checked here, in `relay mcp`, and by the database (`006_note_reasons.sql`). Tasks, questions and facts may leave it out.
- **Decision mode:** `free` makes every decision active; `mixed` makes big ones wait for a person's `approve`; `strict` makes all wait. An agreed idea becomes a decision under the same rule. `bump` on a settled decision in mixed mode sends it back for an OK.
- **Replacing:** a decision or fact can name older ones; they step aside (`replaced_by`) when the new one is current (for a waiting decision, once approved).
- **Flags:** a flag shows at once. The note is hidden (`hidden_at`, kept) when the author agrees, a second person flags it, a person upholds it, or the author flags their own note. Dismissing removes the warning. Settled flags are closed and no longer shown.
- **The list (no scoring):** decisions (active and waiting, always), open work related to the files (plus questions aimed at the asker, always), and history related to the files within the window (`history_days`, default 7; pinned notes always). Order is plain: pinned first, then newest. At most 60 lines, with a count of the rest.
- **Tidying is a view:** finished tasks, agreed ideas and dropped tasks stay off the list (their result or decision speaks for them); questions show their answer. Nothing stored changes when reading.
- **Related files:** a note about a folder covers its files; a note about no file, or about `project:structure`, is about everything.
- **Claims:** posting about a file you've claimed renews the claim (the 20 idle minutes start over). Every claim is for a task (007): `update` gives a task a new plan (the old one is kept in `note_edits`; it renews the task's claims); `finish` and `drop` release the files claimed for the task, and when the session then holds no claims, clear its `doing` line on the board (added Dec 18: a finished agent's line stayed up in the two-agent test). A task opened in full shows its claimed files and how many times its plan changed.

## Facts are checked, not trusted (008)
A fact needs a **source** (how we know it, at least 10 characters; checked in `relay mcp`, the server and the database). Any other note may give one. Facts start **unconfirmed**; `confirm` lets a different person's agent mark it checked (`confirmed_by`, with what they checked). A fact can be confirmed once, not by its author, and not once it's replaced or hidden. The list shows "UNCONFIRMED: check its source" or "confirmed by Sam"; the instructions tell agents to check unconfirmed facts before relying on them, then confirm or flag.

## Not yet (later steps in the plan)
Topics, automatic links from synced changes, the "may be outdated" label, the blackboard on the board, briefings, summaries.

**Result titles in lists (Dec 20):** a result's title is its text cut to 150 characters (the database's limit). Lists and briefings show the start of its text instead, up to 400 characters (`shown_title`); a note opened in full shows the title and the whole text as before. Raising the database limit would need a migration; this doesn't.
