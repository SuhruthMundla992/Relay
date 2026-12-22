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

echo "Installing Relay..."
uv tool install --force --reinstall --python 3.12 "$server/download/$package"
uv tool update-shell >/dev/null 2>&1 || true

relay use-server "$server"
echo ""
echo "Relay is installed. Open a new terminal and run:  relay app"
