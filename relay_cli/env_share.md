# env_share.py

**Status:** MVP. The helpers that decide what gets shared are written and tested (`tests/test_env_share.py`, 17 cases). Sending, receiving and the notifications wait for `api_client.py`.

## What it is
Lets a team share a `.env` file **on purpose**. `.env` never syncs automatically (it's `SECRET` in `relay_core/ignore.py`), but at hackathons a team often uses one set of API keys for the whole group. Without this, someone pastes the keys into the group chat, which is worse.

## Sharing (the sender)
Sharing is one option with a toggle. When you save a `.env` (or a `.env.*` file), the daemon waits for you to stop editing (~2 seconds), then asks once:

> `.env` changed. Share it with the team?  **Include values:** [ on / off ]
> **[Share]** **[Don't share]**

- **Share, values on:** the file's bytes are sent exactly as they are, like any other file. For teams that use one set of API keys.
- **Share, values off:** a **blank** copy is sent. It has the same variable names and comments, with every value removed. The blank copy is made on your laptop, so your values never leave it. Teammates see which keys they need (`OPENAI_API_KEY=`) and fill in their own.
- **Don't share:** nothing happens. You're asked again on your next change, or never again for this project if you tick "Don't ask again".

Or from a terminal: `relay env share` (blank) / `relay env share --with-values`.

Example of a blank share:
```
# your .env                      # what teammates get
# OpenAI                         # OpenAI
OPENAI_API_KEY=sk-abc123...      OPENAI_API_KEY=
DEBUG=1                          DEBUG=
```

## Receiving
A shared `.env` is **never written to your disk without asking**, because you may already have your own keys:

> Alex shared `.env` (with values).
> **[Add missing keys]** **[Replace mine]** **[Ignore]**

- **Add missing keys** (the default): keeps every value you already have and only adds the keys you don't have. It's safe, and it's also how a "keys only" share works.
- **Replace mine:** uses Alex's file. Your old `.env` is backed up to `.relay/env-backup/` first.
- **Ignore:** nothing changes.

Writing uses `files.write_atomic`, telling the loop guard first, like any other write. Otherwise your daemon would see the new `.env` and ask *you* to share it back.

## Safety rules
| Rule | Why |
| --- | --- |
| **Only a person's click can share.** There's no MCP tool for it, and hooks never call it. | An agent, or a prompt injection hidden in a web page the agent read, could otherwise send your keys to the server. |
| **Kept apart from normal files.** Not stored by hash with the other files, not in history, not in briefings, not in the prompt feed, not in conflict-advice packages, not readable by agents. | Secrets should exist in as few places as possible. |
| **Only the latest share is kept.** Each share replaces the previous one. | Old keys shouldn't pile up on the server. |
| **Encrypted on the server**, and sent only to project members with the editor role or above. | A database leak shouldn't leak everyone's keys. Viewers don't need them. |
| **Still scrubbed from prompts.** Values you received are in your local `.env` now, so `scrub.py` removes them from your shared prompts like your own. | Receiving a secret shouldn't make it easier to leak. |
| **A warning when "Include values" is on:** "Everyone on the project keeps these values, even if you remove them later. Rotate the keys after the hackathon." | Sharing can't be undone, so say so before it happens. |

## What's in it (written)
Pure helpers, no disk or network:
- `build_share(env_bytes, include_values) -> bytes`: what gets sent. Values on: the bytes unchanged. Values off: `blank_env` of them.
- `blank_env(text) -> str`: every value removed; keys, comments and order kept.
  - `# OLD_KEY=sk-old` becomes `# OLD_KEY=`: commented-out keys are often real old keys.
  - A quoted value spanning several lines (like a private key) is removed whole.
  - Lines it can't understand are **dropped**, in case they hold a value. When unsure, send less.
- `add_missing(mine, theirs) -> str`: your file, plus the keys only `theirs` has, added at the end. Your values always win.

Still to write (needs `api_client.py` and the notification code):
- `on_env_saved(path)`: debounce, then show the share prompt.
- `share(path, include_values)`: read the bytes, `build_share`, send.
- `on_env_shared(event)`: show the receive prompt and apply the choice through `files.write_atomic`, telling the loop guard first.

## Needs on the server
- A `shared_env` table: project, file name (`.env`, `.env.local`, ...), who shared it, when, whether it has values, and the content **encrypted**.
- `POST /projects/{id}/env` (editors only) and a `env_shared` event over the WebSocket.
- `GET` returns it only to editors and above.

## Still to decide
- **How it's encrypted.** For the MVP, encrypt with a server-side key kept in the server's environment. That protects against a leaked database, but not against the server itself. True **end-to-end** encryption (only teammates' laptops can read it) is better but needs per-person keys: after the MVP.
- Values that span several lines, or have quotes (`KEY="a b"`). The parser must handle them, or at least never break them.
