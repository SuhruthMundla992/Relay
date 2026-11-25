# scrub.py

**Status:** MVP (part of the shared prompt feed).

## What it is
Removes secrets from a prompt before it's shared with the project. It's pure logic: text in, cleaned text out.

## Why it exists
People paste things into prompts: API keys, passwords, database URLs. The shared prompt feed sends every prompt to every teammate, so secrets must be removed **on the laptop, before the prompt leaves it**. That's why this runs in the daemon's hook (`relay_cli/hooks.py`), not on the server.

## What it removes
- **Values from the local `.env` file.** The daemon can read your `.env` (it never syncs it), so any exact `.env` value that appears in a prompt gets replaced. This is the most reliable rule, because it knows your actual secrets.
- **Common key formats**, matched with **regular expressions** (regex: patterns that match text, like "starts with `sk-` followed by 20+ letters and digits"). For example OpenAI and Anthropic keys (`sk-...`), GitHub tokens (`ghp_...`), AWS keys (`AKIA...`), and **private key** blocks (`-----BEGIN ... PRIVATE KEY-----`).
- **Connection strings** with passwords in them (`postgres://user:password@host`).
- **High-entropy strings:** long runs of random-looking characters that are probably keys. **Entropy** here means how random a string looks; `aZ9kQ2...` scores high, ordinary words score low.

Each match is replaced with a placeholder like `[secret removed]`.

## What will go in it
- `scrub(text, env_values) -> ScrubResult`: the cleaned text, plus how many things were removed (so the hook can tell the user "1 secret was removed before sharing").

## Talks to
Pure function. Used by `relay_cli/hooks.py`, and by `relay_cli/mcp_server.py` for the fallback path.

## Think about before coding
- **False positives** (removing something that wasn't a secret, like a long commit hash or a UUID): how aggressive should the entropy rule be? A wrongly removed hash is harmless; a leaked key isn't. Err on the side of removing.
- Very short `.env` values (like `DEBUG=1`) would match everywhere. Skip values under ~8 characters.
