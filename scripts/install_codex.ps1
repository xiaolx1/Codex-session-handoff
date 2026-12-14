$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$marketplace = Join-Path $repo 'codex-handoff'
$manifest = Get-Content -LiteralPath (Join-Path $marketplace '.agents\plugins\marketplace.json') -Raw | ConvertFrom-Json
$marketName = $manifest.name
$plugin = Join-Path $marketplace 'plugins\codex-handoff'
$shared = Join-Path $plugin 'bin\shared'
New-Item -ItemType Directory -Force -Path $shared | Out-Null
Get-ChildItem -LiteralPath (Join-Path $repo 'shared') -Filter '*.py' -File |
    ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $shared -Force }
$probe = Join-Path $repo 'overlay\SessionHandoff-Overlay.exe'
if (Test-Path -LiteralPath $probe -PathType Leaf) {
    Copy-Item -LiteralPath $probe -Destination (Join-Path $plugin 'bin\SessionHandoff-Overlay.exe') -Force
}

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
if (-not $codexExecutable) { throw 'Open Codex Desktop once, then run the installer again. If needed, set CODEX_CLI_PATH to codex.exe.' }

$markets = & $codexExecutable plugin marketplace list
if ($LASTEXITCODE -ne 0) { throw 'Failed to list Codex plugin marketplaces.' }
if (($markets -join "`n") -notmatch ('(?<![\w-])' + [regex]::Escape($marketName) + '(?![\w-])')) {
    & $codexExecutable plugin marketplace add $marketplace
    if ($LASTEXITCODE -ne 0) { throw "Failed to register local marketplace $marketName." }
}
$pluginName = 'codex-handoff@' + $marketName
& $codexExecutable plugin add $pluginName
if ($LASTEXITCODE -ne 0) { throw "Failed to install $pluginName." }
Write-Host "Installed $pluginName. Reload Codex Desktop to open the handoff panel."
