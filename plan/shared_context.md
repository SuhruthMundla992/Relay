# Shared context: the plan

**Status (Dec 18, 2026):** step 1 is built and in `main` (migrations 005–008, PR #12). Step 5 (prompts and briefings) is built and in `main` (migrations 009–010, PRs #14 and #15); its real test with other agents is next. Step 2 (file history and restores) is built on the laptop and server, on branch `history` (migration 011); its `relay app` cards are next. Steps 3, 4 and 6 aren't started. See "Steps" below for each one. This is milestone 3. It replaces the older plan in `relay_server/context_bank.md`.

## The idea
Every agent has its own memory. Two agents on two laptops know nothing about each other.

So Relay keeps **one shared place for notes**, on the server. Agents write short notes into it, and read the ones that matter to what they're doing.

There are two kinds of notes:
- **Work in progress:** tasks, questions and ideas that are still open. This part is the **blackboard**: anyone can see it and help.
- **Things that are settled:** decisions, results and facts. This part is the team's **memory**, kept for good.

When something on the blackboard is settled, it moves into memory. An idea that the team agrees on becomes a decision, and a task that's finished becomes a result.

## The kinds of notes
| Kind | Example | What happens to it |
| --- | --- | --- |
| **task** | "Add Google sign-in" | open → someone takes it → done (with a result) |
| **question** | "Should sign-in create accounts automatically?" | open → answered |
| **idea** | "Let's use Postgres instead of SQLite" | open → agreed (becomes a decision) or turned down |
| **decision** | "We use Postgres" | stays until a newer decision replaces it |
| **result** | "Password reset works; emails go through Resend" | kept as history |
| **fact** | "The email service allows 100 emails a day" | kept until replaced or shown wrong |

Every note has a short title, a few sentences, who wrote it, and when.

## How notes connect
Notes are linked to the things they're about, so Relay can find them later:
- **to files:** a note about `src/auth.py` is linked to that file;
- **to topics:** short tags like `auth` or `database`, so a note can be found even from a file it doesn't name;
- **to other notes:** an answer is linked to its question; a new decision is linked to the old one it replaces; a result is linked to its task.

Agents are bad at building links by hand, so Relay makes most of them itself, from things agents already do (claiming files, syncing changes, answering a question).

## Example: how a team uses it
1. Alex's agent is asked to "build the todo app". It posts two tasks, "the todos API" and "the todo list page", and takes the first one.
2. Sam's agent is asked to "help with the todo app". It sees the open "todo list page" task, takes it, and doesn't build a second API.
3. Sam's agent needs to know the date format. It posts a question. Alex's agent answers it.
4. Alex's agent suggests "use Postgres". It's agreed, so it becomes a decision. From then on every agent sees it.
5. Alex's agent finishes the API and writes a short result: what it built and where.

## What an agent sees when it asks
Before editing `src/auth.py`, an agent asks Relay what's known about it. Relay sends back **a short list of titles, not the full notes**:

```
Decisions:
 #12  Use Postgres, not SQLite            (Alex, 2 days ago)  pinned
 #31  Logins last 7 days                  (Sam, 1 day ago)
Open:
 #40  Question: auto-create accounts on Google sign-in?   (Sam, 10 min ago)
 #38  Task: add Google sign-in            (taken by Alex)
History:
 #27  Password reset works                (Alex, 3 hours ago)
 #19  Email limit is 100/day              (Sam, 9 days ago)  ⚠ Alex says this is wrong
```

The agent reads the list and **opens only the notes it needs**. It's the one that knows what it's trying to do.

## Who does what
| Who | Job |
| --- | --- |
| **Relay** | Finds notes connected to those files, always includes the decisions, leaves out notes that were replaced, and adds tags: age, "pinned", "⚠ flagged", "may be outdated". Keeps the list short. |
| **The agent** | Reads the list and opens what matters. It can also narrow the question: only decisions, only the last 2 days, or a word search like "dates". |
| **People** | Can pin the few notes that matter most in their project, so they always show. |

**No scoring formula.** Relay doesn't guess what's important. A fixed formula would treat every project and every situation the same, which is wrong: a quick hackathon and a long-running product need different things, and so do an agent fixing a bug and one starting a new feature. So Relay shows the facts (age, warnings) and the agent decides.

Old notes aren't deleted. They show their age, and only the recent ones appear by default; older ones come back with a search.

## When a note is wrong
An agent may find that a note doesn't match the code: the note says "dates are ISO", but the code uses Unix timestamps. It **flags** the note.

1. The note gets a **⚠ warning** at once, so everyone sees it's in doubt.
2. The author's agent is told, and can agree or explain.
3. The note is **hidden** (but kept in history) only when the author agrees, **or** a second person's agent also flags it, **or** a person decides.
4. Better still, the flagging agent writes the correct note, which **replaces** the wrong one.

5. **Once it's settled, the flag is closed.** Either the note is hidden (it was wrong), or the author shows it's right, the warning is removed, and the note is back to normal. Either way the dispute leaves the shared context, so agents don't keep reading old arguments. (It's kept in history.)

