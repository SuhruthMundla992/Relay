# merge.py

**Status:** MVP. The first thing to build (Week 1, Days 1–2), tested properly in Days 6–7.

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

## Think about before coding (pseudocode first)
1. What do you return on a conflict: **conflict markers** in the text (git-style `<<<<<<<` / `=======` / `>>>>>>>` lines showing both versions), or a structured list of regions?
2. Both sides add a line at the same spot. Is that a conflict?
3. **Line endings:** Windows ends lines with `\r\n`, Mac and Linux with `\n`. Normalize before merging, or a whole file looks changed.
4. Does a missing newline at the end of the file matter?
