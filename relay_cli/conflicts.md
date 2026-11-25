# conflicts.py

**Status:** MVP (Day 12). Holding files comes first, in `sync_engine.py` (Days 6–7).

## What it is
The daemon's side of **conflicts**: it shows you the notification, runs the agent's advice when you ask for it, and sends your choice to the server. Full design: `relay.md`, Component 4b.

## What will go in it
- **Notify, grouped.** When conflicts arrive, wait a few seconds for others, then show **one** desktop notification for all of them: "2 conflicts: app.py → login(), routes.py → create_todo()". Buttons: **Keep mine**, **Use theirs**, **Agent's advice**. If the OS can't show buttons, clicking the notification opens the conflict on the dashboard.
- **Agent's advice, only on click.** Build a small package: the conflicting lines plus about 20 lines around them, the original, both versions, and both people's recent prompts from the feed. Run the person's own agent once in one-shot mode (Claude Code: `claude -p "<package>"`) and ask for a combined version plus a one-line reason. Send it to the server so both people see it.
- **Label every option.** Syntax-check mine, theirs and the advice (`py_compile` for Python) and show ✓ runs / ✗ broken next to each.
- **Send the choice** to the server, then let `sync_engine.py` write the chosen version and un-hold the file.
- **When someone else decides,** show a short notification: "Sam chose the agent's version of login()". Live mode: already applied, with a **Reopen** button. Review mode: it's in Incoming.

## Words used
- **Desktop notification:** the small popup your operating system shows in the corner of the screen (like Slack or Cursor messages).
- **One-shot mode:** running an agent for a single question and answer from the command line, with no chat window. It uses the person's own agent subscription.

## Libraries
`desktop-notifier` (a Python package for notifications with buttons on Windows, macOS and Linux) is a good candidate. Check its button support on each OS before relying on it.

## Talks to
`ws_client.py` (conflict events), `sync_engine.py` (held files), `api_client.py` (advice and choice), `relay_core/scrub.py` (scrub the advice package before it leaves the laptop).

## Think about before coding
- The person has no agent with a one-shot mode (e.g. some editors). Hide the advice button, or let the next agent session answer it through the briefing.
- Advice takes 10–30 seconds. What does the notification show meanwhile?
- Keeping tokens low: never send whole files, only the region and its surroundings.
