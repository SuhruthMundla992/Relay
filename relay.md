# Relay: Google Drive for Your Codebase, Built for Coding Agents

*Working name. Game plan, v3: accounts, sharing, sync modes, and the 2-week MVP.*

## Context

At a mini hackathon we had 30 minutes and three people, each with their own coding agent. Setting up git would have eaten the clock. So we built three separate versions and ended up with three outputs instead of one.

What we needed was Google Drive for the codebase. Sign in. Share the project like a Google Doc. Everyone's agent works on the same project at once without breaking each other's work.

**Goal:** a Drive-like home for code projects where people and their agents collaborate with almost no setup. It should be a flagship resume project with a benchmark that recreates the hackathon problem.

**Decisions so far:** Python core. Multi-user from day one. Works with any MCP-capable agent (Claude Code, Codex, Cursor). Email or Google sign-in. Projects are saved to your account *and* your laptop. Each person chooses how changes reach their files.

## Design principles

1. **Feels like Drive.** Sign in, see My Projects and Shared with me, share by email.
2. **Your files stay yours.** Every project lives in your cloud account and as a normal folder on your laptop.
3. **You control your folder.** Nothing changes your files unless your sync settings allow it.
4. **Agents never clobber each other.** Line-level merges plus claims.
5. **Agents share a brain.** Every agent can see what the others are doing and why.
6. **Nothing gets lost.** Every change is in the history and can be undone.

## The user flow

1. Suhruth signs in on the Relay website, or runs `relay login` in the terminal.
2. He runs `relay upload ./my-app`, or creates a new project. It's now in **My Projects**, saved in the cloud, and still in his local folder.
3. He clicks **Share**, types two emails, and picks **Editor**.
4. A teammate gets an email and clicks **Accept**. Relay asks where to put the folder, downloads it, then shows: "This project needs `pip install -r requirements.txt`. Install now?"
5. Each person picks a **sync mode** (below). Their agents get the Relay MCP tools automatically.
6. Everyone works. The dashboard shows who's doing what, live.
7. At the end, anyone can run `relay export --git` to get a normal git repo with the full history.

## Sync modes (two switches, per person, per project)

The shared cloud copy is the **main version** of the project. Your laptop folder is **your copy**. Two switches decide how they talk:

| Switch | On | Off |
| --- | --- | --- |
| **Auto-receive** | Teammates' changes land in your folder within a second or two. | Changes wait in an **Incoming** list. You pull them when you're ready, all at once or one at a time. |
| **Auto-share** | Your saves go to the main version right away. | Your saves stay as **private drafts** until you hit Publish. |

This gives you three common setups:

- **Live mode** (both on): the hackathon setup. Everyone sees everything instantly.
- **Review mode** (share on, receive off): your work goes out, but nobody else's changes touch your folder until you pull them.
- **Version control mode** (both off): works like git pull and push, with no git setup.

You can switch modes any time. Owners can set a default for a project, like "everyone starts in live mode."

The same merge engine makes all three work. Relay always remembers which version your copy is based on, so it can merge in either direction whenever you choose.

## How merging works (the core idea)

Google Docs merges keystrokes. Agents don't type. They read a file, think, then write the whole file at once. If agent A writes a file based on what it read 30 seconds ago, a plain overwrite would wipe out what agent B changed during those 30 seconds.

So Relay uses a **three-way merge**. Here are the three versions:

- **Base:** the version your copy last synced from.
- **Mine:** your copy now.
- **Theirs:** the main version now.

Relay works out what changed from Base to Mine, meaning only the lines you touched. Then it applies just those lines on top of Theirs. If your changed lines don't overlap with anyone else's, the merge is clean. If they do, Relay shows the conflict and the agent or person picks a version. Claims make conflicts rare.

Pulling works the same way in reverse. Relay applies teammates' changes onto your copy without wiping your unpublished edits. Git uses this same idea for branch merges. Relay just runs it automatically and continuously.

## System overview

```
   Web app (sign in, My Projects, Shared with me,
            Share dialog, live dashboard, history)
                        |
                 relay-server (FastAPI)
      accounts | projects | sharing | merge engine
      claims | context bank | history | WebSockets
          |                         |
   Postgres (metadata)      Object storage (file contents)
          \_______ Supabase: Auth + Postgres + Storage
                        |
        WebSocket to each person's laptop
        /               |                \
  relay daemon     relay daemon     relay daemon
  + local folder   + local folder   + local folder
  + MCP for agent  + MCP for agent  + MCP for agent
```

## Component 1: Accounts, projects, and sharing

