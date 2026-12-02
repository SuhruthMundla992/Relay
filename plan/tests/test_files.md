# test_files.py

**Status:** MVP. Written; all 14 pass.

## Cases covered
- A new file is created, including missing folders.
- An existing file is fully replaced.
- A Windows (`\r\n`) file keeps `\r\n`; a `\n` file keeps `\n`, even on Windows.
- New files get `\n`.
- Non-English text and emoji survive.
- No temp files are left behind.
- Paths outside the project (`../`, absolute paths), the project folder itself, and `.relay/` are refused.
- A file locked twice is still written on the third try.
- A file that stays locked: the write fails, the old file is untouched, and the temp file is cleaned up.

## pytest features used
- `tmp_path`: a fresh empty folder for each test, deleted afterwards, so tests never touch your real files.
- `monkeypatch`: temporarily replaces a function (here `os.replace`) to fake a locked file.
- `parametrize`: runs one test several times with different inputs.
