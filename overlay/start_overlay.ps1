param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
$active = $null
try { $active = [Threading.Mutex]::OpenExisting('Local\SessionHandoffOverlay_SingleInstance') }
catch [Threading.WaitHandleCannotBeOpenedException] {}
if ($active) {
    $active.Dispose()
    Write-Output 'Session Handoff Overlay is already running.'
    return
}
$output = Join-Path $PSScriptRoot 'SessionHandoff-Overlay.exe'
$binary = Get-Item -LiteralPath $output -ErrorAction SilentlyContinue
if (-not $binary -or (Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.cs' -File |
        Where-Object { $_.LastWriteTimeUtc -gt $binary.LastWriteTimeUtc })) {
    & (Join-Path $PSScriptRoot 'build.ps1')
}
if (-not $PythonPath) {
    $PythonPath = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}
$PythonPath = (Resolve-Path -LiteralPath $PythonPath).ProviderPath
$bridge = Join-Path $PSScriptRoot 'bridge.py'
$argLine = '--python "' + $PythonPath + '" --bridge "' + $bridge + '"'
Start-Process -FilePath $output -ArgumentList $argLine -WindowStyle Hidden
