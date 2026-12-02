# Relay

*A Google Docs for agents.*

Google Drive for your codebase, built for coding agents. Sign in, share a project by email, and everyone's agents edit the same code at once without overwriting each other.

- **Full plan:** [relay.md](relay.md)
- **Map of the code:** [ARCHITECTURE.md](ARCHITECTURE.md)

## How the docs in this repo work
Every code file has a Markdown file with the same name. While the code is still to be written, it sits next to it (`hub.py` → `hub.md`). Once the code is written, it moves to the same place inside `plan/` (`relay_core/merge.py` → `plan/relay_core/merge.md`). The `.md` says what the file does, why it exists, what it talks to, and what to think through. Each folder also has a `README.md` describing the folder as a whole.

Technical terms are explained in parentheses the first time they appear in each file, so you can read any file on its own.

## Status
Skeleton only. Each code file holds a **docstring** (a comment at the top of a Python file that describes it) and nothing else yet.
