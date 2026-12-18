# 011_restores.sql

**Status:** Written and tested (Dec 17, 2026). **Run on Supabase on Dec 17, 2026.** Run it after `010_briefings.sql`.

## What it adds
1. **`prompts.number`:** each prompt gets a number in its project ("prompt #52"), so people and agents can name one ("undo prompt #52", "the project before prompt #52"). Existing prompts are numbered in the order they arrived. `feed.add` gives new ones the next number, one at a time per project.
2. **`projects.restore_approval`:** who must approve a restore that undoes someone else's work: `everyone` (the default: every other member), `affected` (only the people whose work would be undone), or `owner`. Changed like the other project settings (`PATCH /projects/{id}/settings`, owner only).
3. **`restores`:** a request to put files back as they were at an earlier moment. What it covers (`scope`: some files, a prompt's changes, a task's changes, or the whole project), the moment in words, the rule used, and where it's at: `waiting`, `applied`, `declined` or `cancelled`. Once applied, it records the new versions it became.
4. **`restore_files`:** what the restore does to each file: put back the old content (or delete it, if it didn't exist then), keep a file made since, or leave it alone because another person's agent holds it or it has an open conflict. `live_version` is the file's newest change when asked: if that changes before the restore is applied, the restore is cancelled.
5. **`restore_votes`:** whose OK is needed, and their answers. The owner can approve for everyone still waiting (someone's away).

## Why
Relay already keeps every version of every file (`changes` and `blobs` are never changed or deleted), so history and snapshots need no new storage. Restoring changes everyone's copy, so it's a request first: see plan/shared_context.md, "File history, snapshots and restores", and `relay_server/history.md`.

Nothing here deletes or rewrites history: an applied restore is published as **new** versions.

## Running it
Like the others: in Supabase's SQL editor, or with a script that uses `DATABASE_URL`. It all happens or none of it does.
