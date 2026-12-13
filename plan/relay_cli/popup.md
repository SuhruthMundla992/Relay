# popup.py

**Status:** Written and tested (`tests/test_popup.py`).

## What it is
A pop-up in the corner of the screen for the few things that need the person: a conflict, someone asking to join, an owner's answer. `relay up` and the Relay page both use it. Everything else stays in the activity log.

## How
| Computer | Uses |
| --- | --- |
| Windows | A normal Windows notification, built by PowerShell (already installed). "Open Relay" and clicking it open the page |
| Mac | Notification Center, through `osascript` |
| Linux | `notify-send`, if it's installed; otherwise nothing |

- **Never breaks syncing:** it starts the pop-up without waiting, and any failure is only logged.
- **Text can't become a command:** the title and text travel in environment variables (Windows) or arguments (Mac, Linux), never inside the script, and are escaped for the notification's XML.
- `RELAY_NO_POPUPS=1` turns it off. The tests set it.

## Who calls it
`ws_client.py` on a `ConflictOpened` event (through `run_folder(alert=...)`), and `local_app.py` for join requests and answers.
