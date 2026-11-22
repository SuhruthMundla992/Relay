# local_api.py

**Status:** Later. Not needed for the website-first MVP.

## What it is
A small API on **localhost** (your own computer; only programs on this laptop can reach it) that exposes the running daemon's state: sync mode, Incoming, drafts, claims, connection status.

## Why
So other local tools can show and control the daemon without duplicating its logic:
- A future **VS Code extension** (an add-on that runs inside the editor): a status bar mode switch, an Incoming panel, claim badges in the file explorer, conflicts shown in VS Code's merge editor.
- mcp_server.py, if it should go through the daemon instead of straight to the server.

## Think about before coding
- Protect it with a local token: any program on the laptop can reach localhost.
