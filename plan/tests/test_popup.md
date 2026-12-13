# test_popup.py

Tests for `relay_cli/popup.py`. No pop-up is shown: they check the command that would show one.

- A file name full of quotes and PowerShell is passed as a value, never as part of the script, and is XML-escaped.
- Mac passes text as arguments; long or multi-line text becomes one shortened line.
- `RELAY_NO_POPUPS` runs nothing; a failure never raises.
