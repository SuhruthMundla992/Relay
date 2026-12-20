# people.py

**Status:** Written Dec 20, 2026. Tested in `tests/test_people.py` (server) and `tests/test_login.py` (terminal and app). Needs migration 013.

## What it is
Who is in a project, and the owner's controls. Every route uses a laptop's key for the project, like every project route, so the outsider test covers them. Owner-only actions are checked here.

| Route | Who | What it does |
| --- | --- | --- |
| `GET /projects/{id}/people` | Any member | Everyone still in it. You see your own laptops; the owner sees everyone's, and their emails |
| `DELETE /projects/{id}/people/{member_id}` | Owner | Removes someone (not the owner) |
| `DELETE /projects/{id}/laptops/{device_id}` | That laptop's person, or the owner | Revokes one laptop. Someone else's laptop answers 404 to anyone but the owner, so it isn't given away |
| `POST /projects/{id}/leave` | Any member but the owner | Leaves. The owner deletes the project instead |
| `POST /projects/{id}/delete` | Owner | Deletes the project and everything in it. The body must have the project's code, typed to confirm |

## What removing (or leaving) does
1. The member row stays, marked `removed_at`, so their past work keeps their name.
2. Their laptops' keys are deleted: every request answers 401, "join again".
3. Their agents' sessions end, and their claims are released.
4. Their waiting restore requests are cancelled.
5. Their live connections close at once (`Hub.shut_out`, close code 4401).
6. They drop out of the member list, the people asked to approve restores, and the names notes can be addressed to.

To come back they ask again, and the owner decides. An old "yes" never lets them back in. Let back in, they're the same member.

## Laptops
Each laptop sends its computer's name with the live connection (`X-Relay-Laptop`). The hub stores it with the time it connected (`devices.name`, `devices.last_seen`), so people can tell their laptops apart.
