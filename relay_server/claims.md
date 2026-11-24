# claims.py

**Status:** MVP (file-level claims). Symbol and folder claims later.

## What it is
A **claim** says "my agent is working on this file; please don't edit it." Writing is exclusive; anyone can still read.

## Leases, not locks
A **lock** lasts until it's explicitly released, so a crashed laptop could hold one forever. A **lease** is a lock with an expiry: each claim lasts 5 minutes (its **TTL**, time to live) and is renewed automatically by the session's heartbeat. Close your laptop and your claims free themselves within 5 minutes.

## Why it needs a transaction
Two agents ask for `app.py` at the same instant. Without care, both check "is it free?", both see yes, and both insert a claim: a **race condition** (a bug where the result depends on timing). Doing the check and the insert inside one database **transaction** (all steps happen together, nothing slips in between), with the right locking, means exactly one wins.

## Pseudocode from relay.md (write your own version first)
```
claim(session, targets):
  in one transaction:
    for each target:
      find active claims that overlap
      if owned by another session: add to conflicts
    if conflicts: return DENIED + who holds them + their intent
    insert claims with expires_at = now + 5 min
    return GRANTED
  broadcast "claims changed"
```

## What will go in it
- `claim`, `release`, `renew` (called by the heartbeat), and a background job that clears expired claims.
- DENIED replies that say who holds the claim and why, so the agent can pick other work or coordinate.

## The "project structure" claim
A special project-wide claim, `project:structure`. The first agent to start laying out folders, frameworks or the app skeleton claims it and records a `plan` in the context bank. Other agents that try to set up structure are DENIED, read the plan (it shows up in their briefing from `feed.py`), and build on it. It's released once the plan is recorded.

This handles two people prompting "set up the project" in the same second, when both briefings would otherwise show an empty project. The transaction guarantees only one wins.

## Backstop
Claims are a courtesy, not enforced on the files themselves. An agent that ignores them can still edit, and the merge engine in sync.py still protects against overwrites.

## Think about before coding
- Postgres's default **isolation level** ("read committed": the rule for how much one transaction sees of another's unfinished work) does not on its own stop two transactions inserting at once. Options: a **unique constraint** (the database refuses a second row with the same value), `SELECT ... FOR UPDATE`, or an **advisory lock** (a named lock Postgres holds for you). Which fits? Test it with 50 simultaneous claims.
