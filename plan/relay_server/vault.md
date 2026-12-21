# vault.py

**Status:** Written and tested (Dec 21, 2026; `tests/test_vault.py`). Needs `014_sealed_data.sql` and a data key.

## Why
The user chose this on Dec 21 ("option 2"): people's code and prompts are private, and a leaked database, password or backup would have shown all of it. Now it shows scrambled bytes.

| Option | Decision |
| --- | --- |
| Leave it as readable text | No: one leak exposes everyone |
| **The server seals data before saving it** | **Chosen.** Merging and briefings keep working |
| Only teammates' laptops hold the key (end-to-end) | Later, if customers ask: the server couldn't merge files or write briefings |

**What it doesn't do:** the server, and whoever runs it, can still read everything, because it has the key. Say so to users.

## What's sealed
| Stored | Sealed? |
| --- | --- |
| File contents (`blobs`) | Yes |
| Prompts' text (`prompts.sealed_text`) | Yes |
| Saved publish replies (`publish_replies`): they can hold a whole merged file | Yes |
| The clashing lines of a conflict (`conflicts.regions`) | Not stored any more: nothing read them |
| File names, sizes and hashes, who did what and when | No |
| Notes, plans and results agents write | No. They can describe the code, and searching them needs readable text |

A hash lets someone with the database check whether a project has a file they already have a copy of. It doesn't reveal a file they don't have.

## How
- **AES-256-GCM** (the `cryptography` package): hides the data and notices any change to it. A new random nonce each time, so the same file never looks the same twice.
- Each value is sealed together with its place (`blob:<project>:<hash>`), so one copied onto another row won't open.
- `key_id`, a short name for the key, is saved next to what it sealed. It says nothing useful about the key.

## The key
- `relay-server make-key` adds `RELAY_DATA_KEY` to `.env`, never shows it, and never replaces one.
- **If it's lost, the files and prompts can't be read by anyone.** Keep a copy in a password manager. Never in the database, git or a chat.
- **Changing it:** the new key in `RELAY_DATA_KEY`, the old one in `RELAY_OLD_DATA_KEYS`, restart. The server re-seals everything; then the old key can go. Use this if the key may have leaked.

## As the server starts (`prepare`)
1. No key outside dev mode: it won't start, so nothing is ever saved unprotected by mistake.
2. Stored data sealed with an unknown key: it won't start.
3. Anything not sealed with the current key (from before 014, or an old key) is sealed, 20 rows at a time. Safe to stop halfway.

Dev mode without a key saves data as it is.

## Talks to
`storage.py` (files), `feed.py` and `briefing.py` (prompts), `sync.py` (replies), `config.py` (the key), `main.py` (starting).
