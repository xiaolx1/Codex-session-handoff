$ErrorActionPreference = 'Stop'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) { throw 'The x64 .NET Framework C# compiler was not found.' }
$gac = Join-Path $env:WINDIR 'Microsoft.NET\assembly\GAC_MSIL'
$references = @('System.Drawing.dll', 'System.Windows.Forms.dll', 'System.Web.Extensions.dll')
foreach ($name in @('UIAutomationClient', 'UIAutomationTypes', 'WindowsBase')) {
    $dll = Get-ChildItem -LiteralPath (Join-Path $gac $name) -Filter ($name + '.dll') -File -Recurse |
        Select-Object -First 1
    if (-not $dll) { throw ('Missing framework assembly: ' + $name) }
    $references += $dll.FullName
}
$output = Join-Path $PSScriptRoot 'SessionHandoff-Overlay.exe'
$arguments = @('/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
    '/langversion:5', ('/out:' + $output))
foreach ($reference in $references) { $arguments += ('/reference:' + $reference) }
foreach ($source in @('Dock.cs', 'HostSignal.cs', 'OverlayAppearance.cs', 'Overlay.cs')) {
    $arguments += (Join-Path $PSScriptRoot $source)
}
& $csc @arguments
if ($LASTEXITCODE -ne 0) { throw 'Overlay compilation failed.' }
Write-Output ('Built ' + $output)
