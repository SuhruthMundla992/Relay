# deps.py

**Status:** MVP.

## What it is
After a project is downloaded, it detects what needs installing and shows the exact commands, then runs them **only if you confirm**.

## What it detects
- `requirements.txt` or `pyproject.toml` → Python. Create a **virtual environment** (`.venv`: a private folder of packages just for this project, so projects don't clash), then install into it.
- `package.json` → Node.js: `npm install`.

## Why confirmation is mandatory
Installing packages can run arbitrary code: packages can include **install scripts** (code a package runs on your machine while it's being installed). The project came from someone else, so that's their code running on your laptop. Always show the commands and ask. `relay setup` lets you do it later instead.

## What will go in it
- `detect(project_root) -> list[Step]`: what was found and the commands to run.
- `run(steps)`: runs them after confirmation, showing their output as it goes.
