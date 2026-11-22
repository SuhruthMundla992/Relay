# web/

## What this folder is
The website's look: HTML templates, CSS and one small JavaScript file. `relay_server/pages.py` fills in the templates and sends them to browsers.

## Stack
- **Templates (Jinja2):** HTML with blanks, like `{{ user.name }}` or `{% for project in projects %}`, that the server fills in before sending.
- **HTMX:** a small JavaScript library added with one `<script>` tag. It lets ordinary HTML elements fetch from the server and swap in the response, e.g. `<button hx-post="/projects/1/share" hx-target="#people">`. The site feels live while the logic stays in Python.
- **The WebSocket script** (`static/app.js`): keeps the dashboard live by listening to the server's hub.

## Folders
| Folder | Holds |
| --- | --- |
| `templates/` | HTML pages and fragments |
| `static/` | Files sent to the browser unchanged (CSS, JS) |

## Pages
| Template | Page | Status |
| --- | --- | --- |
| `base.html` | Shared layout every page builds on | MVP |
| `login.html` | Sign in | MVP |
| `home.html` | My Projects, Shared with me | MVP |
| `project.html` | Live dashboard | MVP |
| `share.html` | Share dialog | MVP |
| `invite.html` | Accept an invite | MVP |
