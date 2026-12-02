# test_env_share.py

**Status:** MVP. Written; all 17 pass.

## Cases covered
- **Share with values:** the exact bytes are sent, Windows `\r\n` line endings included.
- **Blank share:** every value is removed; keys, comments, blank lines and order stay; the result is bytes with no secrets in it.
- **Tricky lines in a blank share:** commented-out old keys are blanked too; a quoted value spanning several lines is removed whole; a value containing `=` (like a database URL); `export KEY = value`; lines it can't understand are dropped; `\r\n` input; an empty file.
- **Add missing keys:** your values always win; nothing new means nothing changes; works with a blank share, a file with no final newline, an empty `.env`, and a multi-line value; their comments and commented-out keys are not added.