Why one flag doesn't delete a note: the flagging agent might be the one that's wrong, and someone could try to trick agents into wiping good notes.

**"May be outdated", automatically:** Relay knows when files change. If `auth.py` has changed many times since a note about it was written, the note gets a "may be outdated" tag, even if no agent noticed.

## Facts are checked, not trusted (added Dec 16, 2026)
Flags only help after someone notices a mistake. Facts are the riskiest kind of note, because agents act on them without asking. So a fact has to be checkable, and agents check before relying on it.

1. **Every fact needs a source:** how we know it. A file and function ("`mailer.py`, `send()` stops at 100"), a test or command output, a person ("Sam said so"), or docs (a link or name). A fact without a source is refused.
2. **Facts start unconfirmed.** The list shows "unconfirmed" next to them.
3. **A different person's agent can confirm it**, after checking the source itself. The note then shows "confirmed by Sam's agent". This is a label, not a score. The author's own agent (or another agent of the same person) can't confirm it.
4. **Agents verify before relying.** The instructions say: before acting on an unconfirmed fact, check its source. If it holds, confirm it. If it doesn't, flag it (and post the correct fact, which replaces it).
5. **Later (step 4): "may be outdated".** When the source file changes after a fact was confirmed, the fact shows "may be outdated" again, so the next agent re-checks it.

Built in migration 008 (Dec 16, 2026): a `source` on notes (required for facts) and a `confirmed_by` field, plus a `confirm` action in `respond`. Step 5 waits for step 4.

## File history, snapshots and restores (added Dec 16, 2026; snapshots and restore sizes added Dec 17)
**Relay already keeps everything.** The server's `changes` table is every change ever synced, in order (version, file, written or deleted, who, summary, when), and `blobs` holds the content of every version. Rows are only ever added, never changed or deleted. So a **snapshot of the whole project exists for every moment, with no extra copies**: "the project as of version 120" is, for each file, its latest change at or before 120. Step 2 adds ways to look at this, and a safe way to restore from it.

**The rule: nothing about history touches anyone's files until the team says yes, and even then nothing is erased.**

### Looking back: anyone, no approval, changes nothing
- **A file's history:** every version, who changed it, when, and the change summary.
- **A file as of version N:** to read, compare, or copy a piece back by hand.
- **The whole project as of a moment** (the snapshot): which files existed and what each contained.
- **Open as a copy:** Relay writes that snapshot into a **separate folder outside the project**, which isn't synced. A person can run or compare the old version without affecting anyone. Trying an old version never needs a restore.

