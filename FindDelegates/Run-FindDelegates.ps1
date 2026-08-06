<#
.SYNOPSIS
    Builds (optionally) and runs FindDelegates, which scans the x64 GAC for
    delegates with the signature: IntPtr (IntPtr, string).

.PARAMETER GacPath
    A GAC directory (or any folder) to scan. Passed to the program as its first
    argument. Defaults to the 64-bit GAC (GAC_64).

.PARAMETER All
    Scan both GAC_64 and GAC_MSIL. Most managed (AnyCPU) assemblies live in
    GAC_MSIL, so this gives much broader coverage than GAC_64 alone.
    Ignored if -GacPath is supplied.

.PARAMETER Build
    Build the project before running (uses MSBuild located via vswhere).

.PARAMETER Configuration
    Build/run configuration: Debug (default) or Release.

.EXAMPLE
    .\Run-FindDelegates.ps1
    Scans GAC_64 using the already-built Debug binary.

.EXAMPLE
    .\Run-FindDelegates.ps1 -Build -All
    Rebuilds, then scans both GAC_64 and GAC_MSIL.

.EXAMPLE
    .\Run-FindDelegates.ps1 -GacPath "C:\Windows\Microsoft.NET\assembly\GAC_MSIL"
    Scans a specific directory.

.EXAMPLE
    .\Run-FindDelegates.ps1 -List
    Lists every delegate signature found in GAC_64, with counts.

.EXAMPLE
    .\Run-FindDelegates.ps1 -Return IntPtr -Params "IntPtr,object"
    Matches a different target signature (a handy positive-control test).
#>
[CmdletBinding()]
param(
    [string]$GacPath,
    [switch]$All,
    [switch]$Build,
    [ValidateSet('Debug', 'Release')]
    [string]$Configuration = 'Debug',

    # Target delegate signature. Defaults inside the program to IntPtr (IntPtr, string).
    [string]$Return,          # e.g. IntPtr, void, System.Int32
    [string]$Params,          # e.g. "IntPtr,string" or "object" or "none"

    # List every delegate signature found (with counts) instead of matching.
    [switch]$List,

    # List methods that call native code via P/Invoke instead of matching.
    [switch]$Pinvoke
)

$ErrorActionPreference = 'Stop'
$root    = $PSScriptRoot
$project = Join-Path $root 'FindDelegates\FindDelegates.csproj'
$exe     = Join-Path $root "FindDelegates\bin\$Configuration\FindDelegates.exe"

function Find-MSBuild {
    $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    if (Test-Path $vswhere) {
        $found = & $vswhere -latest -requires Microsoft.Component.MSBuild `
                    -find 'MSBuild\**\Bin\MSBuild.exe' | Select-Object -First 1
        if ($found) { return $found }
    }
    $onPath = (Get-Command msbuild -ErrorAction SilentlyContinue).Source
    if ($onPath) { return $onPath }
    throw "MSBuild not found. Open a Developer PowerShell, or build in Visual Studio first."
}

if ($Build) {
    $msbuild = Find-MSBuild
    Write-Host "Building ($Configuration)..." -ForegroundColor Cyan
    & $msbuild $project /nologo /v:minimal "/p:Configuration=$Configuration"
    if ($LASTEXITCODE -ne 0) { throw "Build failed (exit $LASTEXITCODE)." }
}

if (-not (Test-Path $exe)) {
    throw "Executable not found: $exe`nRun with -Build first, or build the project in Visual Studio."
}

# Decide which GAC directories to scan.
$targets = @()
if ($GacPath) {
    $targets += $GacPath
}
elseif ($All) {
    $targets += (Join-Path $env:WINDIR 'Microsoft.NET\assembly\GAC_64')
    $targets += (Join-Path $env:WINDIR 'Microsoft.NET\assembly\GAC_MSIL')
}
else {
    # Default: let the program use its own default (GAC_64).
    $targets += $null
}

# Build the option list forwarded to FindDelegates.exe.
$opts = @()
if ($Pinvoke) { $opts += '--pinvoke' }
if ($List)   { $opts += '--list' }
if ($Return) { $opts += @('--return', $Return) }
if ($Params) { $opts += @('--params', $Params) }

foreach ($target in $targets) {
    if ($target) {
        Write-Host "`n=== Scanning: $target ===" -ForegroundColor Green
        & $exe $target @opts
    }
    else {
        Write-Host "`n=== Scanning: default (GAC_64) ===" -ForegroundColor Green
        & $exe @opts
    }
}
