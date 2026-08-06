<#
.SYNOPSIS
    Cross-check a module's build-identity fields read dynamically from the live
    mapped image (TimestampProbe.exe) against the same fields read statically from
    the file on disk (find_pe_timestamp.py): TimeDateStamp, FileVersion, and
    ProductVersion. They should all match.

.EXAMPLE
    .\crosscheck_timestamp.ps1
    .\crosscheck_timestamp.ps1 -Module clr.dll
    .\crosscheck_timestamp.ps1 -Module "C:\path\to\some.dll"
#>
[CmdletBinding()]
param(
    [string]$Module = "clr.dll",
    [string]$Probe  = "$PSScriptRoot\TimestampProbe\bin\Debug\TimestampProbe.exe",
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

function Get-Field($lines, $pattern) {
    $m = $lines | Select-String -Pattern $pattern | Select-Object -First 1
    if ($m) { return $m.Matches[0].Groups[1].Value.Trim() }
    return $null
}

if (-not (Test-Path $Probe)) {
    throw "TimestampProbe.exe not found at '$Probe' - build TimestampProbe first."
}

# 1. Dynamic: fields from the module mapped in the probe process.
Write-Host "== dynamic (in-memory) ==" -ForegroundColor Cyan
$probeOut = & $Probe $Module 2>&1
$probeOut | ForEach-Object { Write-Host "  $_" }

$modulePath = Get-Field $probeOut '^module:\s*(.+)$'
if (-not $modulePath) { throw "probe did not return a module path." }

# 2. Static: the same fields from that file on disk.
Write-Host ""
Write-Host "== static (on-disk) ==" -ForegroundColor Cyan
Write-Host "  file: $modulePath"
$staticOut = & $Python "$PSScriptRoot\find_pe_timestamp.py" $modulePath 2>&1
$staticOut | ForEach-Object { Write-Host "  $_" }

# 3. Compare each field.
$fields = @(
    @{ Name = "TimeDateStamp";  Pattern = 'TimeDateStamp:\s*(0x[0-9A-Fa-f]+)' },
    @{ Name = "FileVersion";    Pattern = 'FileVersion:\s*(.+)' },
    @{ Name = "ProductVersion"; Pattern = 'ProductVersion:\s*(.+)' }
)

Write-Host ""
Write-Host "field            dynamic / static"
$allMatch = $true
foreach ($f in $fields) {
    $dyn = Get-Field $probeOut $f.Pattern
    $sta = Get-Field $staticOut $f.Pattern
    $ok  = ($dyn -eq $sta) -and $null -ne $dyn
    if (-not $ok) { $allMatch = $false }
    $verdict = if ($ok) { "MATCH" } else { "MISMATCH" }
    $color   = if ($ok) { "Green" } else { "Red" }
    Write-Host ("  {0,-14} {1}" -f $f.Name, $verdict) -ForegroundColor $color
    Write-Host ("      dynamic: {0}" -f ($dyn ?? "<missing>"))
    Write-Host ("      static : {0}" -f ($sta ?? "<missing>"))
}

Write-Host ""
if ($allMatch) {
    Write-Host "OVERALL: MATCH" -ForegroundColor Green
    exit 0
} else {
    Write-Host "OVERALL: MISMATCH" -ForegroundColor Red
    exit 1
}
