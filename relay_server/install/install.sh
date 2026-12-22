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

# A Relay that's running holds its files open: stop it first (it sends waiting changes, then closes).
if command -v relay >/dev/null 2>&1; then
  relay app --stop >/dev/null 2>&1 || true
fi

echo "Installing Relay..."
uv tool install --force --reinstall --python 3.12 "$server/download/$package"
uv tool update-shell >/dev/null 2>&1 || true

echo ""
same_server=yes
relay use-server "$server" || same_server=no

# Run Relay now, quietly, and whenever you log in: no window to keep open. And a shortcut to start it.
relay autostart on >/dev/null 2>&1 || true
relay shortcut on >/dev/null 2>&1 || true  # a Relay shortcut, and Start Relay buttons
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
