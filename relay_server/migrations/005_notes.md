# 005_notes.sql

**Status:** Written and tested (Dec 16, 2026). Run it on Supabase after `004_claims.sql`. The plan is `plan/shared_context.md`.

## What it adds
| Table / column | Holds |
| --- | --- |
| `notes` | one row per note: a task, question, idea, decision, result or fact. `number` is the short `#12` agents use (per project). Status depends on the kind |
| `note_links` | what a note is linked to: a file it's `about`, or another note (`result_of`, `became`, `replaces`) |
| `note_flags` | "this note is wrong": who flagged it, why, the author's side, and whether it's settled |
| `projects.decision_mode` | `free`, `mixed` (default) or `strict`: who settles decisions |
| `projects.history_days` | how far back the note list goes by default (7) |

## Decisions
- **Nothing is deleted.** A note shown wrong gets `hidden_at`; a note replaced by a newer one gets `replaced_by`. Both are kept for history.
- **Answers live on the question** (`answer`), so a question and its answer are one row. Results are their own notes, linked to their task.
- **Deleting a project deletes its notes.** Members can't be deleted while they have notes (they never are today).

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. The tests run it on a throwaway schema, after 001 to 004.
