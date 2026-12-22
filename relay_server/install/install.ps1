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

    # Every Relay running from its install: the background app, and the copies your coding agents
    # start themselves (Relay's tool server, its hooks). Windows can't replace files in use, and an
    # install that stops halfway leaves "relay" broken (No module named 'relay_cli').
    $tools = $null
    try { $tools = uv tool dir 2>$null | Select-Object -First 1 } catch { }
    $relayFiles = if ($tools) { (Join-Path $tools "relay") + "\" } else { $null }
    $relayExe = Join-Path $bin "relay.exe"
    function Stop-RunningRelay {
        $found = @(Get-CimInstance Win32_Process | Where-Object {
            $path = $_.ExecutablePath
            $path -and (($relayFiles -and $path.StartsWith($relayFiles, [StringComparison]::OrdinalIgnoreCase)) -or
                        $path -ieq $relayExe)
        })
        if ($found.Count -gt 0) {
            Write-Host "Stopping Relay, which your coding agents are using, so it can be updated."
            Write-Host "Restart your coding agents (Cursor, Claude Code, Codex, Grok...) afterwards so they reconnect."
            foreach ($process in $found) {
                try { Stop-Process -Id $process.ProcessId -Force -ErrorAction Stop } catch { }
            }
            Start-Sleep -Seconds 2
        }
    }
    # Does "relay" really run? (Its files can be there while its code is gone.)
    function Test-Relay {
        try { relay --help *> $null; return $LASTEXITCODE -eq 0 } catch { return $false }
    }

    # The background app first: it sends waiting changes, then closes.
    if (Get-Command relay -ErrorAction SilentlyContinue) {
        try { relay app --stop *> $null } catch { }
    }
    Stop-RunningRelay

    $installed = $false
    foreach ($attempt in 1, 2) {
        Write-Host "Installing Relay..."
        uv tool install --force --reinstall --python 3.12 "$server/download/$package"
        $done = $LASTEXITCODE -eq 0
        $env:Path = "$bin;$env:Path"
        if ($done -and (Test-Relay)) { $installed = $true; break }
        if ($attempt -eq 1) {
            Write-Host "That didn't finish (something was still using Relay's files). Trying again..."
            Stop-RunningRelay
        }
    }
    if (-not $installed) {
        throw ("Relay didn't install completely. Close your coding agents (Cursor, Claude Code, Codex, " +
               "Grok...), then run the command again. If it still fails, ask your team for help.")
    }
    uv tool update-shell | Out-Null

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
