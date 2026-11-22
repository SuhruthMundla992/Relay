# pages.py

**Status:** MVP (sign in, project lists, share dialog, simple dashboard).

## What it is
The routes that serve the website's HTML pages, using the templates in `web/templates/`. A **template** is an HTML file with blanks (like `{{ project.name }}`) that the server fills in before sending it. FastAPI uses **Jinja2** for this.

## Pages
- `/login`
- `/`: home, with My Projects and Shared with me
- `/projects/{id}`: the dashboard (who's online, each agent's task, claims, recent changes)
- The share dialog
- `/invites/{token}`: accept an invite

## How it differs from the other files
Files like projects.py return **JSON** (structured data, meant for programs). pages.py returns **HTML** (meant for people). Both call the same underlying functions.

With **HTMX** (see `web/README.md`), many responses are small HTML **fragments** (pieces of a page, not whole pages) that replace one part of the screen, e.g. just the claims list.
