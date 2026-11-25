# test_ignore.py

**Status:** MVP. Written; all 34 pass.

## Cases covered
- **Ignore list:** the defaults (`node_modules`, `.venv`, `__pycache__`, build output, logs, `.DS_Store`) are ignored. `.relayignore` can add patterns, and un-ignore a default with `!`.
- **Safety rules:** `.relay/` and `.git/` are always ignored, and `.env` / `.env.*` are always `SECRET`, even when `.relayignore` tries to un-ignore them. `.env` stays `SECRET` even when it's huge.
- **Templates:** `.env.example`, `.env.sample`, `.env.template` sync as normal text.
- **Text or binary:** a null byte means binary, whatever the extension. Text over the 1 MB merge limit is sent whole. An empty file is text.
- **Big files:** over 10 MB asks; exactly 10 MB doesn't. "Sync it" lets it through as binary; "Never" ignores it. Over the hard maximum is `TOO_BIG` even if allowed. An ignored huge log is just ignored, with no warning.
- **Paths:** Windows backslashes and a leading `./` work.
