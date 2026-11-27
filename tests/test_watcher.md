# test_watcher.py

**Status:** MVP. Written; all 30 pass.

Most tests hand watchdog's own event objects (`FileModifiedEvent`, `FileMovedEvent`, ...) straight to `notice_event()` and move a `FakeClock` by hand, so they run instantly and the same on every OS. One test uses the real watchdog.

## Cases covered
**Settling**
- One save that fires several events gives one report.
- Nothing is reported before the path has been quiet for 200 ms.
- A file whose events never stop is looked at after `MAX_WAIT` anyway.
- The editor temp-file dance (write `app.py.tmp`, move it onto `app.py`) gives one report, for `app.py`.
- Events that don't change content (opened, closed without writing) are skipped.

**What gets reported**
- Ignored paths (`node_modules/`, `*.log`, `.relay/`, `.git/`) and paths outside the project are never reported.
- Subfolder paths use `/`, on Windows too.
- Each report carries the decision: TEXT, BINARY, SECRET.
- TOO_BIG is reported with no hash and no data (never read).

**The loop guard**
- Our own write is skipped.
- Your edit right after our write is reported (the hash differs).

**Deletes and renames**
- Deleting a synced file gives `Gone`; a file that came and went gives nothing; our own delete is skipped.
- A rename gives `Changed(new)` + `Gone(old)`.
- A deleted or moved-away folder gives `Gone` for every synced file that was inside it (and not for `srcfile.py` next to `src/`).
- A new folder full of files reports each one, skipping ignored subfolders. An ignored folder appearing isn't even walked.

**Odd situations**
- A locked file is tried again; one locked forever is given up on.
- A bug in the code receiving reports doesn't stop the other reports.
- Lost OS events: everything is re-checked, including files deleted meanwhile.
- Editing `.relayignore` applies the new rules: newly ignored files stop, newly un-ignored files are picked up.

**Startup snapshot**
- Lists synced-worthy files with hashes, skipping ignored ones; TOO_BIG has no hash.
- Feeds `base_tracker.scan` correctly (changed and deleted found).

**Real watchdog**
- Writing a real file while the watcher runs gives one report with the right content.
