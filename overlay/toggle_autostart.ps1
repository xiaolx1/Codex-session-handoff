param([switch]$Enable, [switch]$Disable, [switch]$Status)
$ErrorActionPreference = 'Stop'
if (([int]$Enable.IsPresent + [int]$Disable.IsPresent + [int]$Status.IsPresent) -gt 1) {
    throw 'Choose only one of -Enable, -Disable, or -Status.'
}
$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'
$link = Join-Path $startup 'SessionHandoff-Overlay.lnk'
$legacyLink = Join-Path $startup 'Codex Session Handoff.lnk'
$launcher = Join-Path $PSScriptRoot 'start_overlay.cmd'
$binary = Join-Path $PSScriptRoot 'SessionHandoff-Overlay.exe'
$legacyOwned = $false
if (Test-Path -LiteralPath $legacyLink -PathType Leaf) {
    $shell = New-Object -ComObject WScript.Shell
    $legacy = $shell.CreateShortcut($legacyLink)
    $legacyOwned = $legacy.TargetPath -eq $launcher -or $legacy.TargetPath -eq $binary
}
$enabled = (Test-Path -LiteralPath $link -PathType Leaf) -or $legacyOwned
if (-not $Status) {
    if ($Enable -or (-not $Disable -and -not $enabled)) {
        if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw 'Overlay launcher is missing.' }
        New-Item -ItemType Directory -Path $startup -Force | Out-Null
        if (-not $shell) { $shell = New-Object -ComObject WScript.Shell }
        $shortcut = $shell.CreateShortcut($link)
        $shortcut.TargetPath = $launcher
        $shortcut.WorkingDirectory = $PSScriptRoot
        $shortcut.WindowStyle = 7
        $shortcut.Save()
        $enabled = $true
    } else {
        if (Test-Path -LiteralPath $link -PathType Leaf) { Remove-Item -LiteralPath $link }
        $enabled = $false
    }
    if ($legacyOwned) { Remove-Item -LiteralPath $legacyLink }
}
if ($enabled) { 'ENABLED' } else { 'DISABLED' }
