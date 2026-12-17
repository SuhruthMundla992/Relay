# 007_claim_tasks.sql

**Status:** Written and tested (Dec 16, 2026). Run it on Supabase after `006_note_reasons.sql`.

## What it adds
1. **`claims.task_id`:** the task a claim is for. New claims must have one (`claims_need_a_task`).
2. **`claims.intent` is no longer required:** a claim's plan is now its task's text, read live. Old claims keep their own plan.
3. **`note_edits`:** every time a task's plan changes, the old text is kept here, with who changed it and when.

## Why
Before, a claim carried its own plan, and nothing tied it to a task on the blackboard. So:
- the plan on the board and the task could say different things;
- when the plan changed, the task didn't;
- the knowledge graph had no link from a task to the files it touched.

Now an agent posts a task with its plan first, then claims files **for that task**. If the plan changes, it updates the task, and the board shows the new plan at once. The old plan is kept in `note_edits`, so the history of how the work changed is never lost.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. `NOT VALID` means claims made before 007 aren't checked, so it can't fail on old rows. The tests run it on a throwaway schema, after 001 to 006.