**Auth:** Supabase Auth with Google sign-in plus an email link (magic link). Don't build login yourself. FastAPI checks the Supabase token on every request.

**Projects:** each project has one owner and is listed under the owner's **My Projects**. Shared projects show up under **Shared with me**.

**Roles, like Google Docs:**

- **Owner:** everything, including deleting and transferring.
- **Editor:** read, write, and invite others (if the owner allows it).
- **Viewer:** read-only download. Their agents can read but not publish.

**Sharing:** invite by email, or create a share link with a role attached. An invite is pending until accepted. The owner can remove anyone at any time.

**Storage:** file contents go in object storage, saved by content hash, so identical files are stored once. Postgres holds the metadata: which file path points to which content in which version. Set a per-account storage cap.

## Component 2: relay-server

A Python FastAPI app with WebSockets.

- **Main version per project.** The current files plus a version counter that goes up on every published change.
- **Merge engine.** It three-way merges incoming changes and applies them **one at a time, in order** per project. One writer per project keeps it correct.
- **Fan-out.** After each change, it notifies everyone in the project. Live-mode daemons apply it right away. Others add it to Incoming.
- **Permission checks** on every action, based on the user's role.
- **Claims, context bank, and history.** These are described below.

## Component 3: relay daemon (on each laptop)

The CLI and background process: `relay login`, `relay upload`, `relay open <project>`, `relay pull`, `relay publish`, `relay mode live|review|manual`.

- **Accept and download.** Pulls the project into the folder you choose.
- **Dependency setup.** It detects `requirements.txt`, `pyproject.toml`, or `package.json`, then shows the exact commands. It creates a virtual environment for Python. It **only runs installs after you confirm**, because install scripts can run arbitrary code on your machine. You can skip it and install later with `relay setup`.
- **File watcher** (`watchdog`). Catches every save, even from agents that ignore Relay's tools.
- **Base tracking.** Remembers the version each file is based on, for three-way merges.
- **Sync engine.** Follows your two switches. It pushes or queues your saves, and applies or queues incoming changes.
- **Loop guard.** Skips its own writes by content hash, so changes don't bounce back and forth.
- **Offline queue.** Saves wait if wifi drops, then sync when you're back.
- **Ignore list.** It never syncs `node_modules`, `.venv`, build folders, or `.env` files. Add more patterns in `.relayignore`. Secrets in `.env` stay on your laptop.
- **MCP server** for agents (official `mcp` Python SDK).
- **Symbol parser** (`tree-sitter`) for symbol-level claims.

## Component 4: Claims

A claim says "my agent is working on this. Please don't touch it."

- **Granularity:** a symbol (`auth.py::login`), a file, or a folder.
- **Exclusive for writing.** Anyone can still read.
- **Leases, not locks.** Each claim lasts 5 minutes and renews automatically through a heartbeat, so a closed laptop frees its claims.
- **Checked in one database transaction**, so two agents can't both win the same symbol at the same instant.
- **Backed by the merge engine,** which still catches overlaps from agents that skip claiming.

Pseudocode to write yourself first:

```
claim(session, targets):
  in one transaction:
    for each target:
      find active claims that overlap (same symbol, parent file, or child symbol)
      if owned by another session: add to conflicts
    if conflicts: return DENIED + who holds them + their intent
    insert claims with expires_at = now + 5 min
    return GRANTED
  broadcast "claims changed"
```

## Component 5: Shared context bank

The project's shared memory. Agents read it before editing and write to it after.

- **Why:** claims stop agents from touching the same code. The bank stops contradicting decisions in different code, like one agent using SQLite while another sets up Postgres, and it stops duplicate work.
- **One entry holds:** who (person, agent), kind (`task`, `plan`, `decision`, `outcome`), a 3 to 5 sentence summary, and targets (files and symbols).
- **Recall rules:** return only entries that overlap what the agent is about to touch, plus every project-wide `decision`, under a token budget. Add `pgvector` embedding search later.
- **Summaries, not raw reasoning.** Raw reasoning is long and noisy, and most agents don't expose it.
- **Saved with the project,** so a teammate who joins next week can catch up on every decision.

## Component 6: History and checkpoints (your snapshot idea)

- Every published change is kept as a diff, with who made it, which agent, and when.
- **Checkpoints** are named points in history. Relay creates them automatically before each agent's change and every few minutes. You can also add one by hand, like "demo working."
- **Undo** one change, or **roll back** to any checkpoint, from the web app. It looks like Google Docs version history.
- **Export:** `relay export --git` turns the history into a real git repo, one commit per checkpoint.

## Component 7: Web app and dashboard

