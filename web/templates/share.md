# share.html

**Status:** MVP.

## What it is
The share dialog, as a **fragment** (a piece of HTML, not a whole page) that HTMX loads into a **modal** (a pop-up box over the page).

## Contents
- An email box and a role picker (Editor; Viewer later), plus an Invite button.
- The people who have access, with their role and status (pending or accepted), and Remove buttons for the owner.
- Create, copy or turn off a share link.

Each button sends an HTMX request to `relay_server/sharing.py`, which replies with the updated list, so the dialog refreshes without reloading the page.
