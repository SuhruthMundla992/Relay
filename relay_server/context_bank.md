# context_bank.py

**Status:** MVP (simple record and recall). Embedding search later.

## What it is
The project's shared memory. Agents write short notes about what they're doing and what they've decided, and read the relevant notes before editing.

## Why
Claims stop agents editing the same code. The context bank stops them making **contradicting decisions** in different code (one agent picks SQLite while another sets up Postgres), and stops duplicate work.

## One entry
- **who:** person and agent
- **kind:** `task`, `plan`, `decision` or `outcome`
- **summary:** 3 to 5 sentences. Summaries, not raw reasoning, which is long and noisy.
- **targets:** the files (later, symbols) it's about

## What will go in it
- `record(kind, summary, targets)`
- `recall(targets)`: entries whose targets overlap what the agent is about to touch, plus every project-wide `decision`, trimmed to fit a **token budget** (a cap on how much text comes back; AI models read text as **tokens**, word-pieces, and have limited room).

## Relationship to the shared prompt feed
The context bank holds what agents *chose* to record (plans, decisions, outcomes), and it's kept forever so a teammate who joins next week can catch up. The prompt feed (`feed.py`) holds what people *asked* their agents, captured automatically. Each agent's briefing pulls from both.

## Later
**Embedding search** with **pgvector**. An embedding turns text into a list of numbers so that similar meanings end up close together; pgvector lets Postgres search by that closeness. Then recall can find "auth decisions" even when the targets don't match.

## Think about before coding
- When the budget is tight, what gets cut first? The oldest entries? Everything that isn't a decision?
