<#
=============================================================================
 start-all.ps1 - Windows PowerShell version of start-all.sh: start agent, backend and frontend at once

 Purpose : same behaviour as start-all.sh for people who do not use Git Bash:
             agent service  ai\        python -m agent_api   127.0.0.1:8110   logs\agent.log
             backend        backend\   python -m app         127.0.0.1:8010   logs\backend.log
             frontend       frontend\  next dev              127.0.0.1:3010   logs\frontend.log
           Logs are APPENDED (a "===== ... starting =====" line per start). Each service runs in a hidden
           window through tools\run_logged.py, which appends its output byte-for-byte and opens the log only for
           each write - so logs\ can be deleted while everything runs and comes back with the next line (or
           within FOLDER_CHECK_SECONDS, default 5, while a service is quiet). Pid files are in .run\.
           ai\data\ and backend\data\ can be deleted at any time as well: the agent service and the backend check
           them on every request and every FOLDER_CHECK_SECONDS and recreate them from ai\seed\ / backend\seed\.
           First run: creates .env (if missing) and AGENT_SERVICE_TOKEN (if empty), ai\.venv and backend\.venv
           with pip install -e, frontend\node_modules with npm ci, checks Ollama when .env uses it (a model that
           is not pulled is replaced by the best installed one for this run), and builds
           the index (vectors + knowledge graph) for the configured embedding model if needed.

 Usage   : .\start-all.ps1                     start everything
           .\start-all.ps1 -Follow             ... then follow the three logs; Ctrl+C stops everything
           .\start-all.ps1 backend frontend    start only some services
           .\start-all.ps1 -Status             show what is running
           .\start-all.ps1 -Prod               frontend as a production build
           .\start-all.ps1 -NoInstall          skip pip / npm
           .\start-all.ps1 -SkipChecks         skip the Ollama check
           .\stop-all.ps1                      stop everything
           If scripts are blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

 Used by : you in PowerShell (.\start-all.ps1), tasks.ps1 start; stop-all.ps1 is its counterpart.
 Outcome : agent, backend and frontend running in hidden windows, pids in .run\, logs in logs\; exit code 0 when
           every service asked for answers its health URL, 1 (with the reason) otherwise.
 Needs   : Python 3.10+ (python.org installer or the py launcher), Node.js 20.9+, Ollama when .env selects it.
 Note    : this script was written to mirror start-all.sh line by line; start-all.sh is the one exercised
           end-to-end in CI. If something here misbehaves, run .\start-all.sh from Git Bash instead.
=============================================================================
#>
[CmdletBinding()]
param(  # command-line parameters
  [Parameter(Position = 0, ValueFromRemainingArguments = $true)][string[]]$Services, # agent | backend | frontend
  [switch]$Follow,      # tail the logs afterwards
  [switch]$Prod,        # production build of the frontend
  [switch]$NoInstall,   # skip dependency installs
  [switch]$SkipChecks,  # skip the Ollama check
  [switch]$Status       # only report
)
# "Continue", not "Stop": Windows PowerShell 5.1 turns a native program's stderr into terminating errors under
# "Stop" (python/npm write progress to stderr). Failures are checked explicitly with exit codes and Die below.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot                                     # repository root
$Root = $PSScriptRoot  # the repository root (this script's folder)
$LogDir = Join-Path $Root "logs"                                # one log per service; LOG_DIR in .env may move it (below)
$Logs = "logs"                                                  # the log folder as shown in messages
$RunDir = Join-Path $Root ".run"                                # pid files for stop-all.ps1 (outside logs\ on purpose)
$OldPidDir = Join-Path $Root "logs\.pids"                       # where older versions kept them
$Runner = Join-Path $Root "tools\run_logged.py"                 # appends a service's output; recreates logs\ if deleted
function Ensure-Dirs { New-Item -ItemType Directory -Force -Path $LogDir, $RunDir | Out-Null }   # recreate if deleted
$Utf8 = New-Object System.Text.UTF8Encoding $false              # UTF-8 without BOM for our own log lines

