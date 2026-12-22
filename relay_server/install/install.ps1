# Installs Relay on Windows from __SERVER__.
# Read it before running it: __SERVER__/install.ps1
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

relay use-server $server
Write-Host ""
Write-Host "Relay is installed. Open a new terminal and run:  relay app"
