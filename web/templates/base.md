# base.html

**Status:** MVP.

## What it is
The shared layout every page builds on: the `<head>` (loads HTMX, `style.css` and `app.js`), the top bar (logo, your name, sign out) and an empty main area.

Other pages use **template inheritance**: a child template says `{% extends "base.html" %}` and fills in named **blocks** (slots the parent leaves open, like `{% block content %}`). You write the layout once, and every page gets it.