# no services named: start all three
if (-not $Services -or $Services.Count -eq 0) { $Services = @("agent", "backend", "frontend") }
# a misspelt service name stops the script
foreach ($s in $Services) { if ($s -notin @("agent", "backend", "frontend")) { throw "unknown service '$s' (agent | backend | frontend)" } }
function Wants($name) { return $Services -contains $name }  # Wants <service>: true when that service was asked for

function Ok($m) { Write-Host "  ok  $m" -ForegroundColor Green }  # success line (green)
function Warn($m) { Write-Host "  !!  $m" -ForegroundColor Yellow }  # warning line (yellow)
function Info($m) { Write-Host "  ..  $m" }  # progress line
function Die($m) { Write-Host "  xx  $m" -ForegroundColor Red; exit 1 }  # error line (red), then stop
function Append($file, $text) { Ensure-Dirs; [System.IO.File]::AppendAllText($file, $text, $Utf8) }   # logs\ may be gone

# ----------------------------------------------------------------------------- .env
function New-Secret {   # 43 random URL-safe characters
  $bytes = New-Object byte[] 32  # 32 random bytes ...
  # ... from the operating system's secure generator ...
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  # ... as URL-safe base64 without padding
  return ([Convert]::ToBase64String($bytes)).Replace("+", "-").Replace("/", "_").TrimEnd("=")
}

