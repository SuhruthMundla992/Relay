# Shared context: the plan

**Status:** Draft (Dec 16, 2026). Nothing built yet. This is milestone 3. It replaces the older plan in `relay_server/context_bank.md`.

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

## File history and reverts (added Dec 16, 2026)
Relay keeps every past version of every file (each sync adds a version; nothing is overwritten). People and agents work **one file at a time**: no whole-project snapshots.

**Looking back: anyone, no approval.** Reading history changes nothing, so it's free:
- "the history of `app.py`": every version, who changed it, when, and the change summary;
- "`app.py` as of version 18": that old content, to read, compare, or copy a piece back by hand.

**Reverting: it changes everyone's copy, so it's approved first.**
1. The agent asks **its own person** first ("Revert `app.py` to version 18, from before Sam's change?").
2. It requests the revert. Nothing changes yet. **Everyone is notified**: "Alex wants to revert `app.py` to version 18. This would undo Sam's change from 2 h ago."
3. People approve or decline: from their agent, a card on the `relay app` page, or the terminal.
4. Once approved, the old content is published as a **new version** (history isn't erased), everyone's copy updates through normal syncing, and **everyone is notified again**: "`app.py` was reverted to version 18 (approved by Sam)."
5. If the file changes while the request waits, the request is cancelled and has to be made again, so nobody approves undoing work they never saw.

**Who approves is a project setting** (like the decision mode), set with `relay settings`:
| Setting | Who must approve |
| --- | --- |
| **everyone** (default) | every other member; any one of them can decline |
| **affected** | only the people whose work would be undone |
| **owner** | the project owner alone |

With **everyone**, the project owner can approve on behalf of someone who's away (the notification says so), so one absent person can't block a revert forever.

**Reverting your own last change** needs no approval, but everyone is still notified, and it's recorded in the shared notes so every agent knows.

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

**Not just Claude Code (added Dec 16, 2026).** The main coding agents all have the same three kinds of hook now, under different names:
| Agent | Prompt sent | File edited | Turn ended | Config file (in the project) |
| --- | --- | --- | --- | --- |
| Claude Code | `UserPromptSubmit` | `PostToolUse` | `Stop` | `.claude/settings.json` |
| OpenAI Codex | `UserPromptSubmit` | `PostToolUse` | `Stop` | `.codex/hooks.json` |
| Cursor | `beforeSubmitPrompt` | `afterFileEdit` | `stop` | `.cursor/hooks.json` |
| Gemini CLI | `BeforeAgent` | `AfterTool` | `AfterAgent` | `.gemini/settings.json` |
| GitHub Copilot (CLI and cloud agent) | `userPromptSubmitted` | `postToolUse` | `sessionEnd` | `.github/hooks/relay.json` |
| Windsurf | `pre_user_prompt` | `post_write_code` | `post_cascade_response` | `.windsurf/hooks.json` |

So Relay has **one** command, `relay hook <event> --agent <name>`, with a small adapter per agent that turns that agent's input into the same thing (who, which prompt, which file). Adding an agent means adding an adapter, nothing else. `relay hooks install` writes the right config file for the agents a person uses (they choose; Codex and Gemini then ask them to trust the new hooks once). `relay mcp` also takes `--agent`, so the board shows "Cursor", not "Claude Code".

What differs between agents:
- **Capturing prompts and linking changes works in all of them.**
- **Handing the agent its briefing** (milestone 4) works where the prompt hook can add context (Claude Code, Codex, Gemini). Where it can't, the MCP instructions tell the agent to call `get_briefing` before starting.
- **Agents with no hooks at all** still work: the MCP instructions ask them to pass the person's request to `set_task`, and the laptop's file syncing links changes to the session's claims whatever agent made them.

Names and payloads are checked against each agent's current docs when the adapters are written (they change often).

If the server can't be reached, the hook prints nothing and exits at once (the agent is never blocked); the prompt is queued and sent later.

**Stored in a new migration** (numbered when it's built):
- **`prompts`:** `id`, `project_id`, `member_id` (who wrote it), `session_id` (which agent session), `agent`, `text` (secrets removed, length capped), `sent_at` (date and time), `finished_at`, and `changed_files` (whether it led to any change).
- **`prompt_links`:** what each prompt led to, any number of them: changes (a file version), tasks it worked on, notes posted during it. There's no claim column: every claim belongs to a task, so the task and the changes already say which claims it worked under.

**Every prompt is kept, but not every prompt is shown everywhere.** Prompts that changed nothing ("explain this function") are still stored and still shared with teammates as intent, but the graph's "why did this file change?" only follows prompts with links to changes.

**Privacy (from the spec):** secrets are removed on the laptop before anything is sent; the project shows "Prompts in this project are shared with members"; each person can turn sharing off per project (their prompts then show only as their task).

**Still to check before building:** the hook runs as a separate program from `relay mcp`, so it must find which Relay session it belongs to (from what Claude Code passes to hooks).

## Agents get the team's context without having to ask (decided Dec 17, 2026)
`recall` is a tool the model *chooses* to call, so it can be skipped: when a task looks small, late in a long session, or when the model thinks it already knows. Hooks run whether the model likes it or not. So the context that matters is **pushed** to the agent at two moments, and `recall` stays for when the agent wants more (older notes, a note in full).

1. **Before each prompt (mandatory where the agent allows it).** The prompt hook runs when the person presses Enter, before the model starts, and its briefing goes straight into the model's context. Can't be skipped in Claude Code, Codex and Gemini CLI. Antigravity CLI: not checked yet. Copilot and Cursor can't add context from their prompt hook, so there it's best effort (the `get_briefing` tool).
2. **When the agent moves on to new files partway through (almost mandatory):**
   - **the claim's answer** includes everything known about the claimed files (decisions, open tasks and questions, the latest results and facts however old, teammates working nearby with their plans). Skippable only if the agent skips claiming;
   - **the first edit of each file in a turn** gets the same kind of note through the "after edit" hook (Claude Code, Codex, Gemini CLI, Copilot). Can't be skipped, but the model reads it just after that first edit, so it can fix things straight away. Later edits of the same file in that turn get nothing.
   - Kept in reserve: refusing the first edit of a file, with the note as the reason, for a true "before". Costs one repeated edit, so only if testing shows agents often get that first edit wrong.

**Change to the briefing:** it doesn't only carry what's *new*. It also includes **older context that matters for this prompt** (for the agent's claimed and recently edited files, and files the prompt names): a teammate's result from weeks ago is shown if it's about those files. Each item is shown once per session, so it isn't repeated.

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
| `file_history` | A file's versions, or its content as of one version (read-only) |
| `revert` | Ask to revert a file to an earlier version; approve or decline someone's request |

**Every claim is for a task** (decided Dec 16, 2026; built in migration 007). Before editing, an agent posts a task with its plan, then claims the files for that task. If the plan changes, it updates the task (`respond` with `update`); the old plan is kept, and the board shows the new one. Finishing or dropping the task releases its files. Claiming links the task to the files, so the graph knows what each task touched.

## What this builds on
The board and sessions (milestone 1), claims with plans (milestone 2), and the record of synced changes (for "may be outdated" and automatic links).

## Steps
1. Notes and links to files. `post`, `respond`, `recall`, `flag`. Decisions always shown. The project's decision mode. Tidying. Then: every claim is for a task, and task plans can be updated (migration 007, built); facts need a source and can be confirmed (migration 008, built).
2. File history and reverts (with the revert setting), and every step shared as activity.
3. Topics, with suggestions so `auth` and `authentication` don't become two topics.
4. Automatic links (from claims and synced changes), the "may be outdated" tag, and the blackboard on the board.
5. Milestone 4: every prompt is captured by hooks and linked to the changes, tasks and notes it led to (see "Prompts"); on every prompt, each agent is told what's new and relevant, including questions waiting for it.
6. The summary test, then summaries switched on.
7. Later: smarter search by meaning; people editing notes on the website.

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
