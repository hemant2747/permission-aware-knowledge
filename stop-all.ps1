<#
=============================================================================
 stop-all.ps1 - stop the services started by start-all.ps1 (or start-all.sh in Git Bash)

 Purpose : read .run\<service>.pid and end each service with its whole process tree
           (cmd.exe -> log runner -> python / npm -> node -> next workers) using taskkill /T /F, in reverse start
           order (frontend, backend, agent). Appends a "stopped" line to each service's log (recreating logs\ if
           it was deleted). Pid files of a run started by an older start-all (logs\.pids\) are read too.
           No pid file (deleted with logs\ or .run\)? The service is found by its port instead: the process that
           listens on AGENT_PORT / BACKEND_PORT / FRONTEND_PORT is stopped ONLY if it is that K1 service of THIS
           repository (its command line names the service, and it or one of its parent processes runs from this
           folder). Another program on the port is left alone and reported.
 Outcome : each K1 service ended with its process tree; a "stopped" line in its log; pid files removed.
 Usage   : .\stop-all.ps1                 stop everything
           .\stop-all.ps1 frontend        stop only some services
           .\stop-all.ps1 -ByPortOnly agent   only the port search (stop-all.sh uses this under Git Bash)
 Used by : you, start-all.ps1 -Follow (on Ctrl+C), stop-all.sh (Git Bash, services without a pid file).
=============================================================================
#>
param(
  [Parameter(Position = 0, ValueFromRemainingArguments = $true)][string[]]$Services,   # agent | backend | frontend
  [switch]$ByPortOnly   # skip the pid files: find the services by their port
)
$Root = $PSScriptRoot                                             # repository root
$RunDir = Join-Path $Root ".run"                                  # pid files written by start-all
$OldPidDir = Join-Path $Root "logs\.pids"                         # where older versions kept them
$Utf8 = New-Object System.Text.UTF8Encoding $false  # UTF-8 without BOM for the log lines
# no services named: stop all three (reverse of the start order)
if (-not $Services -or $Services.Count -eq 0) { $Services = @("frontend", "backend", "agent") }

