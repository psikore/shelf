<#
.SYNOPSIS
    Build Microsoft symbol-server URLs for a DLL and download the symbols (PDB)
    and, if available, a copy of the binary itself. Fields can come from a file on
    disk, or be supplied directly when the file isn't available.

.DESCRIPTION
    Two different keys are used by the symbol server:

      * The BINARY (a copy of the DLL) is keyed by TimeDateStamp + SizeOfImage:
            <name>/<TimeDateStamp:08X><SizeOfImage:X>/<name>

      * The SYMBOLS (PDB) are keyed by the CodeView GUID + Age (NOT the timestamp):
            <pdbname>/<GUID><Age>/<pdbname>

    -Path mode derives every field from the on-disk image via the find_pe_*.py
    helpers. -Manual mode takes the fields directly (e.g. from a crash dump or
    `lm` / `!lmi` in a debugger) so no file is needed - handy for reconstructing a
    URL for a clr.dll you don't have locally. In -Manual mode the binary URL needs
    -Name/-TimeDateStamp/-SizeOfImage; the symbols URL additionally needs
    -PdbName and -SymbolKey.

.EXAMPLE
    .\Get-MsSymbols.ps1 -Path C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
    .\Get-MsSymbols.ps1 -Path .\some.dll -Offline    # print URLs, no network

    # No file on hand - build the binary URL from known fields:
    .\Get-MsSymbols.ps1 -Manual -Name clr.dll -TimeDateStamp 0x69F01F59 -SizeOfImage 0x9A4000

    # ...and the symbols URL too, given the PDB name + key (from find_pe_pdbinfo.py):
    .\Get-MsSymbols.ps1 -Manual -Name clr.dll -TimeDateStamp 69F01F59 -SizeOfImage 9A4000 `
        -PdbName clr.pdb -SymbolKey 5B12C533CBC747DE987540B8AAC48F253
#>
[CmdletBinding(DefaultParameterSetName = "FromFile")]
param(
    [Parameter(Mandatory = $true, ParameterSetName = "FromFile", Position = 0)]
    [string]$Path,

    [Parameter(Mandatory = $true, ParameterSetName = "Manual")]
    [switch]$Manual,
    [Parameter(Mandatory = $true, ParameterSetName = "Manual")]
    [string]$Name,
    [Parameter(Mandatory = $true, ParameterSetName = "Manual")]
    [string]$TimeDateStamp,
    [Parameter(Mandatory = $true, ParameterSetName = "Manual")]
    [string]$SizeOfImage,
    [Parameter(ParameterSetName = "Manual")]
    [string]$PdbName,
    [Parameter(ParameterSetName = "Manual")]
    [string]$SymbolKey,

    # common to both sets
    [string]$OutDir     = "$PSScriptRoot\symbols",
    [string]$ServerBase = "https://msdl.microsoft.com/download/symbols",
    [string]$Python     = "python",
    [switch]$UrlOnly,           # print URLs, don't download
    [switch]$Offline           # alias for -UrlOnly: no network, just print URLs
)

$ErrorActionPreference = "Stop"
$ua = "Microsoft-Symbol-Server/10.0.0.0"

function Get-Field($lines, $pattern) {
    $m = $lines | Select-String -Pattern $pattern | Select-Object -First 1
    if ($m) { return $m.Matches[0].Groups[1].Value.Trim() }
    return $null
}

function ConvertFrom-Hex([string]$v) {
    if ([string]::IsNullOrWhiteSpace($v)) { return $null }
    $v = $v.Trim()
    if ($v.StartsWith("0x") -or $v.StartsWith("0X")) { $v = $v.Substring(2) }
    return [Convert]::ToUInt32($v, 16)
}

# --- gather identity fields, either from the file or from the manual args ---
if ($PSCmdlet.ParameterSetName -eq "FromFile") {
    if (-not (Test-Path $Path)) { throw "file not found: $Path" }
    $Path = (Resolve-Path $Path).Path
    $name = Split-Path $Path -Leaf

    $tsOut   = & $Python "$PSScriptRoot\find_pe_timestamp.py" $Path 2>&1
    $sizeOut = & $Python "$PSScriptRoot\find_pe_imagesize.py" $Path 2>&1
    $pdbOut  = & $Python "$PSScriptRoot\find_pe_pdbinfo.py"   $Path 2>&1

    $tsHex   = Get-Field $tsOut   'TimeDateStamp:\s*0x([0-9A-Fa-f]+)'
    $sizeHex = Get-Field $sizeOut 'SizeOfImage:\s*0x([0-9A-Fa-f]+)'
    $pdbName = Get-Field $pdbOut  'PdbFileName:\s*(\S+)'
    $symKey  = Get-Field $pdbOut  'SymbolKey:\s*(\S+)'
    $binMissingDetail = { $tsOut, $sizeOut | ForEach-Object { Write-Host "    $_" } }
    $pdbMissingDetail = { $pdbOut | ForEach-Object { Write-Host "    $_" } }
} else {
    $name    = $Name
    $tsHex   = $TimeDateStamp
    $sizeHex = $SizeOfImage
    $pdbName = $PdbName
    $symKey  = $SymbolKey
    $binMissingDetail = { Write-Host "    supply -TimeDateStamp and -SizeOfImage" }
    $pdbMissingDetail = { Write-Host "    supply -PdbName and -SymbolKey for the symbols URL" }
}

# --- binary (DLL) key: TimeDateStamp (8 hex) + SizeOfImage (hex, no pad) ---
$binUrl = $null
if ($tsHex -and $sizeHex) {
    $ts   = ConvertFrom-Hex $tsHex
    $size = ConvertFrom-Hex $sizeHex
    $binKey = ('{0:X8}{1:X}' -f $ts, $size)
    $binUrl = "$ServerBase/$name/$binKey/$name"
} else {
    Write-Warning "no TimeDateStamp / SizeOfImage; skipping binary URL."
    & $binMissingDetail
}

# --- PDB (symbols) key: CodeView GUID + Age ---
$pdbUrl = $null
if ($pdbName -and $symKey) {
    $pdbUrl = "$ServerBase/$pdbName/$symKey/$pdbName"
} else {
    Write-Warning "no CodeView PDB info; skipping symbols URL."
    & $pdbMissingDetail
}

Write-Host ""
Write-Host "module : $name" -ForegroundColor Cyan
if ($binUrl) { Write-Host "binary : $binUrl" }
if ($pdbUrl) { Write-Host "symbols: $pdbUrl" }

if ($UrlOnly -or $Offline) { return }

# --- download helper: direct path, then legacy compressed (.??_) fallback ---
function Save-SymbolArtifact {
    param([string]$Url, [string]$OutFile)

    $dir = Split-Path $OutFile -Parent
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }

    try {
        Invoke-WebRequest -Uri $Url -OutFile $OutFile -UserAgent $ua -MaximumRedirection 5
        Write-Host "  downloaded -> $OutFile" -ForegroundColor Green
        return
    } catch {
        Write-Host "  direct path failed ($($_.Exception.Message)); trying compressed..." -ForegroundColor Yellow
    }

    # Legacy cab: replace the final URL char with '_', download, then expand.
    $cabUrl = $Url.Substring(0, $Url.Length - 1) + '_'
    $cabOut = $OutFile.Substring(0, $OutFile.Length - 1) + '_'
    try {
        Invoke-WebRequest -Uri $cabUrl -OutFile $cabOut -UserAgent $ua -MaximumRedirection 5
        & expand.exe $cabOut -F:* $dir | Out-Null
        Remove-Item $cabOut -Force
        Write-Host "  downloaded (cab) -> $OutFile" -ForegroundColor Green
    } catch {
        Write-Host "  not available on the server ($Url)" -ForegroundColor Red
    }
}

Write-Host ""
Write-Host "== downloading to $OutDir ==" -ForegroundColor Cyan
if ($pdbUrl) { Save-SymbolArtifact -Url $pdbUrl -OutFile (Join-Path $OutDir $pdbName) }
if ($binUrl) { Save-SymbolArtifact -Url $binUrl -OutFile (Join-Path $OutDir $name) }
