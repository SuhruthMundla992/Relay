# relay_server/migrations/

## What this folder is
A **migration** is a numbered SQL script that changes the database's structure: creating a table, adding a column. You run them in order (001, 002, ...), so anyone can rebuild the same database from scratch, and changes to it are tracked like code.

**SQL** is the language you use to create tables and read and write rows in a database like Postgres.

## Rules
- Never edit a migration that has already been run on a real database. Add a new one instead (`002_add_checkpoints.sql`).
- For the MVP, run them by pasting into Supabase's SQL editor. A migration tool can come later.

## Files
| File | Purpose |
| --- | --- |
| `001_initial.sql` | Creates the tables needed for sync. Later features add `002_...`. See `001_initial.md`. |
| `002_accounts.sql` | Google sign-in accounts, project owners and join requests. See `002_accounts.md`. |
| `003_sessions.sql` | Agent sessions: who is working, on what, and when they were last heard from. See `003_sessions.md`. |
| `004_claims.sql` | Claims: which files each agent is working on, and its plan for them. See `004_claims.md`. |
| `005_notes.sql` | Shared notes (the blackboard and the team's memory), their links and flags; each project's decision mode. See `005_notes.md`. |
| `006_note_reasons.sql` | Ideas and decisions must say why (at least 20 characters). See `006_note_reasons.md`. |
| `007_claim_tasks.sql` | Every claim belongs to a task (the plan lives in the task), and old versions of a task's plan are kept. See `007_claim_tasks.md`. |
| `008_fact_sources.sql` | Facts need a source, and a teammate's agent can confirm them. See `008_fact_sources.md`. |
| `009_prompts.sql` | Every prompt a person sends their agent, and what it led to (files, changes, tasks, notes); per-person prompt sharing. See `009_prompts.md`. |
| `010_briefings.sql` | What each agent session has already been shown in briefings, so nothing is shown twice. See `010_briefings.md`. |
| `011_restores.sql` | Prompt numbers, the project's restore-approval setting, and restore requests with their files and approvals. See `011_restores.md`. |
| `012_security.sql` | `relay_app`, a login just for the server (reads and writes Relay's rows, nothing else), and row-level security on every table. See `012_security.md`. |
| `013_people.sql` | Owner controls: `members.removed_at`, and each laptop's `name` and `last_seen`. |
| `014_sealed_data.sql` | Room for sealed (encrypted) file contents and prompt text, and which key sealed them. See `014_sealed_data.md`. |
