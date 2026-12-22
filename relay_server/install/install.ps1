# Installs Relay on Windows from __SERVER__.
# Read it before running it: __SERVER__/install.ps1
# Runs in its own scope (& { }), so it leaves your PowerShell window's settings as they were.
& {
    $ErrorActionPreference = "Stop"
    $server = "__SERVER__"
    $package = "__PACKAGE__"
    $bin = Join-Path $env:USERPROFILE ".local\bin"

    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "Installing uv, which brings its own Python..."
        powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
        $env:Path = "$bin;$env:Path"
    }

    # A Relay that's running holds its files open: stop it first (it sends waiting changes, then closes).
    if (Get-Command relay -ErrorAction SilentlyContinue) {
        try { relay app --stop *> $null } catch { }
    }

    Write-Host "Installing Relay..."
    uv tool install --force --reinstall --python 3.12 "$server/download/$package"
    if ($LASTEXITCODE -ne 0) { throw "Relay didn't install. Run the command again, or ask your team for help." }
    uv tool update-shell | Out-Null
    $env:Path = "$bin;$env:Path"

    Write-Host ""
    relay use-server $server
    $sameServer = $LASTEXITCODE -eq 0

    # Run Relay now, quietly, and whenever you log in: no window to keep open. And a shortcut to start it.
    try { relay autostart on | Out-Null } catch { }
    try { relay shortcut on | Out-Null } catch { }  # a Relay shortcut, and Start Relay buttons
    relay app --background
    $started = $LASTEXITCODE -eq 0

    Write-Host ""
    if (-not $sameServer) {
        Write-Host "Relay is installed, but it still uses your old server (see above)."
    } elseif ($started) {
        Write-Host "Relay is installed and running. Go back to $server and click Sign in with Google."
    } else {
        Write-Host "Relay is installed. Open a new terminal and run:  relay app"
    }
}
