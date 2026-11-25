# project.html

**Status:** MVP (simple version).

## What it is
A project's live dashboard. It's the screen to show in the demo video.

## Sections
- **Who's online:** each person and their agents' sessions.
- **Tasks:** what each agent is working on.
- **Claims:** which files are reserved, colored by owner. (Later: a full file tree with claims highlighted.)
- **Live change feed:** "Alex's Claude edited `auth.py` · v18 · 3s ago".
- **Context bank:** recent plans and decisions.
- **Prompt feed:** every shared prompt, live ("Alex → Claude Code: set up a Flask backend in src/").
- **Privacy banner and toggle:** "Prompts in this project are shared with members", with a switch to stop sharing yours.
- **Share** button (opens `share.html`) and the `relay open <project>` command to copy.

## How it stays live
`static/app.js` listens on the WebSocket. When an event arrives, the affected section is refreshed by fetching a fresh HTML fragment for just that part.
