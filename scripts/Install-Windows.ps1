$ErrorActionPreference = 'Stop'
$python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
& $python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'
if ($LASTEXITCODE -ne 0) { throw 'Python 3.10+ is required on PATH.' }

$binary = 'overlay\SessionHandoff-Overlay.exe'
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $binary) -PathType Leaf)) {
    throw 'Extract the complete Windows release ZIP before running the installer.'
}
$install = Join-Path $env:LOCALAPPDATA 'CodexSessionHandoff\app'
$installedBinary = Join-Path $install $binary
if (Test-Path -LiteralPath $installedBinary -PathType Leaf) {
    $running = Get-Process SessionHandoff-Overlay -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $installedBinary }
    if ($running) { throw 'Exit the installed overlay from its right-click menu, then run Install.cmd again.' }
}
New-Item -ItemType Directory -Path $install -Force | Out-Null
if ($PSScriptRoot -ne $install) {
    foreach ($folder in @('codex-handoff', 'shared', 'overlay', 'scripts')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $folder) -Destination $install -Recurse -Force
    }
}
& (Join-Path $install 'scripts\install_codex.ps1')
& (Join-Path $install 'overlay\start_overlay.ps1') -PythonPath $python
Write-Host "Installed in $install"
Write-Host 'To start the overlay later, run overlay\start_overlay.cmd from the installed folder.'
