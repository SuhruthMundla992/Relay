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

    Write-Host "Installing Relay..."
    uv tool install --force --reinstall --python 3.12 "$server/download/$package"
    if ($LASTEXITCODE -ne 0) { throw "Relay didn't install. Run the command again, or ask your team for help." }
    uv tool update-shell | Out-Null
    $env:Path = "$bin;$env:Path"

    Write-Host ""
    relay use-server $server
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Relay is installed. Open a new terminal and run:  relay app"
    } else {
        Write-Host "Relay is installed, but it still uses your old server (see above). Open a new terminal and run:  relay app"
    }
}