function Env-Value($name, $default) {   # the shell's value, else the last NAME=... line of .env, else the default
  $v = [Environment]::GetEnvironmentVariable($name)  # the shell's value, if any
  if ([string]::IsNullOrEmpty($v) -and (Test-Path (Join-Path $Root ".env"))) {  # else look in .env
    # the last NAME=... line
    $line = Get-Content (Join-Path $Root ".env") | Where-Object { $_ -match "^$name=" } | Select-Object -Last 1
    if ($line) { $v = $line.Substring($name.Length + 1).Trim() }  # its value
  }
  if ([string]::IsNullOrEmpty($v)) { return $default } else { return $v }  # -> the value, or the default
}
# the log folder: LOG_DIR from the shell, else where start-all wrote this run's logs (.run\log-dir), else LOG_DIR in
# .env (relative = relative to this repository), default logs - always inside this repository (like start-all.ps1)
$noted = Join-Path (Join-Path $Root ".run") "log-dir"
$logSetting = [Environment]::GetEnvironmentVariable("LOG_DIR")  # LOG_DIR from the shell
# else what start-all noted for this run (.run\log-dir)
if ([string]::IsNullOrEmpty($logSetting) -and (Test-Path $noted)) { $logSetting = (Get-Content $noted | Select-Object -First 1) }
if ([string]::IsNullOrEmpty($logSetting)) { $logSetting = Env-Value "LOG_DIR" "logs" }  # else LOG_DIR in .env, else logs
$logSetting = $logSetting.Trim().Replace("/", "\")  # Windows separators
# relative -> below the repository
if (-not [System.IO.Path]::IsPathRooted($logSetting)) { $logSetting = Join-Path $Root $logSetting }
$LogDir = [System.IO.Path]::GetFullPath($logSetting)                       # where start-all.ps1 wrote the logs
# outside the repository (or the repository itself)?
if (-not $LogDir.TrimEnd("\").StartsWith("$Root\", [System.StringComparison]::OrdinalIgnoreCase)) {
  $LogDir = Join-Path $Root "logs"                                          # never outside this repository
}
function Port-Of($s) {   # the port a service listens on
  # -> the service's port (AGENT_PORT 8110, BACKEND_PORT 8010, FRONTEND_PORT 3010)
  switch ($s) { "agent" { Env-Value "AGENT_PORT" "8110" } "backend" { Env-Value "BACKEND_PORT" "8010" } "frontend" { Env-Value "FRONTEND_PORT" "3010" } }
}
function Stopped-Line($s, $how) {   # the "stopped" marker in the service's log
  New-Item -ItemType Directory -Force -Path $LogDir | Out-Null    # logs\ may have been deleted: recreate it
  # one "stopped" line at the end of the service's log
  [System.IO.File]::AppendAllText((Join-Path $LogDir "$s.log"), ("===== {0} {1} stopped (stop-all.ps1{2}) =====`r`n" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $s, $how), $Utf8)
}
function Proc-Text($p) {   # executable path + command line, lower case, with \ as the separator
  # -> "<program> <command line>" in lower case, for the ownership check
  return ("{0} {1}" -f $p.ExecutablePath, $p.CommandLine).ToLower().Replace("/", "\")
}
function Is-Service($p, $s) {   # does this process's command line belong to the service?
  $t = Proc-Text $p  # what the process runs
  # agent = python -m agent_api, backend = python -m app, frontend = next
  switch ($s) { "agent" { $t -match "agent_api" } "backend" { $t -match "-m app\b" } "frontend" { $t -match "next" } }
}

function Stop-ByPort($s) {   # no pid file: stop the service if this repository's copy of it holds its port
  $port = Port-Of $s  # the configured port
  # who listens on it
  $conn = Get-NetTCPConnection -LocalPort ([int]$port) -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $conn) { Write-Host ("  --  {0,-9} not running" -f $s); return }  # nobody: not running
  # the listening process
  $p = Get-CimInstance Win32_Process -Filter "ProcessId = $($conn.OwningProcess)" -ErrorAction SilentlyContinue
  # the listener and its parents that belong to the service: next-server <- next dev <- npm's cmd.exe,
  # python <- venv launcher <- log runner <- cmd.exe (start-all.ps1)
  $chain = @()
  for ($i = 0; $p -and $i -lt 8 -and (Is-Service $p $s); $i++) {  # climb to the top of the service's own chain (at most 8 levels)
    $chain += $p  # part of the chain
    $p = Get-CimInstance Win32_Process -Filter "ProcessId = $($p.ParentProcessId)" -ErrorAction SilentlyContinue  # its parent
  }
  $repo = $Root.ToLower().Replace("/", "\")                       # this repository (PowerShell names ignore case:
  #                                                                 not $root, which would be the same as $Root)
  $mine = @($chain | Where-Object { (Proc-Text $_).Contains($repo) }).Count -gt 0
  if (-not $mine) {                                              # another program (or another copy of K1): leave it
    $who = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue  # someone else's program: never touch it ...
    # ... say which program holds the port
    Write-Host ("  !!  {0,-9} not stopped: port {1} is used by another program (pid {2}: {3})" -f $s, $port, $conn.OwningProcess, $who.ProcessName) -ForegroundColor Yellow
    return  # done
  }
  $top = $chain[-1]                                              # highest process of the service's own chain
  taskkill /PID $top.ProcessId /T /F | Out-Null                  # it and everything below it
  Stopped-Line $s ", found by port $port"  # "stopped" line in the service's log
  # tell the user how it was found
  Write-Host ("  ok  {0,-9} stopped (no pid file; found by port {1}, pid {2})" -f $s, $port, $top.ProcessId) -ForegroundColor Green
}

foreach ($s in $Services) {  # each service asked for
  # unknown name: say so and go on
  if ($s -notin @("agent", "backend", "frontend")) { Write-Host "unknown service '$s' (agent | backend | frontend)"; continue }
  if ($ByPortOnly) { Stop-ByPort $s; continue }                  # Git Bash already checked the pid files
  $dir = if (Test-Path (Join-Path $RunDir "$s.pid")) { $RunDir } else { $OldPidDir }   # older start-all: logs\.pids
  $pidFile = Join-Path $dir "$s.pid"  # the pid file
  $winFile = Join-Path $dir "$s.winpid"                        # written by start-all.sh under Git Bash
  # the Windows pid (Git Bash) or the pid
  $procId = if (Test-Path $winFile) { [int](Get-Content $winFile) } elseif (Test-Path $pidFile) { [int](Get-Content $pidFile) } else { $null }
  if (-not $procId -or -not (Get-Process -Id $procId -ErrorAction SilentlyContinue)) {  # no pid, or the process is gone
    Stop-ByPort $s                                             # no (live) pid: still running without a pid file?
  } else {  # the process runs
    taskkill /PID $procId /T /F | Out-Null                    # the service and every child process
    Stopped-Line $s ""  # "stopped" line in the service's log
    Write-Host ("  ok  {0,-9} stopped (pid {1})" -f $s, $procId) -ForegroundColor Green  # tell the user
  }
  # forget the pid files and the runner's output
  Remove-Item -Force -ErrorAction SilentlyContinue $pidFile, $winFile, (Join-Path $RunDir "$s.out")
}
