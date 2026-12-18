# history.py

**Status:** Server side written and tested (Dec 17, 2026; `tests/test_history.py`, migration 011). Laptop side written and tested (Dec 18, 2026; `plan/relay_cli/history.md`, `tests/test_history_laptop.py`): the `file_history` and `restore` tools, `relay history / copy / restore`, and restores in briefings. The `relay app` cards come next. Plan: plan/shared_context.md, "File history, snapshots and restores". Git export (turning history into git commits) is still for later.

## What it is
Looking back at the project, and putting things back as they were, without ever losing anything.

Relay already keeps everything: `changes` lists every change ever synced, `blobs` every version's content, and neither is ever changed or deleted. So a snapshot of the whole project exists for every moment, with no extra copies.

## Moments
Every route that looks back takes one moment:
| Moment | Means |
| --- | --- |
| `version=120` | the project as of version 120 |
| `time=2026-12-16T15:00:00Z` | as of that time (the server's clock) |
| `before_prompt=52` | just before prompt #52 arrived |
| `before_task=14` | just before task #14 was posted |

No checkpoints: every change is kept, and these name a moment better than a label typed by hand (decided Dec 17).

## Looking back: only reading, no approval
| Route | What |
| --- | --- |
| `GET /projects/{id}/history?path=` | a file's versions, newest first: who, when, the change summary, and the prompt it came from |
| `GET /projects/{id}/snapshot?<moment>` | every file as it was then (path, content hash, size, who); `&path=` for one file. Content: `GET /blobs/{hash}` |

## Restoring
| Route | What |
| --- | --- |
| `POST /projects/{id}/restores` | ask for a restore (or `preview_only`: see what it would do, store nothing) |
| `GET /projects/{id}/restores[?waiting=true]` | restores, waiting ones first |
| `GET /projects/{id}/restores/{number}` | one restore |
| `POST /projects/{id}/restores/{number}/answer` | a person's decision: approve, or decline with a reason |
| `POST /projects/{id}/restores/{number}/cancel` | the asker (or the owner) calls it off |

**Four sizes:** some files (to a moment), a prompt's changes, a task's changes, or the whole project (to a moment). A prompt or task puts each file back to just before its first change to that file.

**What it does to each file:**
| Action | When |
| --- | --- |
| `restore` | put back the content it had then, or delete it if it didn't exist then |
| `keep_new` | made since that moment: **kept by default** (`delete_new` deletes them) |
| `skip_claimed` | another person's agent holds it: left alone |
| `skip_conflict` | it has an open conflict: left alone |

Files already as they were then aren't listed.

**Who must approve:** nobody, if it only undoes the asker's own work. Otherwise the project's `restore_approval`: `everyone` (every other member), `affected` (whose work it undoes), or `owner` (a project with no owner uses everyone). Any one decline ends it, with a reason. The owner can approve for everyone still waiting.

**Applying:** once everyone needed has approved, under the project's row lock (the same one syncing takes). If any file changed since the request, or is now held or in conflict, the restore is **cancelled**, because nobody approved undoing work they never saw. Otherwise the old content is published as **new versions** through `sync.accept`, so laptops get it like any change (unsaved edits are merged or paused, never overwritten) and history isn't rewritten.

**Locks:** `relay-restores:<project>` (an advisory lock) for numbers and answers, then the project's row lock to apply.

## Not here (on purpose)
Copying an old version's content into the project folder by hand is a normal edit, synced with no approval (the accepted gap). It shows in history and can be undone.
