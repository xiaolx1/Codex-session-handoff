param(
    [switch]$NoStart,
    [switch]$NoShortcuts
)
$ErrorActionPreference = 'Stop'
$python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
& $python -I -B -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'
if ($LASTEXITCODE -ne 0) { throw 'Python 3.10+ is required on PATH.' }

$binary = 'overlay\SessionHandoff-Overlay.exe'
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $binary) -PathType Leaf)) {
    throw 'Extract the complete Windows release ZIP before running the installer.'
}
$install = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'CodexSessionHandoff\app'))
foreach ($folder in @('codex-handoff', 'shared', 'overlay', 'scripts')) {
    $sourceFolder = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot $folder)).TrimEnd('\') + '\'
    if (($install.TrimEnd('\') + '\').StartsWith($sourceFolder, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The install directory cannot be inside the extracted package source folders.'
    }
}
$installedBinary = Join-Path $install $binary
if (Test-Path -LiteralPath $installedBinary -PathType Leaf) {
    $running = Get-Process SessionHandoff-Overlay -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $installedBinary }
    if ($running) {
        $restart = $null
        try { $restart = [Threading.EventWaitHandle]::OpenExisting('Local\SessionHandoffOverlay_Restart') }
        catch [Threading.WaitHandleCannotBeOpenedException] {}
        if (-not $restart) { throw 'Close the previous overlay from its right-click menu, then run Install.cmd again.' }
        try {
            Write-Host 'Waiting for the overlay to finish its current action...'
            $restart.Set() | Out-Null
            foreach ($process in $running) {
                if (-not $process.WaitForExit(10000)) {
                    $restart.Reset() | Out-Null
                    throw 'A handoff is still in progress. Run Install.cmd again after it finishes.'
                }
            }
        } finally { $restart.Dispose() }
    }
}
New-Item -ItemType Directory -Path $install -Force | Out-Null
if ($PSScriptRoot -ne $install) {
    foreach ($folder in @('codex-handoff', 'shared', 'overlay', 'scripts')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $folder) -Destination $install -Recurse -Force
    }
}
& (Join-Path $install 'scripts\install_codex.ps1')
$programs = [Environment]::GetFolderPath([Environment+SpecialFolder]::Programs)
if (-not $NoShortcuts -and $programs -and (Test-Path -LiteralPath $programs)) {
    try {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut((Join-Path $programs 'Codex Session Handoff.lnk'))
        $shortcut.TargetPath = Join-Path $install 'overlay\start_overlay.cmd'
        $shortcut.WorkingDirectory = Join-Path $install 'overlay'
        $shortcut.IconLocation = "$installedBinary,0"
        $shortcut.Save()
        Write-Host 'To start the overlay later, open Codex Session Handoff from the Start menu.'
    } catch {
        Write-Warning "Could not add a Start menu shortcut. To start again, run $install\overlay\start_overlay.cmd."
    }
}
if (-not $NoStart) {
    & (Join-Path $install 'overlay\start_overlay.ps1') -PythonPath $python
}
$startup = [Environment]::GetFolderPath([Environment+SpecialFolder]::Startup)
if (-not $NoShortcuts) {
    try {
        if (-not $startup) { throw 'Windows Startup folder is unavailable.' }
        New-Item -ItemType Directory -Path $startup -Force | Out-Null
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut((Join-Path $startup 'Codex Session Handoff.lnk'))
        $shortcut.TargetPath = $installedBinary
        $shortcut.WorkingDirectory = Join-Path $install 'overlay'
        $bridge = Join-Path $install 'overlay\bridge.py'
        $shortcut.Arguments = '--python "' + $python + '" --bridge "' + $bridge + '"'
        $shortcut.Description = 'Start the Codex Session Handoff overlay at Windows sign-in'
        $shortcut.Save()
        Write-Host 'The overlay will start automatically when you sign in to Windows.'
    } catch {
        Write-Warning ("Could not enable Windows sign-in startup: " + $_.Exception.Message)
    }
}
Write-Host "Installed in $install"
