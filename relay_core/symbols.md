# symbols.py

**Status:** Later (Phase 3), except `enclosing_name` (MVP, for conflict labels). MVP claims are per file.

## What it is
Finds the **symbols** in a source file: named pieces of code like functions and classes, with the lines they cover. E.g. `auth.py::login` covers lines 12–40.

## Why it exists
For symbol-level claims: two agents can edit different functions in the same file at once, instead of the first one reserving the whole file.

## Libraries
**tree-sitter**: a **parser** (a program that reads code and understands its structure, not just its text). It supports many languages and keeps working even when the code has syntax errors mid-edit.

## What will go in it
- `list_symbols(path, source) -> list[Symbol]`
- `symbols_touched(source, changed_line_ranges) -> list[str]`: which symbols a diff touches. Used to check edits against claims and, in Phase 6, to warn agents when a function they call has changed.

## MVP-lite piece: `enclosing_name(lines, line_no)`
Conflict notifications say what a line is "regarding" (e.g. `login()`). For the MVP that doesn't need tree-sitter: scan upward from the line to the nearest less-indented `def` or `class` and return its name, or the file name if there is none. Python-only and approximate, which is fine for a label.

## Think about before coding
- Nested symbols, like a method inside a class. Does claiming the class claim its methods?