- **Drive-style home:** My Projects, Shared with me, Share dialog, roles.
- **Project dashboard:** who's online, each agent's task, a file tree with claims highlighted by owner, a live change feed, context bank entries, and the history timeline.
- **Run status (optional):** the owner sets a check command like `python -m pytest -x`. The owner's daemon runs it after each change and shows green or red, plus which change broke it.
- **Stack:** FastAPI templates + HTMX + a small WebSocket script. That keeps everything in Python.

## MCP tools the agents see

| Tool | What the agent uses it for |
| --- | --- |
| `start_session(task)` | Join the project's board with a task. |
| `get_board()` | See every session, task, and claim. |
| `recall(targets)` | Read relevant plans and decisions before editing. |
| `claim(targets, intent)` | Reserve symbols or files. |
| `record(kind, summary, targets)` | Save a plan, decision, or outcome. |
| `get_incoming()` | See teammates' changes waiting to be pulled (review or manual mode). |
| `get_notifications()` | Read warnings, like "a function you call just changed." |
| `release(targets)` | Give claims back. |
| `end_session(summary)` | Finish and release everything. |

Pulling and publishing stay **human actions** by default. Agents can see what's incoming, but you decide what lands in your folder.

## Data model (Postgres)

- `users`: id, email, name (from Supabase Auth)
- `projects`: id, owner_id, name, check_command, default_mode, created_at
- `shares`: project_id, user_id or invite_email, role, status (pending or accepted)
- `devices`: id, user_id, name, token_hash
- `file_versions`: project_id, path, content_hash, version
- `changes`: id, project_id, user_id, session_id, path, diff, project_version, created_at
- `copies`: user_id, device_id, project_id, base_version, auto_receive, auto_share
- `sessions`: id, user_id, device_id, project_id, agent_kind, task, status, last_heartbeat
- `claims`: session_id, target_kind, target, intent, expires_at
- `context_entries`: project_id, session_id, kind, summary, targets, created_at
- `checkpoints`: project_id, project_version, label, created_at
- `notifications`: session_id, change_id, message, read_at

## Repo layout

```
relay/
  relay_core/     # pydantic schemas, merge engine, symbol diff
  relay_server/   # FastAPI app: auth, projects, sharing, sync, claims, bank, history
  relay_cli/      # daemon: login, upload, open, watcher, sync modes, deps setup, MCP
  web/            # templates + htmx: Drive home, share dialog, dashboard
  bench/          # hackathon benchmark harness
  tests/
```

Tooling: `uv`, `pytest` + `pytest-asyncio`, `ruff`, pydantic, and the Supabase Python client.

## 2-week MVP (ship this first)

**Goal:** a working, demoable version for your resume by about Sunday, December 6. The core sync engine gets the most time. Everything else is the smallest version that makes the demo work.

**Timing flag:** Thanksgiving break falls in week 1. Do the heaviest build days then. Week 2 runs into finals, so keep those days light and fix-focused.

### $0 stack

- **Supabase free tier:** auth (Google and email link), Postgres, 1 GB file storage. It pauses after a week of no activity, so open it now and then.
- **Server on your laptop** plus a free tunnel (such as Cloudflare Tunnel) for a public URL. No paid hosting until it needs to run 24/7.
- **Free libraries:** FastAPI, watchdog, tree-sitter, merge3, the MCP Python SDK.
- **Agents:** your existing subscription, plus friends' for testing.

### In scope

- Create and join a project, file watcher, three-way merge on save, live sync, ignore list, loop guard. **This is the core.**
- Supabase sign-in, plus sharing by email or link (owner and editor only).
- MCP tools: `start_session`, `get_board`, file-level `claim` and `release`, simple `record` and `recall`.
- A simple live dashboard: who's online, each agent's task, claims, and recent changes.
- Dependency detection with a "run this install?" prompt.
- A mini benchmark: one small app spec, built two ways (three separate copies vs this tool), one run each.

### Cut until after the MVP

Symbol-level claims, review and version control modes, checkpoints and undo, git export, semantic warnings, viewer role, run status, and the full benchmark.

### Day-by-day

**Week 1: make sync work**

- **Days 1 to 2:** Phase 0 basics. Hello-world MCP server, WebSocket echo server, a three-way merge on strings. Pseudocode the merge first.
- **Days 3 to 5:** server plus `create` and `join` with a temporary project code, file watcher, upload and download, loop guard.
- **Days 6 to 7:** three-way merge on save and its tests. Three folders on your laptop stay in sync.

**Week 2: make it a product**

