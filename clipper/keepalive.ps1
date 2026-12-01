# Start `clipper watch` when it is not running. Meant for a scheduled task.
# It only ever starts the clipper (recording and clipping). It never starts
# the publisher. Run by hand:  powershell -File clipper\keepalive.ps1
# -Check only reports; it starts nothing.
param([switch]$Check)
$here = Split-Path -Parent $PSScriptRoot          # the folder that holds clipper\
$work = Join-Path $PSScriptRoot 'work'
$running = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match '-m\s+clipper\s+watch' }
if ($running) {
    if ($Check) { "running: " + (($running | ForEach-Object ProcessId) -join ', ') }
    exit 0
}
if ($Check) { 'not running'; exit 1 }
New-Item -ItemType Directory -Force -Path $work | Out-Null
$log = Join-Path $work 'watch-live.log'
$err = Join-Path $work 'watch-live.err.log'
# Start-Process starts each log file empty, so keep the last run's logs
if (Test-Path $log) { Copy-Item $log (Join-Path $work 'watch-live.prev.log') -Force }
if (Test-Path $err) { Copy-Item $err (Join-Path $work 'watch-live.prev.err.log') -Force }
$p = Start-Process -FilePath (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') `
    -ArgumentList '-u', '-m', 'clipper', 'watch' -WorkingDirectory $here -WindowStyle Hidden `
    -RedirectStandardOutput $log -RedirectStandardError $err -PassThru
Add-Content (Join-Path $work 'keepalive.log') ("{0} clipper was not running; started PID {1}" -f (Get-Date -Format s), $p.Id)