if (-not (Test-Path ".env")) {  # first run: no .env yet
  Copy-Item ".env.example" ".env"  # start from the offline defaults
  Ok "created .env from .env.example (offline defaults - see env\ for other profiles)"  # tell the user
}
$envLines = Get-Content ".env"  # the .env lines
if (-not ($envLines -match '^AGENT_SERVICE_TOKEN=.+')) {        # empty or missing
  $tok = New-Secret  # a fresh random token
  # the line exists but is empty: fill it in
  if ($envLines -match '^AGENT_SERVICE_TOKEN=') { $envLines = $envLines -replace '^AGENT_SERVICE_TOKEN=.*$', "AGENT_SERVICE_TOKEN=$tok" }
  # no such line: append it with an explanation
  else { $envLines += @("", "# shared secret between backend and agent service (generated by start-all.ps1)", "AGENT_SERVICE_TOKEN=$tok") }
  [System.IO.File]::WriteAllLines((Join-Path $Root ".env"), [string[]]$envLines, $Utf8)  # write .env back (UTF-8 without BOM)
  Ok "generated AGENT_SERVICE_TOKEN in .env"  # tell the user
}
foreach ($line in (Get-Content ".env")) {                       # export KEY=VALUE unless already set
  if ($line -match '^\s*#' -or $line -notmatch '=') { continue }  # skip comments and lines without "="
  $k, $v = $line.Split("=", 2)  # KEY=VALUE split at the first "="
  $k = $k.Trim()  # no spaces around the key
  if ($k -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') { continue }  # only valid variable names
  if (-not (Test-Path "Env:$k")) { Set-Item -Path "Env:$k" -Value $v }  # the shell's own value wins over .env
}
# E <name> <default>: an environment variable, or the default when it is empty
function E($name, $default) { $v = [Environment]::GetEnvironmentVariable($name); if ([string]::IsNullOrEmpty($v)) { return $default } return $v }

# LOG_DIR from the shell or .env, relative to this repository. The logs always stay inside this repository: a folder
# outside it (an absolute path elsewhere, or ..\ climbing out) is ignored with a warning and logs\ is used.
$logSetting = (E "LOG_DIR" "logs").Replace("/", "\")
# relative -> below the repository
if (-not [System.IO.Path]::IsPathRooted($logSetting)) { $logSetting = Join-Path $Root $logSetting }
$LogDir = [System.IO.Path]::GetFullPath($logSetting)                     # absolute, normalised (.. resolved)
# outside the repository (or the repository itself)?
if (-not $LogDir.TrimEnd("\").StartsWith("$Root\", [System.StringComparison]::OrdinalIgnoreCase)) {
  Warn "LOG_DIR=$(E 'LOG_DIR' '') is outside this repository - ignored, the logs go to $Root\logs"  # say so ...
  $LogDir = Join-Path $Root "logs"                              # the default
}
$env:LOG_DIR = $LogDir                                          # the same folder for every tool started from here
# "logs" (relative to the repository) for messages
$Logs = if ($LogDir.StartsWith("$Root\", [System.StringComparison]::OrdinalIgnoreCase)) { $LogDir.Substring($Root.Length + 1) } else { $LogDir }
Ensure-Dirs                                                     # log folder and .run\

$AgentHost = E "AGENT_HOST" "127.0.0.1"; $AgentPort = E "AGENT_PORT" "8110"  # agent host and port
$BackendHost = E "BACKEND_HOST" "127.0.0.1"; $BackendPort = E "BACKEND_PORT" "8010"  # backend host and port
$FrontHost = E "FRONTEND_HOST" "127.0.0.1"; $FrontPort = E "FRONTEND_PORT" "3010"  # frontend host and port

# ----------------------------------------------------------------------------- helpers
function Read-Pid($name) {   # .run\<name>.pid, or logs\.pids\<name>.pid when an older start-all started it
  # .run\ first, then the old logs\.pids\
  foreach ($d in @($RunDir, $OldPidDir)) { $f = Join-Path $d "$name.pid"; if (Test-Path $f) { return [int](Get-Content $f) } }
  return $null  # no pid file
}
# Pid-Alive <pid>: true when that process exists
function Pid-Alive($procId) { return ($procId -and (Get-Process -Id $procId -ErrorAction SilentlyContinue)) }
function Http-Ok($url) {  # Http-Ok <url>: true when the URL answers 2xx within 3 s
  # one request
  try { $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3; return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300) }
  catch { return $false }  # refused, timeout or HTTP error
}
function Port-Busy($h, $p) {  # Port-Busy <host> <port>: true when something accepts connections there
  $c = New-Object System.Net.Sockets.TcpClient  # a TCP client
  # connected within half a second = busy
  try { return $c.ConnectAsync($h, [int]$p).Wait(500) } catch { return $false } finally { $c.Dispose() }
}
function Busy-Msg($port, $setting) {   # what to do when a port is taken
  # message when the port is taken: maybe K1 is still running ...
  return ("port $port is already in use. If K1 is still running from an earlier start (for example its pid files were`r`n" +
          # ... stop-all finds it by its port ...
          "      deleted with logs\), run .\stop-all.ps1 first - it finds K1 services by their port. Otherwise stop that`r`n" +
          "      program or change $setting in .env")  # ... or change the port setting
}
function Rotate($name) {  # Rotate <name>: start a new log when the current one is above LOG_MAX_MB
  Ensure-Dirs; $f = Join-Path $LogDir "$name.log"; $max = [int](E "LOG_MAX_MB" "20") * 1MB  # log path and size limit
  if ((Test-Path $f) -and ((Get-Item $f).Length -gt $max)) { Move-Item -Force $f "$f.1" }  # too big: keep it as <name>.log.1
}
# Banner <name>: one "starting" line per start in the service's log
function Banner($name) { Append (Join-Path $LogDir "$name.log") ("`r`n===== {0} {1} starting (start-all.ps1) =====`r`n" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $name) }

function Run-Logged($name, $dir, $command) {   # run and wait; output appended to logs\<name>.log; returns exit code
  Ensure-Dirs; $log = Join-Path $LogDir "$name.log"  # the log of this step
  # ( ... ) groups "a && b" so the redirection covers both commands, not only the last one
  $p = Start-Process -FilePath "cmd.exe" -ArgumentList "/s /c `"($command) >> `"$log`" 2>&1`"" -WorkingDirectory $dir -WindowStyle Hidden -Wait -PassThru
  return $p.ExitCode  # -> the command's exit code
}
function Start-Bg($name, $dir, $command) {    # start in a hidden window; output appended to logs\<name>.log
  Ensure-Dirs; $log = Join-Path $LogDir "$name.log"  # the service's log
  if ($SysPy) {   # through the log runner: logs\ can be deleted while the service runs and comes back
    # through the log runner: a deleted logs\ comes back with the next line
    $line = "$($SysPy -join ' ') `"$Runner`" `"$log`" -- $command"
  } else {        # no Python (frontend started alone): plain redirection, recreated on the next start
    $line = "$command >> `"$log`" 2>&1"  # no Python: plain redirection
  }
  # a hidden cmd.exe runs the service in the background
  $p = Start-Process -FilePath "cmd.exe" -ArgumentList "/s /c `"$line`"" -WorkingDirectory $dir -WindowStyle Hidden -PassThru
  Set-Content -Path (Join-Path $RunDir "$name.pid") -Value $p.Id   # cmd.exe pid; stop-all.ps1 kills its whole tree
  Set-Content -Path (Join-Path $RunDir "log-dir") -Value $LogDir    # this run's log folder (stop-all, e2e\*.py)
  # forget pid files of an older version
  Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $OldPidDir "$name.pid"), (Join-Path $OldPidDir "$name.winpid")
}
# Wait-Healthy <name> <url> <secs>: wait for the health URL; stop with the log's end when the service dies
function Wait-Healthy($name, $url, $secs) {
  $procId = Read-Pid $name  # its pid
  for ($i = 0; $i -lt $secs; $i++) {  # try once a second
    if (Http-Ok $url) { Ok ("{0,-9} is up   {1}" -f $name, $url); return }  # answered: done
    if (-not (Pid-Alive $procId)) {  # the process ended while starting
      Warn "$name stopped while starting - last lines of $Logs\$name.log:"  # show why ...
      # ... the last 25 lines of its log, indented
      Get-Content (Join-Path $LogDir "$name.log") -Tail 25 -ErrorAction SilentlyContinue | ForEach-Object { "      $_" }
      Die "$name did not start"  # stop
    }
    Start-Sleep -Seconds 1  # wait a second and try again
  }
  Die "$name did not answer $url within ${secs}s - see $Logs\$name.log"  # still no answer after secs seconds
}

# ----------------------------------------------------------------------------- status
if ($Status) {
  foreach ($s in @("agent", "backend", "frontend")) {  # each service in turn
    $procId = Read-Pid $s  # from .run\<service>.pid
    # its health URL (the frontend: the sign-in page)
    $url = @{ agent = "http://${AgentHost}:$AgentPort/health"; backend = "http://${BackendHost}:$BackendPort/health"; frontend = "http://${FrontHost}:$FrontPort/login" }[$s]
    # running and answering
    if ((Pid-Alive $procId) -and (Http-Ok $url)) { Ok ("{0,-9} running  pid {1}  log {2}\{0}.log" -f $s, $procId, $Logs) }
    # running but not answering (yet)
    elseif (Pid-Alive $procId) { Warn ("{0,-9} starting or unhealthy  pid {1}" -f $s, $procId) }
    else { Write-Host ("  --  {0,-9} stopped" -f $s) }  # not running
  }
  exit 0  # -Status only reports
}

# what will start and where the logs go
Write-Host "K1 - starting: $($Services -join ' ')   (logs in $Logs\, stop with .\stop-all.ps1)" -ForegroundColor White

# ---- Python 3.10+ and Node.js 20.9+
$SysPy = $null
foreach ($cand in @(@("py", "-3"), @("python"), @("python3"))) {  # the first Python 3.10+ found: py -3, python, python3
  $exe = $cand[0]; $args0 = @($cand | Select-Object -Skip 1)  # program and its arguments
  if (Get-Command $exe -ErrorAction SilentlyContinue) {  # installed?
    & $exe @args0 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null  # the version check runs that Python
    if ($LASTEXITCODE -eq 0) { $SysPy = $cand; break }  # found
  }
}
# the agent and the backend need Python
if (((Wants "agent") -or (Wants "backend")) -and -not $SysPy) { Die "Python 3.10 or newer is needed (install from python.org, tick 'Add to PATH')" }
if (Wants "frontend") {  # the frontend needs Node.js
  # not installed
  if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Die "Node.js 20.9+ is needed for the frontend - https://nodejs.org" }
  $nv = (node --version).TrimStart("v").Split(".")  # major.minor.patch
  # Next.js 16 needs Node 20.9 or newer
  if ([int]$nv[0] -lt 20 -or ([int]$nv[0] -eq 20 -and [int]$nv[1] -lt 9)) { Die "Node.js $(node --version) is too old for Next.js 16; install 20.9 or newer" }
}

# ---- dependencies (stamp file remembers what was installed)
function Setup-Python($dir, $extras) {
  $py = Join-Path $Root "$dir\.venv\Scripts\python.exe"  # the venv's Python
  $stamp = Join-Path $Root "$dir\.venv\.k1-installed"  # the "installed" stamp
  # a hash of pyproject.toml + the extras: a change means reinstall
  $want = (Get-FileHash (Join-Path $Root "$dir\pyproject.toml") -Algorithm SHA256).Hash.Substring(0, 16) + "-$extras"
  if (-not (Test-Path $py)) {  # no virtual environment yet
    Info "creating $dir\.venv"  # tell the user
    $exe = $SysPy[0]; $a = @($SysPy | Select-Object -Skip 1)  # the system Python and its arguments
    & $exe @a -m venv (Join-Path $Root "$dir\.venv") | Out-Null   # Out-Null: keep the function's return value clean
    if ($LASTEXITCODE -ne 0) { Die "could not create $dir\.venv" }  # venv creation failed
  }
  $current = if (Test-Path $stamp) { Get-Content $stamp } else { "" }  # what was installed last time
  if (-not $NoInstall -and $current -ne $want) {  # dependencies changed (or never installed)
    $name = if ($dir -eq "ai") { "agent" } else { $dir }  # the log is named after the service (ai -> agent)
    # tell the user where the output goes
    Info "installing $dir dependencies (first run takes a few minutes; output in $Logs\$name.log)"
    # a header line in the log
    Append (Join-Path $LogDir "$name.log") ("`r`n===== {0} installing {1}[{2}] =====`r`n" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $dir, $extras)
    # upgrade pip, then install the folder as a package with its extras
    $code = Run-Logged $name $Root "`"$py`" -m pip install --upgrade pip && `"$py`" -m pip install -e `"$dir[$extras]`""
    if ($code -ne 0) { Die "pip install failed for $dir - see $Logs\$name.log" }  # stop with where to look when it fails
    Set-Content -Path $stamp -Value $want  # remember what was installed
    Ok "$dir dependencies installed"  # tell the user
  }
  return $py  # -> the venv's Python
}

if (Wants "agent") {  # the agent service
  $extras = "ollama,openai,anthropic,mongo,sqlite,dev"    # every provider in env\ profiles + tests
  # local Hugging Face embeddings need the hf extra
  if ((E "EMBEDDING_PROVIDER" "hash") -eq "sentence_transformers") { $extras += ",hf" }
  if (E "OTEL_ENDPOINT" "") { $extras += ",otel" }  # tracing needs the otel extra
  $AiPy = Setup-Python "ai" $extras  # its venv
}
if (Wants "backend") { $BackendPy = Setup-Python "backend" "dev" }  # the backend's venv (with its test tools)

if ((Wants "frontend") -and -not $NoInstall) {  # the frontend's node_modules
  $stamp = Join-Path $Root "frontend\node_modules\.k1-installed"  # stamp file
  # a hash of package-lock.json
  $want = (Get-FileHash (Join-Path $Root "frontend\package-lock.json") -Algorithm SHA256).Hash.Substring(0, 16)
  $current = if (Test-Path $stamp) { Get-Content $stamp } else { "" }  # what was installed last time
  if ($current -ne $want) {  # the lock file changed (or never installed)
    Info "installing frontend dependencies (npm ci; output in $Logs\frontend.log)"  # tell the user
    # npm ci: exactly the versions of package-lock.json
    if ((Run-Logged "frontend" (Join-Path $Root "frontend") "npm.cmd ci --no-audit --no-fund") -ne 0) { Die "npm ci failed - see $Logs\frontend.log" }
    Set-Content -Path $stamp -Value $want  # remember what was installed
    Ok "frontend dependencies installed"  # tell the user
  }
}

# ---- Ollama: running? Use the configured models, or the best installed ones (env\pick_ollama_models.py)
$usesOllama = ((E "LLM_PROVIDER" "fake") -eq "ollama") -or ((E "EMBEDDING_PROVIDER" "hash") -eq "ollama")
if ((Wants "agent") -and -not $SkipChecks -and $usesOllama) {  # the agent uses Ollama: check the models first
  $ollama = (E "OLLAMA_BASE_URL" "http://localhost:11434").TrimEnd("/")  # where Ollama listens
  # ask env\pick_ollama_models.py which installed models to use (the configured ones, or a fallback)
  $pick = & $AiPy (Join-Path $Root "env\pick_ollama_models.py") $ollama (E "LLM_PROVIDER" "fake") (E "LLM_MODEL" "qwen3:8b") `
            (E "EMBEDDING_PROVIDER" "hash") (E "EMBEDDING_MODEL" "nomic-embed-text") (E "EMBEDDING_DIM" "768") (E "LLM_MODEL_SMALL" "")
  foreach ($line in @($pick)) {                     # KEY=VALUE lines from the picker
    # Ollama does not answer: stop with what to do
    if ($line -eq "ERROR=unreachable") { Die "Ollama is not answering at $ollama. Start the Ollama app (or run: ollama serve), then run this script again. Or switch to the offline profile: py env\apply.py offline" }
    elseif ($line -like "NOTE=*") { Warn $line.Substring(5) }                  # a substitution to know about
    # a setting to use for this run (environment only, not written to .env)
    elseif ($line -match '^(LLM_PROVIDER|LLM_MODEL|LLM_MODEL_SMALL|EMBEDDING_PROVIDER|EMBEDDING_MODEL|EMBEDDING_DIM)=(.*)$') {
      Set-Item -Path "Env:$($Matches[1])" -Value $Matches[2]                    # this run only; .env is not changed
    }
  }
  # how to describe the chat model
  $chat = if ((E "LLM_PROVIDER" "") -eq "fake") { "built-in offline model" } else { "$(E 'LLM_PROVIDER' ''):$(E 'LLM_MODEL' '')" }
  # how to describe the embeddings
  $emb = if ((E "EMBEDDING_PROVIDER" "") -eq "hash") { "offline hash embeddings" } else { "$(E 'EMBEDDING_PROVIDER' ''):$(E 'EMBEDDING_MODEL' '')" }
  Ok "models: chat $chat, embeddings $emb ($(E 'EMBEDDING_DIM' '') dims)"  # one line: which models this run uses
}

# ---- agent service
if (Wants "agent") {
  if (Pid-Alive (Read-Pid "agent")) { Ok "agent already running (pid $(Read-Pid 'agent'))" }  # already running: nothing to do
  else {  # not running yet
    # the port is taken by something else: stop with advice
    if (Port-Busy $AgentHost $AgentPort) { Die (Busy-Msg $AgentPort "AGENT_PORT (and AGENT_URL)") }
    Rotate "agent"; Banner "agent"  # new log file if too big, then the "starting" line
    # the index is checked (and built if needed) before the agent starts
    Info "index: checking vectors + knowledge graph for $(E 'EMBEDDING_PROVIDER' 'hash'):$(E 'EMBEDDING_MODEL' '') ($Logs\agent.log)"
    # build or update the vectors and the knowledge graph (only what changed)
    if ((Run-Logged "agent" (Join-Path $Root "ai") "`"$AiPy`" -m scripts.ingest_knowledge --if-needed") -ne 0) { Die "building the index (vectors + knowledge graph) failed - see the end of $Logs\agent.log" }
    Start-Bg "agent" (Join-Path $Root "ai") "`"$AiPy`" -m agent_api"  # start the agent service in the background
    Wait-Healthy "agent" "http://${AgentHost}:$AgentPort/health" 60  # wait up to 60 s for /health
  }
}

# ---- backend
if (Wants "backend") {
  # already running: nothing to do
  if (Pid-Alive (Read-Pid "backend")) { Ok "backend already running (pid $(Read-Pid 'backend'))" }
  else {  # not running yet
    # the port is taken by something else: stop with advice
    if (Port-Busy $BackendHost $BackendPort) { Die (Busy-Msg $BackendPort "BACKEND_PORT (and BACKEND_URL)") }
    Rotate "backend"; Banner "backend"  # new log file if too big, then the "starting" line
    Start-Bg "backend" (Join-Path $Root "backend") "`"$BackendPy`" -m app"  # start the backend in the background
    Wait-Healthy "backend" "http://${BackendHost}:$BackendPort/health" 60  # wait up to 60 s for /health
  }
}

# ---- frontend
if (Wants "frontend") {
  # already running: nothing to do
  if (Pid-Alive (Read-Pid "frontend")) { Ok "frontend already running (pid $(Read-Pid 'frontend'))" }
  else {  # not running yet
    # the port is taken by something else: stop with advice
    if (Port-Busy $FrontHost $FrontPort) { Die (Busy-Msg $FrontPort "FRONTEND_PORT") }
    Rotate "frontend"; Banner "frontend"  # new log file if too big, then the "starting" line
    $env:BACKEND_URL = E "BACKEND_URL" "http://127.0.0.1:$BackendPort"   # read by the /api proxy
    $env:NEXT_TELEMETRY_DISABLED = "1"                                   # no usage pings
    $env:NO_COLOR = "1"                                                  # plain text in logs\frontend.log
    $fe = Join-Path $Root "frontend"  # the frontend folder
    if ($Prod) {  # -Prod: optimised build
      Info "building the frontend (next build; output in $Logs\frontend.log)"  # tell the user
      # next build
      if ((Run-Logged "frontend" $fe "npm.cmd run build") -ne 0) { Die "next build failed - see $Logs\frontend.log" }
      Start-Bg "frontend" $fe "npm.cmd run start -- --hostname $FrontHost --port $FrontPort"  # serve the build
    } else {  # default
      Start-Bg "frontend" $fe "npm.cmd run dev -- --hostname $FrontHost --port $FrontPort"  # the development server (hot reload)
    }
    Wait-Healthy "frontend" "http://${FrontHost}:$FrontPort/login" 120   # first dev compile can take ~20 s
  }
}

Write-Host ""  # an empty line
# where to open K1 and what to try first
Write-Host "K1 is running.  Open http://${FrontHost}:$FrontPort  (sign in as carol, then as erin, and ask the same question; frank is the admin)" -ForegroundColor White
Write-Host "  logs:   Get-Content $Logs\agent.log, $Logs\backend.log, $Logs\frontend.log -Wait -Tail 5"  # how to follow the logs
Write-Host "  status: .\start-all.ps1 -Status      stop: .\stop-all.ps1"  # how to check and stop

if ($Follow) {   # print new lines of every log until Ctrl+C, then stop everything
  $pos = @{}  # per service: how much of its log was already shown
  # start at the current end of each log
  foreach ($s in $Services) { $f = Join-Path $LogDir "$s.log"; $pos[$s] = if (Test-Path $f) { (Get-Item $f).Length } else { 0 } }
  try {  # Ctrl+C ends the loop (finally runs)
    while ($true) {  # until Ctrl+C
      foreach ($s in $Services) {  # each log
        $f = Join-Path $LogDir "$s.log"  # its path
        if (-not (Test-Path $f)) { continue }  # deleted: it comes back with the next line
        $len = (Get-Item $f).Length  # its size now
        if ($len -lt $pos[$s]) { $pos[$s] = 0 }                    # deleted and recreated (or rotated): start over
        if ($len -gt $pos[$s]) {  # grew: show the new part
          $fs = [System.IO.File]::Open($f, "Open", "Read", "ReadWrite")  # open for reading while the service keeps writing
          # jump to where we stopped and print the rest
          try { [void]$fs.Seek($pos[$s], "Begin"); $sr = New-Object System.IO.StreamReader($fs); Write-Host -NoNewline $sr.ReadToEnd() }
          finally { $fs.Dispose() }  # release the file
          $pos[$s] = $len  # remember the new end
        }
      }
      Start-Sleep -Milliseconds 500  # twice a second
    }
  } finally {  # Ctrl+C: stop the services too
    Write-Host ""  # an empty line
    & (Join-Path $Root "stop-all.ps1") @Services  # stop-all.ps1 for the same services
  }
}
