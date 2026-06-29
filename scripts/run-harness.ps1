<#
.SYNOPSIS
  Debug harness for the ppmux SERVER. Runs everything *except* the server — the
  upstream HTTP service, the ppmux client, and the curl traffic — so you can run
  the server itself under the Visual Studio debugger and step through it.

.DESCRIPTION
  Workflow:
    1. Set a breakpoint in server.cpp (e.g. on_client_connect / on_remote_open /
       on_upstream_connect) and start the server with F5 in VS 2022. F5 is already
       wired to `server 3390 127.0.0.1 8080` via ppmux.vcxproj.user.
    2. Run this script (any time — it waits for the server's port to open):
         pwsh scripts\run-harness.ps1
    3. It starts the upstream, waits for the server, starts the client, then lets
       you fire requests through the tunnel ONE AT A TIME (press Enter). Each
       request flows curl -> client -> [your server under the debugger] -> upstream,
       so your breakpoints hit on demand.

  The client connects to the server immediately and exits if that first connect
  fails, which is why the harness waits for the server port before starting it.

  On exit (Q, or Ctrl+C) the harness stops the upstream and client it launched. It
  never touches the server — that's the debugger's.

.PARAMETER Batch
  Fire N requests automatically and exit (non-interactive). 0 (default) = interactive.

.EXAMPLE
  pwsh scripts\run-harness.ps1
  pwsh scripts\run-harness.ps1 -Path /index.html
  pwsh scripts\run-harness.ps1 -Batch 5
#>
[CmdletBinding()]
param(
  [string]$ServerHost   = '127.0.0.1',   # where the (debugged) server listens
  [int]   $ServerPort   = 3390,          # tunnel port the client dials
  [int]   $LocalPort    = 3000,          # client's local listen port (curl target)
  [string]$UpstreamHost = '127.0.0.1',
  [int]   $UpstreamPort = 8080,
  [string]$Path         = '/',
  [ValidateSet('Debug','Release')]
  [string]$Config       = 'Debug',
  [string]$Exe,                          # ppmux.exe (client uses the same binary)
  [string]$Python,                       # python interpreter for http.server
  [int]   $WaitServerSec = 180,
  [int]   $Batch         = 0,
  [switch]$SkipUpstream                  # if you run your own upstream
)
$ErrorActionPreference = 'Stop'
$shelf = Split-Path -Parent $PSScriptRoot

if (-not $Exe) { $Exe = Join-Path $shelf "ppmux\x64\$Config\ppmux.exe" }
if (-not (Test-Path $Exe)) {
  throw "ppmux.exe not found at '$Exe'. Build ppmux ($Config|x64) first — the client uses the same binary. Or pass -Exe."
}
if (-not $Python) {
  foreach ($c in 'python','py') { if (Get-Command $c -ErrorAction SilentlyContinue) { $Python = $c; break } }
  if (-not $Python) { throw "No 'python'/'py' on PATH. Pass -Python <path-to-python.exe> (needed for http.server)." }
}

$logDir = Join-Path $env:TEMP 'ppmux-harness'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$upProc  = $null
$cliProc = $null

function Wait-Port([int]$Port, [int]$TimeoutSec, [string]$Label) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) { return $true }
    Start-Sleep -Milliseconds 400
  }
  return $false
}

function Send-Requests([int]$N) {
  $resp = Join-Path $logDir 'resp.bin'
  for ($i = 1; $i -le $N; $i++) {
    if ($cliProc.HasExited) { Write-Host "  client exited (did the server stop?) — run the harness again." -ForegroundColor Yellow; return }
    $url = "http://{0}:{1}{2}" -f '127.0.0.1', $LocalPort, $Path
    $out = & curl.exe -s -o $resp -w "%{http_code} %{size_download}" --max-time 30 $url 2>&1
    $parts = "$out".Trim().Split(' ')
    if ($parts.Count -ge 2 -and $parts[0] -ne '000') {
      Write-Host ("  -> HTTP {0}, {1} bytes  ({2})" -f $parts[0], $parts[1], $url) -ForegroundColor Green
    } else {
      Write-Host ("  -> request failed ({0}) — curl: {1}" -f $url, $out) -ForegroundColor Red
    }
  }
}

try {
  # 1) upstream
  if ($SkipUpstream) {
    Write-Host "[upstream] skipped (-SkipUpstream); expecting one on $UpstreamHost`:$UpstreamPort"
  } else {
    Write-Host "[upstream] starting: $Python -m http.server $UpstreamPort"
    $upProc = Start-Process -FilePath $Python -ArgumentList @('-m','http.server',"$UpstreamPort") `
      -PassThru -WindowStyle Hidden `
      -RedirectStandardOutput (Join-Path $logDir 'upstream.out.log') `
      -RedirectStandardError  (Join-Path $logDir 'upstream.err.log')
    if (-not (Wait-Port $UpstreamPort 10 'upstream')) { Write-Host "[upstream] warning: :$UpstreamPort not listening yet" -ForegroundColor Yellow }
  }

  # 2) wait for the (debugged) server
  Write-Host ""
  Write-Host "Now start the ppmux SERVER in Visual Studio (F5) — args are preset to:" -ForegroundColor Cyan
  Write-Host "    server $ServerPort $UpstreamHost $UpstreamPort" -ForegroundColor Cyan
  Write-Host "[server] waiting up to ${WaitServerSec}s for :$ServerPort to listen..."
  if (-not (Wait-Port $ServerPort $WaitServerSec 'server')) {
    throw "Server port :$ServerPort never came up. Start the server in VS (F5) and re-run, or raise -WaitServerSec."
  }
  Write-Host "[server] detected on :$ServerPort" -ForegroundColor Green

  # 3) client
  Write-Host "[client] starting: ppmux client $ServerHost $ServerPort $LocalPort"
  $cliProc = Start-Process -FilePath $Exe -ArgumentList @('client',$ServerHost,"$ServerPort","$LocalPort") `
    -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir 'client.out.log') `
    -RedirectStandardError  (Join-Path $logDir 'client.err.log')
  if (-not (Wait-Port $LocalPort 10 'client')) {
    throw "Client did not start listening on :$LocalPort (it exits if it can't reach the server). See $logDir\client.*.log"
  }
  Write-Host "[client] listening on :$LocalPort" -ForegroundColor Green

  # 4) drive traffic
  Write-Host ""
  if ($Batch -gt 0) {
    Write-Host "Firing $Batch request(s) through the tunnel..."
    Send-Requests $Batch
  } else {
    Write-Host "Ready. Each request flows: curl -> client(:$LocalPort) -> server(:$ServerPort, debugger) -> upstream(:$UpstreamPort)." -ForegroundColor Cyan
    Write-Host "  [Enter] = send 1 request    [number]+Enter = send N    [Q]+Enter = quit"
    while ($true) {
      $in = Read-Host "harness"
      if ($in -match '^[Qq]') { break }
      $n = if ($in -match '^\d+$') { [int]$in } else { 1 }
      Send-Requests $n
    }
  }
}
finally {
  Write-Host ""
  Write-Host "[cleanup] stopping harness processes (server is left alone)..."
  foreach ($p in @($cliProc,$upProc)) {
    if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
  }
  Write-Host "[cleanup] logs in $logDir"
}
