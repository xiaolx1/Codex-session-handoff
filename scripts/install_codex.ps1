$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$marketplace = Join-Path $repo 'codex-handoff'
$plugin = Join-Path $marketplace 'plugins\codex-handoff'
$shared = Join-Path $plugin 'bin\shared'
New-Item -ItemType Directory -Force -Path $shared | Out-Null
Copy-Item -Path (Join-Path $repo 'shared\*.py') -Destination $shared -Force

$codexExecutable = $env:CODEX_CLI_PATH
if (-not $codexExecutable) {
    $candidate = Get-ChildItem -Path "$env:LOCALAPPDATA\OpenAI\Codex\bin\*\codex.exe" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($candidate) { $codexExecutable = $candidate.FullName }
}
if (-not $codexExecutable) {
    $command = Get-Command codex -ErrorAction SilentlyContinue
    if ($command) { $codexExecutable = $command.Source }
}
if (-not $codexExecutable) { throw 'Could not locate codex CLI. Set CODEX_CLI_PATH.' }

$markets = & $codexExecutable plugin marketplace list
if ($LASTEXITCODE -ne 0) { throw 'Failed to list Codex plugin marketplaces.' }
if (($markets -join "`n") -notmatch '(?<![\w-])codex-handoff-local(?![\w-])') {
    & $codexExecutable plugin marketplace add $marketplace
    if ($LASTEXITCODE -ne 0) { throw 'Failed to register local marketplace codex-handoff-local.' }
}
& $codexExecutable plugin add 'codex-handoff@codex-handoff-local'
if ($LASTEXITCODE -ne 0) { throw 'Failed to install plugin codex-handoff@codex-handoff-local.' }
Write-Host 'Installed codex-handoff@codex-handoff-local successfully. Reload Codex Desktop to open the handoff panel.'
