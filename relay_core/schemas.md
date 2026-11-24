# schemas.py

**Status:** MVP. Grows as each feature is added.

## What it is
The definitions of every piece of data that moves between the daemon and the server: a change, a claim, a session, a context-bank entry, a live event. They're written with **Pydantic** (a library where you describe a data shape as a Python class, and it checks that incoming data matches, e.g. it rejects a claim with no target).

## Why it exists
The server and the daemon must agree exactly on what a "change" looks like. Defining it once here, and importing it in both places, means the two can't drift apart.

## What will go in it
- `Change`: project_id, path, base_version, new content (or its hash), author, session_id.
- `ChangeResult`: accepted or conflict, the new project_version, and the merged content.
- `Claim`: target_kind (file for now; symbol and folder later), target, intent, expires_at.
- `Session`: id, user, agent_kind, task, status.
- `ContextEntry`: kind (task, plan, decision, outcome), summary, targets.
- `PromptEntry`: session_id, user, agent_kind, text (already scrubbed), created_at.
- `Briefing`: the text an agent sees, plus what it covers (so `last_briefed_at` can be updated).
- `ServerEvent`: messages the server pushes over the **WebSocket** (a connection that stays open so the server can send messages at any time), e.g. `change_published`, `claims_changed`, `session_joined`, `prompt_shared`, `conflict_opened`, `conflict_advice`, `conflict_resolved`.
- `ConflictRecord`: id, path, regarding, start_line, base/live/held text, held_by, advice (text and reason, once generated), status, choice, resolved_by.
- `ConflictChoice`: `mine`, `theirs`, or `advice`.
- `SyncMode`: the two switches, auto_receive and auto_share.

## Talks to
Imported by almost everything. Imports nothing else from Relay.

## Think about before coding
- Does a `Change` carry the full new file content, or a **diff** (just the lines that changed)? Full content is simpler for the MVP; the server can compute the diff for history.
- How do you represent a deleted file? A renamed file?