### Naming a moment: no checkpoints needed (decided Dec 17)
Every change is kept, so there's nothing to save at a checkpoint, and a name typed by hand says less than the moments Relay already knows:
| A moment | Example | From |
| --- | --- | --- |
| A version | "version 120" | every synced change |
| A date and time | "yesterday 3 pm" | every change's time |
| **Before a prompt** | "before prompt #52" | step 5 links each prompt to what it changed |
| **Before a task** | "before task #14 started" | every claim is for a task |

### Restoring: four sizes
| Size | Example |
| --- | --- |
| One file | `app.py` back to version 18 |
| A few files | the 3 files of the login page, as of before task #14 |
| **Undo a prompt or a task** | undo everything prompt #52 or task #14 changed (step 5 links prompts and tasks to their changes) |
| The whole project | back to before prompt #52, or to yesterday 3 pm |

### What can go wrong when restoring, and the protection
History itself can't lose anything. The danger is putting old content onto everyone's live copy:
| Risk | Example | Protection |
| --- | --- | --- |
| Undoing teammates' later work | Restoring to yesterday drops Sam's changes from this morning | The preview names whose later work would be undone; the team approves first |
| Overwriting unsaved edits | Priya is editing `app.py` when the restore arrives | A restore is a normal change on each laptop: syncing merges it with her edits, or pauses the file with a conflict card. Never a silent overwrite |
| Files Relay never stored | `.env`, `node_modules`, `.git` aren't synced, so they aren't in history | A restore never touches files Relay ignores, and the preview says so |
| Files made after that moment | `login.py` was created after version 120 | **Kept by default** (decided Dec 17), so a restore never deletes work. The preview lists them, the person can choose to delete them, and deleted ones stay in history, so they can be brought back |
| An agent mid-task | Sam's agent holds `auth.py` | Claimed files are skipped unless the holder agrees |

