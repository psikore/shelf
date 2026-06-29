<#
.SYNOPSIS
  Clone and build the native C/C++ dependencies (libuv, mbedTLS) into
  shelf\third_party\ so projects like ppmux can build. third_party\ is git-ignored
  on purpose — this script reproduces it from pinned upstream tags.

.DESCRIPTION
  Used by the Windows / MSVC build. ppmux's prop sheets resolve their dependency
  root ($(DepsRoot)) to ..\third_party\ relative to the project, which is what
  this script populates. (On Linux/WSL the build consumes system packages instead;
  see bootstrap-deps.sh.)

  Requires git and cmake on PATH (cmake ships with VS 2022's "C++ CMake tools").

.PARAMETER Config
  Build configuration to produce (Debug or Release). Build ppmux in the matching
  configuration. Pass the switch twice (once per value) if you need both.

.PARAMETER Force
  Remove and re-clone each dependency before building.

.EXAMPLE
  pwsh scripts\bootstrap-deps.ps1
  pwsh scripts\bootstrap-deps.ps1 -Config Release
#>
[CmdletBinding()]
param(
  [ValidateSet('Debug','Release')]
  [string]$Config = 'Debug',
  [switch]$Force
)
$ErrorActionPreference = 'Stop'

# Pinned versions (match what ppmux was developed/verified against).
$LIBUV_TAG   = 'v1.52.2'
$MBEDTLS_TAG = 'v3.6.2'

function Require-Cmd($name) {
  if (-not (Get-Command $name -ErrorAction SilentlyContinue)) {
    throw "'$name' not found on PATH. Install it (cmake ships with VS 2022's C++ CMake tools) and retry."
  }
}
Require-Cmd git
Require-Cmd cmake

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$shelf     = Split-Path -Parent $scriptDir
$tp        = Join-Path $shelf 'third_party'
New-Item -ItemType Directory -Force -Path $tp | Out-Null

function Clone-Pinned($name, $url, $tag, [switch]$Recurse) {
  $dest = Join-Path $tp $name
  if ($Force -and (Test-Path $dest)) { Write-Host "[$name] -Force: removing"; Remove-Item -Recurse -Force $dest }
  if (Test-Path $dest) { Write-Host "[$name] already present at $dest (skip clone; use -Force to refresh)"; return $dest }
  Write-Host "[$name] cloning $tag"
  $args = @('clone','--branch',$tag,'--depth','1')
  if ($Recurse) { $args += @('--recurse-submodules','--shallow-submodules') }
  $args += @($url,$dest)
  & git @args
  if ($LASTEXITCODE -ne 0) { throw "git clone failed for $name" }
  return $dest
}

function Cmake-Build($srcDir, $probeLib, [string[]]$ConfigureArgs) {
  if ((Test-Path $probeLib) -and -not $Force) {
    Write-Host "  already built: $probeLib (skip; -Force to rebuild)"
    return
  }
  $bld = Join-Path $srcDir 'build'
  # A build\ copied from another location carries a CMakeCache.txt pinned to the
  # old absolute source path; cmake refuses to reconfigure over it. Drop it so
  # this configure starts clean (compiled objects, if any, are reused).
  Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $bld 'CMakeCache.txt')
  & cmake -S $srcDir -B $bld -A x64 @ConfigureArgs
  if ($LASTEXITCODE -ne 0) { throw "cmake configure failed in $srcDir" }
  & cmake --build $bld --config $Config
  if ($LASTEXITCODE -ne 0) { throw "cmake build failed in $srcDir" }
}

# --- libuv -> third_party\libuv\build\<Config>\libuv.lib ---
$uv = Clone-Pinned 'libuv' 'https://github.com/libuv/libuv.git' $LIBUV_TAG
Cmake-Build $uv (Join-Path $uv "build\$Config\libuv.lib") @('-DLIBUV_BUILD_TESTS=OFF','-DLIBUV_BUILD_BENCH=OFF')

# --- mbedTLS -> third_party\mbedtls\build\library\<Config>\{mbedtls,mbedx509,mbedcrypto}.lib ---
$mb = Clone-Pinned 'mbedtls' 'https://github.com/Mbed-TLS/mbedtls.git' $MBEDTLS_TAG -Recurse
Cmake-Build $mb (Join-Path $mb "build\library\$Config\mbedtls.lib") @('-DENABLE_TESTING=OFF','-DENABLE_PROGRAMS=OFF')

Write-Host ""
Write-Host "Done. Dependencies built ($Config) under $tp"
Write-Host "Build ppmux:  MSBuild ppmux\ppmux.vcxproj /p:Configuration=$Config /p:Platform=x64  (or just open it in VS 2022)"
