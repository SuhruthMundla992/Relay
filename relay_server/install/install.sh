#!/bin/sh
# Installs Relay on a Mac or Linux from __SERVER__.
# Read it before running it: __SERVER__/install.sh
set -eu
server="__SERVER__"
package="__PACKAGE__"

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv, which brings its own Python..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

# The background app first: it sends waiting changes, then closes. (Here a running program's files
# can be replaced, so copies your coding agents started carry on until they restart.)
if command -v relay >/dev/null 2>&1; then
  relay app --stop >/dev/null 2>&1 || true
fi

# Install, then check "relay" really runs: an install that stops halfway leaves it broken.
installed=no
for attempt in 1 2; do
  echo "Installing Relay..."
  if uv tool install --force --reinstall --python 3.12 "$server/download/$package" && relay --help >/dev/null 2>&1; then
    installed=yes
    break
  fi
  [ "$attempt" = 1 ] && echo "That didn't finish. Trying again..."
done
if [ "$installed" = no ]; then
  echo "Relay didn't install completely. Close your coding agents, then run the command again." >&2
  echo "If it still fails, ask your team for help." >&2
  exit 1
fi
uv tool update-shell >/dev/null 2>&1 || true

# Other copies of "relay" (an old pip install, say) that an agent or a terminal could find first.
mine="$HOME/.local/bin/relay"
if [ -x "$mine" ]; then
  old_ifs=$IFS
  IFS=:
  for dir in $PATH; do
    other="$dir/relay"
    if [ -x "$other" ] && [ "$other" != "$mine" ] && [ ! "$other" -ef "$mine" ]; then
      if "$other" --help >/dev/null 2>&1; then
        echo "Note: another Relay is installed at $other. Remove it if you don't need it."
      else
        echo "An old, broken Relay is at $other. Delete it, or your agents may use it instead."
      fi
    fi
  done
  IFS=$old_ifs
fi

echo ""
same_server=yes
relay use-server "$server" || same_server=no

# Run Relay now, quietly, and whenever you log in: no window to keep open. And a shortcut to start it.
relay autostart on >/dev/null 2>&1 || true
relay shortcut on >/dev/null 2>&1 || true  # a Relay shortcut, and relay:// links (the website's Sign in)
started=yes
relay app --background || started=no

echo ""
if [ "$same_server" = no ]; then
  echo "Relay is installed, but it still uses your old server (see above)."
elif [ "$started" = yes ]; then
  echo "Relay is installed and running. Go back to $server and click Sign in with Google."
else
  echo "Relay is installed. Open a new terminal and run:  relay app"
fi