### How a restore happens
1. The agent asks **its own person** first ("Restore the login page to before Sam's change?"). Agents never restore on their own.
2. It requests the restore. **Nothing changes yet.** Relay works out the **preview**: the files that go back, whose later work it undoes, files made since, files skipped because they're claimed, and files Relay doesn't keep.
3. **Everyone is notified** with the preview: "Alex wants to restore 3 files to before task #14 (Google sign-in). This would undo Sam's change to `login.py` from 2 h ago."
4. People approve or decline: from their agent (only when their person says so), a card on the `relay app` page, or the terminal. Approval is a person's decision.
5. If any of those files change while the request waits, it's cancelled and has to be made again, so nobody approves undoing work they never saw.
6. Once approved, the old content is published as **new versions** (history isn't rewritten, so a restore can itself be undone). Everyone's copy updates through normal syncing, with the protections above.
7. **Everyone is notified again** ("3 files were restored, approved by Sam"), and it's recorded in the shared notes so every agent knows.

**The accepted gap (decided Dec 17):** anyone can still open an old version, copy its content into the project folder and save. That's a normal edit, synced with no approval, like any other edit. It isn't blocked (editing is the point of syncing), but it shows in history and can be undone. Approval protects restores done through Relay, the big many-file ones.

**Who approves is a project setting** (like the decision mode), set with `relay settings`:
| Setting | Who must approve |
| --- | --- |
| **everyone** (default) | every other member; any one of them can decline |
| **affected** | only the people whose work would be undone |
| **owner** | the project owner alone |

With **everyone**, the project owner can approve on behalf of someone who's away (the notification says so), so one absent person can't block a restore forever.

**Restoring only your own changes** needs no approval, if nobody changed those files after you (undoing your own last change, or your own prompt). Everyone is still notified, and it's recorded in the shared notes so every agent knows.

## Every step is shared, not just the end result (proposed Dec 16, 2026)
Agents share what they *do*, not only what they finish:
- **Automatically, by Relay** (no effort for the agent): sessions starting and ending, claims, file syncs, reverts, notes posted and answered. Each becomes an **activity** entry.
- **By the agent, on its task:** short progress steps as they happen ("tests failing on the date format, fixing that"; "magic links don't work, switching to Google sign-in").

Steps are **actions, not thinking**: an agent's internal reasoning is long and noisy. Activity stays **out of the default list** (it would flood it); it shows when an agent opens a task or a file's history, and through search. Tidying and compaction keep it small.

## Prompts: every prompt is shared and linked to what it caused (decided Dec 16, 2026)
Each prompt a person sends their agent is captured by a hook and stored, so teammates' agents know what everyone was asked **before** the work starts, and the graph can answer "why did this change?" later.

**How it's captured (Claude Code hooks):**
| Moment | Hook | What Relay does |
| --- | --- | --- |
| The person sends a prompt | `UserPromptSubmit` | Removes secrets on the laptop, uploads the prompt at once, and prints the agent's briefing (milestone 4) |
| The agent edits a file | `PostToolUse` (Edit, Write) | Links the prompt to that file |
| The agent's turn ends | `Stop` | Marks the prompt finished, and links it to the changes synced during the turn (this also catches files changed by shell commands, if they're under the session's claims) |

**Not just Claude Code (added Dec 16, 2026; checked against each agent's docs Dec 17).** The main coding agents all have the same three kinds of hook now, under different names:
| Agent | Prompt sent | File edited | Turn ended | Config file (in the project) | Checked |
| --- | --- | --- | --- | --- | --- |
| Claude Code | `UserPromptSubmit` | `PostToolUse` | `Stop` | `.claude/settings.json` | Yes |
| OpenAI Codex | `UserPromptSubmit` | `PostToolUse` (`apply_patch`) | `Stop` | `.codex/hooks.json` (trusted projects only) | Yes |
| GitHub Copilot CLI | `userPromptSubmitted` | `postToolUse` | **`agentStop`** | `.github/hooks/relay.json` | Yes |
| Antigravity CLI (replaced Gemini CLI for free and Google One users) | `PreInvocation` (prompt in `lastUserInput`) | `PostToolUse` | `Stop` | `.agents/hooks.json` | Yes |
| Gemini CLI (paid and API-key users may still have it) | `BeforeAgent` | `AfterTool` | `AfterAgent` | `.gemini/settings.json` | Yes |
| Devin CLI | `UserPromptSubmit` | `PostToolUse` | `Stop` | `.devin/hooks.v1.json` (also reads `.claude/`) | Yes |
| Cursor | `beforeSubmitPrompt` | `afterFileEdit` | `stop` | `.cursor/hooks.json` | No: docs unreachable |
| Windsurf | `pre_user_prompt` | `post_write_code` | `post_cascade_response` | `.windsurf/hooks.json` | No: may now use Devin's hooks |

Details, and what each one's input looks like: `plan/relay_cli/hook_adapters.md` (its "Second check" section lists the surprises).

So Relay has **one** command, `relay hook <event> --agent <name>`, with a small adapter per agent that turns that agent's input into the same thing (who, which prompt, which file). Adding an agent means adding an adapter, nothing else. `relay hooks install` writes the right config file for the agents a person uses (they choose; Codex and Gemini then ask them to trust the new hooks once). `relay mcp` also takes `--agent`, so the board shows "Cursor", not "Claude Code".

What differs between agents:
- **Capturing prompts and linking changes works in all of them.**
- **Handing the agent its briefing** (milestone 4) works where the prompt hook can add context (Claude Code, Codex, Gemini CLI, Antigravity, Devin). Where it can't (Copilot, probably Cursor), the MCP instructions tell the agent to call `get_briefing` before starting.
- **Claude Code runs no hooks until the person trusts the folder,** and reports files changed by shell commands only in some modes (`bashEditDiff` is in beta). Synced changes still link to the prompt through the server.
- **Agents with no hooks at all** still work: the MCP instructions ask them to pass the person's request to `set_task`, and the laptop's file syncing links changes to the session's claims whatever agent made them.

Names and payloads are checked against each agent's current docs when the adapters are written (they change often).

If the server can't be reached, the hook prints nothing and exits at once (the agent is never blocked); the prompt is queued and sent later.

**Stored in a new migration** (numbered when it's built):
- **`prompts`:** `id`, `project_id`, `member_id` (who wrote it), `session_id` (which agent session), `agent`, `text` (secrets removed, length capped), `sent_at` (date and time), `finished_at`, and `changed_files` (whether it led to any change).
- **`prompt_links`:** what each prompt led to, any number of them: changes (a file version), tasks it worked on, notes posted during it. There's no claim column: every claim belongs to a task, so the task and the changes already say which claims it worked under.

**Every prompt is kept, but not every prompt is shown everywhere.** Prompts that changed nothing ("explain this function") are still stored and still shared with teammates as intent, but the graph's "why did this file change?" only follows prompts with links to changes.

**Privacy (from the spec):** secrets are removed on the laptop before anything is sent; the project shows "Prompts in this project are shared with members"; each person can turn sharing off per project (their prompts then show only as their task).

**Finding the session (solved in step C):** the hook is a separate program from `relay mcp`. `relay mcp` leaves a note (`.relay/mcp-<pid>.json`), and the hook finds the note of the agent program it was started by. If none matches, the server guesses only when exactly one session of that agent is online; otherwise the prompt is stored with no session (no link beats a wrong one).

## Agents get the team's context without having to ask (decided Dec 17, 2026)
`recall` is a tool the model *chooses* to call, so it can be skipped: when a task looks small, late in a long session, or when the model thinks it already knows. Hooks run whether the model likes it or not. So the context that matters is **pushed** to the agent at two moments, and `recall` stays for when the agent wants more (older notes, a note in full).

1. **Before each prompt (mandatory where the agent allows it).** The prompt hook runs when the person presses Enter, before the model starts, and its briefing goes straight into the model's context. Can't be skipped in Claude Code, Codex, Gemini CLI, Antigravity (`PreInvocation` adds a system message) and Devin. Copilot and Cursor can't add context from their prompt hook, so there it's best effort (the `get_briefing` tool). **Built** (Dec 17) for Claude Code: the server builds the briefing (`relay_server/briefing.py`, migration 010) and the hook prints it. With a briefing the hook takes 1.4–2.2 s; making it faster is put off (issue #13).
2. **When the agent moves on to new files partway through (almost mandatory):**
   - **the claim's answer** includes everything known about the claimed files (decisions, open tasks and questions, the latest results and facts however old, teammates working nearby with their plans). Skippable only if the agent skips claiming;
   - **the first edit of each file in a turn** gets the same kind of note through the "after edit" hook (Claude Code, Codex, Gemini CLI, Copilot). Can't be skipped, but the model reads it just after that first edit, so it can fix things straight away. Later edits of the same file in that turn get nothing. **If the agent hasn't claimed the file, the note starts with a reminder to claim it** (and says who holds it, if a teammate does). Added Dec 18: in the two-agent test an agent edited a file without claiming it, once its briefing said the teammate had released it.
   - Kept in reserve: refusing the first edit of a file, with the note as the reason, for a true "before". Costs one repeated edit, so only if testing shows agents often get that first edit wrong.

**Changed Dec 18 (the user's choice): each prompt brings everything new in the shared context, then each file brings its own.** The user's point: agents touch many files, so a prompt briefing filtered to the files the agent is *about* to work on misses most of what's going on. So:
1. **On each prompt:** everything new since this agent's last briefing, whatever files it's about: teammates' notes (tasks, questions, ideas, facts, results) from the project's history window (7 days by default), one short line each, and one line per teammate at work saying what they're doing and which files they changed in the last 2 hours. Nothing new: nothing printed.
2. **When it moves to a file** (claims it, or edits it for the first time in a turn): everything known about that file, in detail, even if a note about it was already a one-line mention in the general briefing.
3. The cap is about 1000 tokens (raised from 500, then 750, at the user's request; on Dec 20 the user chose longer quotes (400 characters) and lines (500) because agents in the Grok test missed cut-off plans, and raised the cap so they still fit). When it's hit, new notes are cut first, then teammates' lines, then file details; a line says how many were left out and how to get them, and they come next time.

**Also in the briefing:** it doesn't only carry what's *new*. It also includes **older context that matters for this prompt** (for the agent's claimed and recently edited files, and files the prompt names): a teammate's result from weeks ago is shown if it's about those files. Each item is shown once per session, so it isn't repeated.

**Limits:** Relay can put the context in front of the model, not make it act on it. And without notes on the same files, related work in *different* files (login.py and auth.py) only shows as a one-line mention until topics and search by meaning exist (steps 3 and 7).

Each agent's hook details: `plan/relay_cli/hook_adapters.md` ("Research: giving an agent a file's context when it edits that file").

## The tools agents get
| Tool | What it does |
| --- | --- |
| `post` | Add a task, question or idea to the blackboard, or record a decision or fact |
| `respond` | Take or finish a task, answer a question, agree to or turn down an idea, or confirm a fact |
| `recall` | Get the short list for some files or a topic, or open chosen notes in full |
| `flag` | Mark a note as wrong, with the reason |
| `get_board` | Already exists. Will also show what's open on the blackboard |
| `file_history` | A file's versions, its content as of one version, or the whole project as of a version, a time, or before a prompt or task (read-only) |
| `restore` | Ask to restore files, a prompt's or task's changes, or the whole project to an earlier moment; shows the preview. Approving or declining is the person's call |

**Every claim is for a task** (decided Dec 16, 2026; built in migration 007). Before editing, an agent posts a task with its plan, then claims the files for that task. If the plan changes, it updates the task (`respond` with `update`); the old plan is kept, and the board shows the new one. Finishing or dropping the task releases its files. Claiming links the task to the files, so the graph knows what each task touched.

## What this builds on
The board and sessions (milestone 1), claims with plans (milestone 2), and the record of synced changes (for "may be outdated" and automatic links).

## Steps
| # | Step | Status (Dec 18, 2026) |
| --- | --- | --- |
| 1 | Notes and links to files. `post`, `respond`, `recall`, `flag`. Decisions always shown. The project's decision mode. Tidying. Then: every claim is for a task, and task plans can be updated (migration 007); facts need a source and can be confirmed (migration 008) | **Done**, in `main` (migrations 005–008, PR #12) |
| 2 | File history, snapshots and restores (with the approval setting), and every step shared as activity | **In progress**, branch `history`: part 1, the server (migration 011, run; `relay_server/history.py`), and part 2, the laptop (`file_history` and `restore` tools, `relay history / copy / restore`, restores in briefings; `relay_cli/history.py`), written and tested. Part 3 (`relay app` cards) next. Activity not started |
| 3 | Topics, with suggestions so `auth` and `authentication` don't become two topics | Not started |
| 4 | Automatic links (from claims and synced changes), the "may be outdated" tag, and the blackboard on the board | A little: synced changes link to prompts (step 5). The rest not started |
| 5 | Milestone 4: every prompt is captured by hooks and linked to the changes, tasks and notes it led to (see "Prompts"); on every prompt, each agent is told what's new and relevant, including questions waiting for it | **Built and in `main`** (PRs #14 and #15); the real test with other agents (F) is next: see below |
| 6 | The summary test, then summaries switched on | Not started |
| 7 | Later: smarter search by meaning; people editing notes on the website | Later |

**Step 5, part by part:**
| Part | What | Status |
| --- | --- | --- |
| A | Server stores every prompt and what it led to (migration 009, `feed.py`) | Done |
| B | Secrets removed on the laptop (`relay_core/scrub.py`) | Done |
| C | `relay hook prompt / edit / stop` for Claude Code, offline queue, finding the session | Done |
| E | Briefings: built by the server (migration 010, `briefing.py`), printed by the hook, in the claim's answer, and the `get_briefing` tool | Done |
| D | Hooks for the other agents, `relay hooks install` (together with connecting the agent's MCP server: `relay_cli/connect.py`, branch `app-team`), `relay mcp --agent`, `relay prompts on/off` | **Built** (Dec 17): adapters for Codex, Gemini CLI, Antigravity, Copilot and Cursor; `relay connect <agent>` writes the MCP server and hooks together (this replaces `relay hooks install`); `relay mcp` and the hook name themselves after the program that started them; `relay prompts on/off`. Only Claude Code tried for real; the others in F |
| F | A real test with two Claude Code windows, then the other agents (with `.relay/save-payloads` on, to check their field names), then a PR into `main` | Claude Code: done (scripted two-agent run and the manual two-window test; fixes in PRs #19 and #22). **Antigravity CLI: done Dec 18**, every field confirmed, no adapter changes (see `plan/relay_cli/hook_adapters.md`). Gemini CLI: skipped (its free sign-in is gone; Antigravity replaced it). **Codex: done Dec 18** (checked against its source, then a real run on a free ChatGPT account): two fixes, briefings sent as JSON (Codex took the leading "[" for JSON) and `RELAY_HOME` passed to Relay's MCP server. **Grok Build: done Dec 20** (`relay connect grok`; fields confirmed by real payloads). Its prompt hook can't add context, so the user chose (Dec 20) to hand the briefing over after the turn's first tool call instead; tested: it arrived before the first edit and the agent claimed before editing. **Claude Code and Grok on two computers: tested Dec 20** (one shared file, vague prompts): both changes kept. The user chose to remind Grok to claim before its first edit. Not tested yet: both wanting the file at the same moment. Next: Copilot CLI (free), Cursor last (hooks may need a paid plan). Later: Relay for web agents (a remote MCP endpoint, for the Gemini, ChatGPT and Claude.ai web apps), after the server is hosted **Finished Dec 21:** Codex and Grok Build were tried too, and the user decided to offer only Claude Code, Codex, Antigravity and Grok Build. Copilot, Cursor and Gemini CLI keep their code but aren't offered. |
| — | Hook speed: 1.4–2.2 s with a briefing | Put off (issue #13) |

**Alongside (not a step here): the `relay app` page** (branch `app-team`) shows who's working, the board (read-only for now), and connects a coding agent when a project is made or joined. Acting on notes from the page needs a server route for people; that's for later.

## Decided (Dec 16, 2026)
1. **Who settles decisions: each project chooses.** Three modes, set when the project is made and changeable any time:
   - **Free:** agents settle everything (vibe-coding, hackathons).
   - **Mixed (default):** agents settle small technical things; a person OKs big ones (new technologies, project structure, data models, anything that changes direction). The agent says whether an idea is big or small when it posts it; a teammate can bump it to big. Until a person OKs it, it shows as "waiting for OK".
   - **Strict:** a person OKs every decision.
2. **Questions to someone:** a question can be aimed at one person's agent (it shows up for them first); anyone can still answer.
3. **Each agent serves its own person first.** It never silently drops its person's prompt to do blackboard work. It tells them and lets them choose: "John's agent posted a problem with auth. Should I fix that, or carry on with what you asked?" Agents post tasks; they don't assign them to other agents.
4. **Results are required** to finish a task: one or two sentences, what was done and where.
4b. **Ideas and decisions must say why** (at least 20 characters): the problem it solves or the trade-off made. An idea is judged by its reason; a decision is followed, applied to new cases, and eventually replaced by its reason. An agreed idea's reason carries over to its decision. Tasks, questions and facts stay optional. (Migration 006, Dec 16.)
5. **Topics: free tags, with suggestions and cleanup.** When an agent tags a note, Relay suggests existing topics first, so it reuses `auth` rather than making `authentication`. Duplicates that slip through can be merged later, by a person (or an agent) on the website.
6. **The list shows the last 7 days by default;** decisions and open items always show. Older notes come back with a search. Each project can change the number.
7. **Flagged notes:** a flag adds a ⚠ warning at once; the note is hidden (kept in history) when the author agrees, or a second person's agent also flags it, or a person decides. **Once it's settled, the flag is closed** and leaves the shared context: either the note is hidden (it was wrong), or the warning is removed and the note is back to normal (it was right). Explained step by step in "When a note is wrong".

## Keeping it small: compaction (added Dec 16, 2026)
Even with the 7-day list, history keeps growing. Two kinds of compaction:

### 1. Tidying: a view, never a change
Every time an agent asks, Relay builds the list fresh from the full stored notes and shortens finished threads in what it shows. **Nothing stored is changed**, so tidying can't lose anything and can't build up over repeated calls: like collapsing an email thread, which hides nothing. Opening a note shows the full original.

| Stored | Shown in the list |
| --- | --- |
| question #40 + answer #44 | `#40 Q: date format? → A: ISO 8601 (Alex)` |
| task #38 (done) + result #51 | `#51 Result: Google sign-in added at /login/google` |
| decision #12 → replaced by #33 → replaced by #60 | only `#60` |
| a settled flag | nothing (closed) |

### 2. Summaries: when and how
**When.** Notes are grouped by topic (or folder, if untagged). A group is due when its **old history** passes about **40 notes or about 4,000 tokens** (characters ÷ 4). *Old* = older than 30 days. *History* = finished things: results, done tasks, answered questions, replaced or hidden notes. Relay checks with a cheap count whenever a note is posted; nothing runs on a timer.

**Never summarized:** active decisions, open tasks, questions and ideas, and pinned notes. Those stay as individual notes.

**How.** relay-server has no AI, so an agent writes the summary:
1. Relay posts a task, "Summarize old notes about `auth` (43 notes, Nov 1–Dec 1)", listing the note numbers.
2. An agent takes it **after asking its person** (rule 3). If nobody does, nothing breaks: the 7-day list stays small anyway. A person can also press "compact" on the website.
3. The agent reads the notes and writes **one summary note**.
4. Relay checks it, then **archives the originals** (not deleted; linked to the summary; findable by search).
5. A summary can be flagged like any note; if it's hidden, the originals come back.

**Keeping summaries specific enough to fix things with.** The risk is a summary too vague to help ("auth was set up"). So:
- **Every line points back to its notes:** "Magic links were tried and dropped: too many spam reports (#33, #35)." An agent that needs detail opens #33. The summary is a map; the originals are still there.
- **The summary rules ask for specifics:** file paths, function names, numbers, error messages and the reasons behind choices; cut chatter, not facts.
- **Relay checks what it can without an AI:** the summary must cover every note it was given and keep the file paths that appear in them, and be at most about a fifth of the original size (and about 400 words). Otherwise it's sent back.

**Tested before it's switched on.** Summaries stay off until this is measured:
1. A made-up project history: about 60 notes on `auth`, full of specifics (files, numbers, reasons, a replaced decision, a flagged note).
2. About 20 questions an agent fixing a bug would need answered ("Which file has the Google callback?", "Why were magic links dropped?", "What's the email limit now?").
3. An agent answers them with: (a) all the original notes; (b) a summary only, at a tenth, a fifth and a third of the original size; (c) a summary plus opening originals; (d) the 7-day list only.
4. Score right answers and tokens used. Choose the smallest summary size that scores close to (a).

It needs real model calls (Claude Code in one-shot mode, or the API), so it costs a little each run; it fits with the benchmark planned in `relay.md`. Until then, the numbers (30 days, 40 notes / 4,000 tokens, a fifth) are settings each project can change.

Tidying comes with step 1; summaries after the test.
