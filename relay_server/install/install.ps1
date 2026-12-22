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
                        $path -ieq $relayExe -or
                        # an older Relay from another install (pip), running as Python with Relay's code
                        ((@("python.exe", "pythonw.exe") -contains $_.Name) -and $_.CommandLine -like "*relay_cli*"))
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

    # Other copies of "relay" (an old pip install, say) that an agent or a terminal could find first.
    # A broken one is removed; a working one is only pointed out (it may be someone's own).
    $using = (Get-Command relay -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if ($using) {  # the relay this script just checked: every other one is an extra copy
        $others = @(Get-Command relay -All -CommandType Application -ErrorAction SilentlyContinue |
                    ForEach-Object { $_.Source } |
                    Where-Object { $_ -like "*.exe" -and $_ -ine $using -and $_ -ine $relayExe } |
                    Select-Object -Unique)
        foreach ($other in $others) {
            $works = $false
            try { & $other --help *> $null; $works = $LASTEXITCODE -eq 0 } catch { }
            if ($works) {
                Write-Host "Note: another Relay is installed at $other. Remove it if you don't need it."
                continue
            }
            # The Python it belongs to: beside it (a virtual environment), or one folder up (a Python install)
            $python = @((Join-Path (Split-Path $other) "python.exe"),
                        (Join-Path (Split-Path (Split-Path $other)) "python.exe")) |
                      Where-Object { Test-Path $_ } | Select-Object -First 1
            if ($python) {
                try { & $python -m pip uninstall -y relay *> $null } catch { }
            }
            if (Test-Path $other) {
                Write-Host "An old, broken Relay is at $other. Delete it, or your agents may use it instead."
            } else {
                Write-Host "Removed an old, broken Relay that was at $other."
            }
        }
    }

    Write-Host ""
    relay use-server $server
    $sameServer = $LASTEXITCODE -eq 0

    # Run Relay now, quietly, and whenever you log in: no window to keep open. And a shortcut to start it.
    try { relay autostart on | Out-Null } catch { }
    try { relay shortcut on | Out-Null } catch { }  # a Relay shortcut, and relay:// links (the website's Sign in)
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
