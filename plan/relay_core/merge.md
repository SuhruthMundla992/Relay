# merge.py

**Status:** MVP. First version written and tested (`tests/test_merge.py`, 18 cases). Binary, new and deleted files still to do.

## What it is
The **three-way merge** engine: the function that combines your edits with teammates' edits without losing either. It is the core idea of Relay.

## The idea
A three-way merge looks at three versions of a file:
- **Base:** the version your copy started from (the last time you synced).
- **Mine:** your copy now.
- **Theirs:** the main version on the server now.

It works out which lines changed from Base to Mine (your edits) and from Base to Theirs (everyone else's). If those edits touch different lines, it keeps both: a **clean merge**. If they touch the same lines in different ways, it can't choose: that's a **conflict**, which a person or agent has to resolve.

Why not just keep the newest file? Agents read a file, think for 30 seconds, then write the whole file. If someone else changed it during those 30 seconds, a plain overwrite (**last-write-wins**) would delete their work.

## What will go in it
- `merge(base, mine, theirs) -> MergeResult`, where `MergeResult` holds the merged text, whether it was clean, and the conflicting regions if not.
- The easy cases first: mine == base (take theirs), theirs == base (take mine), mine == theirs (take either).
- Later: **binary files** (non-text files like images, which can't be merged line by line, so one side wins), and files that exist on only one side (new or deleted).

## Libraries
- `difflib` (built into Python): computes a **diff**, the list of lines that changed between two versions. Good for understanding the idea by hand.
- `merge3` (a package): a ready-made three-way merge on lists of lines. The plan says to write one by hand with difflib first to learn it, then switch to merge3.

## Talks to
It's a pure function. Used by `relay_server/sync.py` (merging a published change into the main version) and `relay_cli/sync_engine.py` (merging an incoming change into your folder). It's the same function in both directions.

## How it works (the code, step by step)
1. **Normalize** `
` to `
` on all three inputs.
2. **Shortcuts:** mine == theirs or theirs == base → mine; mine == base → theirs. No diffing at all.
3. **Split into lines,** keeping each line's `
`.
4. **Diff each side against base** with `difflib.SequenceMatcher`. Each non-`equal` opcode becomes a **hunk** (a block of changed lines): which base lines it replaced, and with what.
5. **Group** the hunks from both sides that overlap or touch, sorted by base position.
6. For each group, work out *mine's version* and *theirs' version* of that region of base:
   - they're equal, or theirs left it alone → take mine
   - mine left it alone → take theirs
   - otherwise → **conflict**
7. Copy untouched base lines between groups, and join.

## Decisions (and why)
| Question | Decision | Why |
| --- | --- | --- |
| Return markers or regions on conflict? | **Both.** `text` has diff3-style markers (`<<<<<<< mine`, `\|\|\|\|\|\|\| base`, `=======`, `>>>>>>> theirs`); `conflicts` lists each region. | Markers let an agent fix the file directly; the region list lets code (the server, the dashboard) handle it without parsing. The **base** section shows what both sides started from, which helps an agent see each side's intent. |
| Both sides add lines at the same spot? | **Conflict**, unless they added the same lines. | The merge can't know which goes first. Two agents appending different functions to the end of one file hits this. Claims should prevent it; if it's common in the benchmark, revisit (e.g. auto-resolve "both only inserted" as mine-then-theirs). |
| Edits on neighbouring lines? | **Conflict** (same as git). | Touching edits often depend on each other, such as a function signature and its first line. Being lenient would cause silent bad merges. |
| Line endings | Normalize to `
`; output is always `
`. | Merge stays pure. The **daemon** converts back to the user's line endings when it writes the file. The server stores `
`. |
| Missing final newline | No special case. | Lines keep their `
`, so `"b"` vs `"b
"` is just a normal line change. |
| Why split on `
` instead of `str.splitlines()`? | Custom `_lines()`. | `splitlines()` also splits on form feeds and other rare characters, which would change the file on rejoin. |
| `autojunk=False` | Always. | difflib's default ignores very common lines (like blank lines) in files over 200 lines, which gives strange diffs for code. |
| Where do `MergeResult` and `Conflict` live? | Plain dataclasses in `merge.py`. | Keeps `merge()` dependency-free. `schemas.ChangeResult` (the network shape) wraps it. |

## Callers must know
- **Never publish marker text as if it were clean.** If `result.clean` is false, the server returns a conflict (`ChangeResult`); it doesn't store the markers as the main version.
- The diff isn't always the *minimal* diff (difflib's trade-off). That's fine for the MVP; the `merge3` package (patience diff) is the planned comparison.

## Still to do
- Binary files: no line merge; one side wins.
- A file new on one side, or deleted on one side while edited on the other. Decide in `sync_engine` and `sync.py`, not here.
- Compare results against `merge3` on the same tests.

## The cap on slow merges
The merge first skips the lines that match at the start and end. If what's left has over 10,000 lines, or over 1,000,000 pairs of identical lines, it counts as **one big edit** instead of being searched. No edit is lost, but two people's edits there are more likely to conflict. Normal code stays well under the cap.
