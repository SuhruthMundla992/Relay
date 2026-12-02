# test_conflicts.py

**Status:** MVP. Written. The database cases run with `pytest --db`.

## Cases covered
- Every choice: mine (also when it's a delete), theirs, combined.
- A laptop can ask what was decided. The file syncs again afterwards.
- Deciding twice, or both people at once: the first choice stands.
- A third member, or another project, can't decide. Damaged content is refused.
- A failed announcement keeps the decision.
- The HTTP routes.

## Not written yet
Reopening, advice, briefings and grouped notifications.
