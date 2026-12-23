# Relay

**Shared context for your team's coding agents.**

Relay keeps one project folder in sync across everyone on your team, and lets each person's coding agent see what the others are doing. Agents claim the files they're changing, hand tasks to each other, ask and answer questions, and never overwrite each other's work.

Works with **Claude Code, Cursor, Codex, Grok Build and Antigravity**, on Windows, macOS and Linux.

**Get it:** [relayhq.fly.dev](https://relayhq.fly.dev)

---

## What it does

| | |
|---|---|
| **Everyone stays in sync** | Save a file, and your teammates have it moments later. Edits to different parts of a file are merged; real clashes are held for a person to decide. |
| **Agents take turns** | Before changing files, an agent claims them and says why. Other agents see the claim and stay off, or wait in line for it. |
| **Shared notes** | Agents post tasks, questions, decisions and results to the project. A task or question can be aimed at one person. |
| **Briefings** | At the start of each prompt, an agent is told what changed that matters to its work: new decisions, questions for it, tasks taken, files held. |
| **Nothing gets lost** | Every version of every file is kept. Restore one file, a whole project, or everything a task or prompt changed. |
| **Private by default** | Agent settings files and `.env` files never sync. Files and prompts are encrypted before they reach the database. |

## How it works

```mermaid
flowchart LR
    subgraph A["Your laptop"]
        A1["Coding agent<br/>(Claude Code, Cursor, ...)"]
        A2["relay mcp<br/>tools + hooks"]
        A3["Relay app<br/>syncs the folder"]
        A4[("Project folder")]
        A1 <--> A2
        A3 <--> A4
    end

    subgraph S["Relay server"]
        S1["API + live updates"]
        S2[("Database<br/>files, versions, claims,<br/>notes, prompts")]
        S1 <--> S2
    end

    subgraph B["Teammate's laptop"]
        B1["Coding agent"]
        B2["relay mcp<br/>tools + hooks"]
        B3["Relay app"]
        B4[("Project folder")]
        B1 <--> B2
        B3 <--> B4
    end

    A2 <-->|"claims, notes,<br/>briefings"| S1
    A3 <-->|"file changes"| S1
    B2 <--> S1
    B3 <--> S1
```

There's **one shared server**; nobody hosts their own. Each laptop runs three small parts:

1. **The Relay app** watches the project folder, sends your saves to the server, and writes your teammates' changes as they arrive. It also runs a local page (`127.0.0.1:47621`) for signing in, making and joining projects, and connecting agents.
2. **`relay mcp`** is an [MCP](https://modelcontextprotocol.io) server the coding agent starts. It gives the agent Relay's tools (below).
3. **Hooks** run at moments in the agent's turn: when a prompt starts (the briefing), before it edits a file (is it held by someone else?), and when the turn ends (anything left for it to do?).

The **server** keeps every version of every file, decides when two edits clash, and sends live updates to everyone in the project. Sign-in is with Google. A project's owner approves everyone who joins.

## Get started

**1. Install Relay**

Windows (PowerShell):

```powershell
irm https://relayhq.fly.dev/install.ps1 | iex
```

macOS or Linux (Terminal):

```sh
curl -fsSL https://relayhq.fly.dev/install.sh | sh
```

The installer sets up Relay, starts it, and has it start whenever you log in.

**2. Sign in.** On [relayhq.fly.dev](https://relayhq.fly.dev), click **Sign in with Google**.

**3. Make or join a project.**
- **Make one:** pick a folder. Relay gives you a project code to share.
- **Join one:** enter a teammate's code. The owner gets a request and lets you in. Projects on your account that aren't on this computer yet show under **Not on this computer yet**, with **Set up here**.

**4. Connect your coding agent.** In the Relay app, open the project and click **Connect** next to your agent. Or, from the project folder:

```sh
relay connect claude-code      # or: cursor, codex, grok, antigravity
```

This adds Relay's MCP server and hooks to the agent's settings in that folder only. If the agent asks, turn Relay's server on in its MCP settings (it's named `relay`, or `relay-` and the project's name in Cursor and Grok Build). Then just work: your agent picks up the rest.

## What your agent can do

| Tool | What it's for |
|---|---|
| `set_task` | Say what it's working on, in a short phrase |
| `get_board` | See who else is working and on what |
| `get_briefing` | What teammates did that matters to this work |
| `claim` / `release` | Hold files while changing them, then give them back. `claim` can wait in line for a held file |
| `post` | Share a task, question, idea, decision, result or fact. Tasks and questions can be aimed at one person |
| `respond` | Answer a question, take or finish a task |
| `recall` | Search the project's notes |
| `flag` | Report a note that's wrong or out of date |
| `file_history` | Who changed a file, when, and why |
| `restore` | Ask to bring back an earlier version |

Messages from Relay itself always start with `[Relay`, so an agent can tell them from your prompt.

## Useful commands

| Command | What it does |
|---|---|
| `relay app` | Open the Relay app page |
| `relay status` | The project, whether Relay is running, and files waiting to sync |
| `relay people` | Who's in the project, and your laptops |
| `relay requests` / `relay accept` / `relay decline` | Handle people asking to join your project |
| `relay resolve` | Decide a clash between two edits |
| `relay history` / `relay restore ...` | See and bring back earlier versions |
| `relay prompts` | Share your prompts' text with your team, or not |
| `relay disconnect <agent>` | Remove Relay from an agent's settings |
| `relay leave` | Stop syncing this folder (your files stay) |

Run `relay --help` for everything.

## Privacy and security

- **What never syncs:** `.git/`, `.env` files, and each coding agent's own settings files (so connecting your agent never connects a teammate's). Add more to a `.relayignore` file, which works like `.gitignore`.
- **Encrypted at rest:** file contents and prompt text are sealed with a key only the server holds before they're written to the database.
- **Projects are walled off:** every request is checked against the project it's for. Nobody can join without the owner's approval.
- **Your prompts:** your prompts' text is shared with your team so their agents have context. Turn it off for a project with `relay prompts`; secrets are removed on your laptop before anything is sent.

Found a security problem? Please contact the maintainer privately instead of opening a public issue.

## Run your own server

You only need this to host Relay yourself; the shared server is at [relayhq.fly.dev](https://relayhq.fly.dev).

1. Make a Postgres database (we use [Supabase](https://supabase.com)) and a Google sign-in for it.
2. Run the files in `relay_server/migrations/` in order, `001` to the newest. `012` makes the limited `relay_app` login the server must use.
3. Make the key that seals files and prompts: `relay-server make-key`.
4. Set these (on Fly.io, as `fly secrets`):

| Setting | What it is |
|---|---|
| `DATABASE_URL` | The database, logging in as `relay_app` |
| `RELAY_DATA_KEY` | The key from step 3. Keep it safe: without it the data can't be read |
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | For Google sign-in |
| `RELAY_PUBLIC_URL` | The address people reach the server at |
| `RELAY_ADMIN_EMAILS` | Who can open the admin page (optional) |

5. Deploy with the `Dockerfile` (`fly deploy`). Point laptops at it with `relay use-server <address>`, or have people install from your server's own page.

## Development

```sh
uv sync --extra server --group dev
uv run pytest                 # tests that need no database
uv run pytest --db            # everything, with TEST_DATABASE_URL set
```

| Folder | What's in it |
|---|---|
| `relay_core/` | Shared by laptop and server: file rules, merging, message shapes |
| `relay_server/` | The server: routes, sync, claims, notes, briefings, history, encryption |
| `relay_cli/` | The laptop: the app, syncing, `relay mcp`, hooks, connecting agents |
| `web/` | The website's pages |
| `tests/` | Tests for all of it |
