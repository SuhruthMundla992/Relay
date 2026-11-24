# bench/

## What this folder is
The **benchmark**: a repeatable experiment that recreates the hackathon problem and measures whether Relay solves it. It's the evidence behind the resume bullet.

## The experiment
Three agents build the same small app (described in `spec.md`) in 30 minutes, under different conditions:

| Condition | MVP? |
| --- | --- |
| (a) Three separate copies, merged by hand at the end | Yes |
| (b) Git branches | Later |
| (c) Relay live mode, no context bank | Later |
| (d) Full Relay, live mode | Yes |
| (e) Full Relay, review mode | Later |
| (f) Full Relay, live mode, prompt feed off | Later |

## What gets measured
- Is there a working app at minute 30?
- Features finished.
- Time lost to setup and merging.
- Duplicate work (two agents building the same thing).
- Broken-build minutes (time the app wouldn't run).
- **Total tokens used** across all agents. This checks that sharing prompts and briefings costs less than the duplicate work it prevents.
- **Agent confusion:** how often an agent did a teammate's task by mistake, after reading it in a briefing.

Comparing (d) with (f) shows whether the prompt feed helps or just crowds the agents' context. If (f) does better, tune the briefing rules in `relay_server/feed.md` (framing, length, relevance) and run it again.

## Files
| File | Purpose |
| --- | --- |
| `spec.md` | The app the agents build |
| `run.py` | Sets up and runs one condition, then records results. See `run.md`. |