- **Days 8 to 9:** Supabase auth and sharing. Replace the project codes with real accounts.
- **Days 10 to 11:** MCP tools, file claims, basic context bank.
- **Day 12:** dashboard and dependency prompt.
- **Day 13:** real test with two friends on three laptops. Fix what breaks.
- **Day 14:** mini benchmark, demo video, README, X post.

### Done means

- Three people sign in, one shares a project, two accept and install dependencies.
- Three agents edit the same project at once, and all three folders end up identical.
- Claims stop two agents from editing the same file.
- One agent records a decision, and another agent recalls and follows it.
- The merge engine and loop guard have passing tests.
- A demo video and README are up.

### Resume bullets (use the last one only after the test runs)

- Built a sync engine using three-way merges that lets multiple users' coding agents edit one shared codebase live without overwriting each other.
- Designed an MCP coordination layer with leased file claims and a shared context bank so agents from different users avoid duplicate and conflicting work.
- In a 30-minute build test, 3 agents produced one working app vs. 3 unmerged copies without the tool.

The phases below are the full roadmap after the MVP ships.

## Build phases

**Phase 0: Learn the pieces (3 to 4 days)**

- A hello-world MCP server connected to Claude Code.
- A FastAPI WebSocket echo server with two clients.
- A three-way merge on two strings by hand (`difflib`, then the `merge3` package).
- Supabase Auth sign-in from a tiny FastAPI app.

**Phase 1: Sync engine, no accounts yet (1 to 1.5 weeks)**

- Throwaway project codes just for development. Upload, open, file watcher, base tracking, three-way merge, loop guard, ignore list.
- Live mode first, then the two switches: the Incoming list, `pull`, drafts, `publish`.
- Demo: three folders on your laptop. One in live mode, one in review mode, one in manual mode.

**Phase 2: Accounts and sharing (1 week)**

- Supabase Auth, My Projects, Shared with me, email invites, roles, permission checks.
- Cloud storage for file contents.
- Accept flow with dependency detection and confirmed install.
- Demo: share a project with a friend's email. They accept, install, and they're working in under two minutes.

**Phase 3: Claims and MCP tools (1 week)**

- File claims, then symbol claims with tree-sitter. Board and session tools.

**Phase 4: Context bank (4 to 5 days)**

- `record` and `recall` with target filtering.
- Demo: agent A records "we're using JWT." Agent B follows it without being told.

**Phase 5: History, web dashboard, run status (1 week)**

- Checkpoints, undo, roll back, git export, Drive-style web UI, live dashboard. Deploy (Fly.io or Railway, plus Supabase).

**Phase 6: Semantic warnings (1 week)**

- Detect signature changes and removed functions. Warn sessions whose code calls them.

**Phase 7: The hackathon benchmark**

- A small app spec that three agents can split up, 30 minutes per condition: (a) three separate copies merged by hand at the end, (b) git branches, (c) Relay in live mode without the context bank, (d) full Relay in live mode, (e) full Relay in review mode.
- Measure: is there a working app at minute 30, features finished, time lost to setup and merging, duplicate work, broken-build minutes.
- Then run it for real at a mini hackathon and post the results.

## Key risks

- **Scope.** Accounts and sharing roughly double the work. Keep Phase 1 account-free so the hard part (sync) gets built and tested first.
- **Sync bugs are sneaky.** Test the merge engine, loop guard, and mode switching before building on top.
- **Security.** Running install commands from someone else's project. Always show and confirm them. Never sync `.env` files. Check roles on every request.
- **Half-finished cross-file changes in live mode.** Run status makes them visible right away. Review mode avoids them entirely.
- **Storage costs.** Content-hash dedup, ignore lists, a file size cap, and a per-account quota.
- **Agents skipping the tools.** The merge engine still protects against overwrites.

## Ground rules for this build

- Write pseudocode first for the merge engine, sync modes, claims, and recall.
- Use AI to explain things, not to generate whole modules.
- Be able to explain every piece out loud, especially three-way merges, why claims use a transaction, and how the two sync switches work.
- Make small, frequent commits to your own repo for Relay itself.

## Verification

- **Unit tests:** clean merges for non-overlapping edits, conflicts for overlapping ones, ordering of near-simultaneous saves, pull with unpublished local edits, publishing drafts, the loop guard, permission checks per role, claim overlap rules, the 50-simultaneous-claims race, and TTL expiry.
- **Local integration test:** one server and three daemons in three folders, one per sync mode, driven by scripted edits. After everyone pulls and publishes, all three folders end up byte-identical.
- **Sharing test:** invite an email, accept, confirm the download and the dependency prompt, then confirm that Viewers can't publish.
- **Real-world test:** a 30-minute build with two friends on three laptops.
