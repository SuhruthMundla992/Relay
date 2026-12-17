# 006_note_reasons.sql

**Status:** Written and tested (Dec 16, 2026). Run it on Supabase after `005_notes.sql`.

## What it adds
One rule on `notes`: an **idea** or a **decision** must have a body of at least 20 characters, saying **why**: the problem it solves or the trade-off made.

## Why
In 005 the text of every note was optional; the tool only *asked* for a reason. That was a mistake for ideas and decisions:
- an **idea** is judged by its reason: without one, a teammate's agent can only agree blindly or ignore it;
- a **decision** is followed by every agent for weeks: the reason lets them apply it to new cases, see when it no longer holds, and not quietly undo it.

Tasks, questions and facts stay optional: their title often says enough. When an idea is agreed, its reason carries over to the decision it becomes.

The same rule is checked in `notes.py` (after tidying spaces) and in `relay mcp` (a clear answer without a round trip), like claim plans.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. It fails if an existing idea or decision has no reason; the real database had no notes when it was written. The tests run it on a throwaway schema, after 001 to 005.
