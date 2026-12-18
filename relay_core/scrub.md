# scrub.py

**Status:** Written and tested (Dec 17, 2026; `tests/test_scrub.py`). Part B of the prompt hook.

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

## What's in it
- `scrub(text, env_values) -> Scrubbed`: the cleaned text, plus how many things were removed (so the hook can tell the person "1 secret was removed before sharing"). Reading the `.env` file is the hook's job; this stays pure.

## Decided while building (Dec 17, 2026)
| Question | Answer |
| --- | --- |
| Short `.env` values | Skipped under 8 characters (`DEBUG=1`, `PORT=8000`) |
| Key formats | Anthropic, OpenAI, Stripe, GitHub, GitLab, AWS key ids, Google, Slack, Hugging Face, npm, JWTs (Supabase keys are JWTs), `Bearer` tokens, private key blocks (even cut off before their end) |
| Partly secret | Only the password in `scheme://user:password@host`, and the value after `password=`, `api_key:`, `SECRET_TOKEN =`, "my password is ..." |
| Random-looking strings | At least 20 key-like characters (letters, digits, `_+=-`), with at least 2 digits and 2 letters, and entropy of 3.5 bits per character or more |
| Kept on purpose | File paths and URLs (the random-string rule never crosses `/` or `.`), git commit hashes (hex up to 40 characters), UUIDs, snake_case and kebab-case identifiers. They come up in prompts constantly, and removing them makes the shared prompt useless |
| False positives | A few, like the word after "token:". Harmless: only the shared copy changes; the agent sees the full prompt |

## Talks to
Pure function. Used by `relay_cli/hooks.py`, and by `relay_cli/mcp_server.py` for the fallback path.

## Think about before coding
- **False positives** (removing something that wasn't a secret, like a long commit hash or a UUID): how aggressive should the entropy rule be? A wrongly removed hash is harmless; a leaked key isn't. Err on the side of removing.
- Very short `.env` values (like `DEBUG=1`) would match everywhere. Skip values under ~8 characters.
