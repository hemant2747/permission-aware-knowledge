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

 Needs   : Python 3.10+ (python.org installer or the py launcher), Node.js 20.9+, Ollama when .env selects it.
 Note    : this script was written to mirror start-all.sh line by line; start-all.sh is the one exercised
           end-to-end in CI. If something here misbehaves, run .\start-all.sh from Git Bash instead.
=============================================================================
#>
[CmdletBinding()]
param(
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
$Root = $PSScriptRoot
$LogDir = Join-Path $Root "logs"                                # one log per service; LOG_DIR in .env may move it (below)
$Logs = "logs"                                                  # the log folder as shown in messages
$RunDir = Join-Path $Root ".run"                                # pid files for stop-all.ps1 (outside logs\ on purpose)
$OldPidDir = Join-Path $Root "logs\.pids"                       # where older versions kept them
$Runner = Join-Path $Root "tools\run_logged.py"                 # appends a service's output; recreates logs\ if deleted
function Ensure-Dirs { New-Item -ItemType Directory -Force -Path $LogDir, $RunDir | Out-Null }   # recreate if deleted
$Utf8 = New-Object System.Text.UTF8Encoding $false              # UTF-8 without BOM for our own log lines

if (-not $Services -or $Services.Count -eq 0) { $Services = @("agent", "backend", "frontend") }
foreach ($s in $Services) { if ($s -notin @("agent", "backend", "frontend")) { throw "unknown service '$s' (agent | backend | frontend)" } }
function Wants($name) { return $Services -contains $name }

function Ok($m) { Write-Host "  ok  $m" -ForegroundColor Green }
function Warn($m) { Write-Host "  !!  $m" -ForegroundColor Yellow }
function Info($m) { Write-Host "  ..  $m" }
function Die($m) { Write-Host "  xx  $m" -ForegroundColor Red; exit 1 }
function Append($file, $text) { Ensure-Dirs; [System.IO.File]::AppendAllText($file, $text, $Utf8) }   # logs\ may be gone

# ----------------------------------------------------------------------------- .env
function New-Secret {   # 43 random URL-safe characters
  $bytes = New-Object byte[] 32
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  return ([Convert]::ToBase64String($bytes)).Replace("+", "-").Replace("/", "_").TrimEnd("=")
}

if (-not (Test-Path ".env")) {
  Copy-Item ".env.example" ".env"
  Ok "created .env from .env.example (offline defaults - see env\ for other profiles)"
}
$envLines = Get-Content ".env"
if (-not ($envLines -match '^AGENT_SERVICE_TOKEN=.+')) {        # empty or missing
  $tok = New-Secret
  if ($envLines -match '^AGENT_SERVICE_TOKEN=') { $envLines = $envLines -replace '^AGENT_SERVICE_TOKEN=.*$', "AGENT_SERVICE_TOKEN=$tok" }
  else { $envLines += @("", "# shared secret between backend and agent service (generated by start-all.ps1)", "AGENT_SERVICE_TOKEN=$tok") }
  [System.IO.File]::WriteAllLines((Join-Path $Root ".env"), [string[]]$envLines, $Utf8)
  Ok "generated AGENT_SERVICE_TOKEN in .env"
}
foreach ($line in (Get-Content ".env")) {                       # export KEY=VALUE unless already set
  if ($line -match '^\s*#' -or $line -notmatch '=') { continue }
  $k, $v = $line.Split("=", 2)
  $k = $k.Trim()
  if ($k -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') { continue }
  if (-not (Test-Path "Env:$k")) { Set-Item -Path "Env:$k" -Value $v }
}
function E($name, $default) { $v = [Environment]::GetEnvironmentVariable($name); if ([string]::IsNullOrEmpty($v)) { return $default } return $v }

# LOG_DIR from the shell or .env, relative to this repository. The logs always stay inside this repository: a folder
# outside it (an absolute path elsewhere, or ..\ climbing out) is ignored with a warning and logs\ is used.
$logSetting = (E "LOG_DIR" "logs").Replace("/", "\")
if (-not [System.IO.Path]::IsPathRooted($logSetting)) { $logSetting = Join-Path $Root $logSetting }
$LogDir = [System.IO.Path]::GetFullPath($logSetting)                     # absolute, normalised (.. resolved)
if (-not $LogDir.TrimEnd("\").StartsWith("$Root\", [System.StringComparison]::OrdinalIgnoreCase)) {
  Warn "LOG_DIR=$(E 'LOG_DIR' '') is outside this repository - ignored, the logs go to $Root\logs"
  $LogDir = Join-Path $Root "logs"                              # the default
}
$env:LOG_DIR = $LogDir                                          # the same folder for every tool started from here
$Logs = if ($LogDir.StartsWith("$Root\", [System.StringComparison]::OrdinalIgnoreCase)) { $LogDir.Substring($Root.Length + 1) } else { $LogDir }
Ensure-Dirs                                                     # log folder and .run\

$AgentHost = E "AGENT_HOST" "127.0.0.1"; $AgentPort = E "AGENT_PORT" "8110"
$BackendHost = E "BACKEND_HOST" "127.0.0.1"; $BackendPort = E "BACKEND_PORT" "8010"
$FrontHost = E "FRONTEND_HOST" "127.0.0.1"; $FrontPort = E "FRONTEND_PORT" "3010"

# ----------------------------------------------------------------------------- helpers
function Read-Pid($name) {   # .run\<name>.pid, or logs\.pids\<name>.pid when an older start-all started it
  foreach ($d in @($RunDir, $OldPidDir)) { $f = Join-Path $d "$name.pid"; if (Test-Path $f) { return [int](Get-Content $f) } }
  return $null
}
function Pid-Alive($procId) { return ($procId -and (Get-Process -Id $procId -ErrorAction SilentlyContinue)) }
function Http-Ok($url) {
  try { $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3; return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300) }
  catch { return $false }
}
function Port-Busy($h, $p) {
  $c = New-Object System.Net.Sockets.TcpClient
  try { return $c.ConnectAsync($h, [int]$p).Wait(500) } catch { return $false } finally { $c.Dispose() }
}
function Busy-Msg($port, $setting) {   # what to do when a port is taken
  return ("port $port is already in use. If K1 is still running from an earlier start (for example its pid files were`r`n" +
          "      deleted with logs\), run .\stop-all.ps1 first - it finds K1 services by their port. Otherwise stop that`r`n" +
          "      program or change $setting in .env")
}
function Rotate($name) {
  Ensure-Dirs; $f = Join-Path $LogDir "$name.log"; $max = [int](E "LOG_MAX_MB" "20") * 1MB
  if ((Test-Path $f) -and ((Get-Item $f).Length -gt $max)) { Move-Item -Force $f "$f.1" }
}
function Banner($name) { Append (Join-Path $LogDir "$name.log") ("`r`n===== {0} {1} starting (start-all.ps1) =====`r`n" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $name) }

function Run-Logged($name, $dir, $command) {   # run and wait; output appended to logs\<name>.log; returns exit code
  Ensure-Dirs; $log = Join-Path $LogDir "$name.log"
  # ( ... ) groups "a && b" so the redirection covers both commands, not only the last one
  $p = Start-Process -FilePath "cmd.exe" -ArgumentList "/s /c `"($command) >> `"$log`" 2>&1`"" -WorkingDirectory $dir -WindowStyle Hidden -Wait -PassThru
  return $p.ExitCode
}
function Start-Bg($name, $dir, $command) {    # start in a hidden window; output appended to logs\<name>.log
  Ensure-Dirs; $log = Join-Path $LogDir "$name.log"
  if ($SysPy) {   # through the log runner: logs\ can be deleted while the service runs and comes back
    $line = "$($SysPy -join ' ') `"$Runner`" `"$log`" -- $command"
  } else {        # no Python (frontend started alone): plain redirection, recreated on the next start
    $line = "$command >> `"$log`" 2>&1"
  }
  $p = Start-Process -FilePath "cmd.exe" -ArgumentList "/s /c `"$line`"" -WorkingDirectory $dir -WindowStyle Hidden -PassThru
  Set-Content -Path (Join-Path $RunDir "$name.pid") -Value $p.Id   # cmd.exe pid; stop-all.ps1 kills its whole tree
  Set-Content -Path (Join-Path $RunDir "log-dir") -Value $LogDir    # this run's log folder (stop-all, e2e\*.py)
  Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $OldPidDir "$name.pid"), (Join-Path $OldPidDir "$name.winpid")
}
function Wait-Healthy($name, $url, $secs) {
  $procId = Read-Pid $name
  for ($i = 0; $i -lt $secs; $i++) {
    if (Http-Ok $url) { Ok ("{0,-9} is up   {1}" -f $name, $url); return }
    if (-not (Pid-Alive $procId)) {
      Warn "$name stopped while starting - last lines of $Logs\$name.log:"
      Get-Content (Join-Path $LogDir "$name.log") -Tail 25 -ErrorAction SilentlyContinue | ForEach-Object { "      $_" }
      Die "$name did not start"
    }
    Start-Sleep -Seconds 1
  }
  Die "$name did not answer $url within ${secs}s - see $Logs\$name.log"
}

# ----------------------------------------------------------------------------- status
if ($Status) {
  foreach ($s in @("agent", "backend", "frontend")) {
    $procId = Read-Pid $s
    $url = @{ agent = "http://${AgentHost}:$AgentPort/health"; backend = "http://${BackendHost}:$BackendPort/health"; frontend = "http://${FrontHost}:$FrontPort/login" }[$s]
    if ((Pid-Alive $procId) -and (Http-Ok $url)) { Ok ("{0,-9} running  pid {1}  log {2}\{0}.log" -f $s, $procId, $Logs) }
    elseif (Pid-Alive $procId) { Warn ("{0,-9} starting or unhealthy  pid {1}" -f $s, $procId) }
    else { Write-Host ("  --  {0,-9} stopped" -f $s) }
  }
  exit 0
}

Write-Host "K1 - starting: $($Services -join ' ')   (logs in $Logs\, stop with .\stop-all.ps1)" -ForegroundColor White

# ---- Python 3.10+ and Node.js 20.9+
$SysPy = $null
foreach ($cand in @(@("py", "-3"), @("python"), @("python3"))) {
  $exe = $cand[0]; $args0 = @($cand | Select-Object -Skip 1)
  if (Get-Command $exe -ErrorAction SilentlyContinue) {
    & $exe @args0 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
    if ($LASTEXITCODE -eq 0) { $SysPy = $cand; break }
  }
}
if (((Wants "agent") -or (Wants "backend")) -and -not $SysPy) { Die "Python 3.10 or newer is needed (install from python.org, tick 'Add to PATH')" }
if (Wants "frontend") {
  if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Die "Node.js 20.9+ is needed for the frontend - https://nodejs.org" }
  $nv = (node --version).TrimStart("v").Split(".")
  if ([int]$nv[0] -lt 20 -or ([int]$nv[0] -eq 20 -and [int]$nv[1] -lt 9)) { Die "Node.js $(node --version) is too old for Next.js 16; install 20.9 or newer" }
}

# ---- dependencies (stamp file remembers what was installed)
function Setup-Python($dir, $extras) {
  $py = Join-Path $Root "$dir\.venv\Scripts\python.exe"
  $stamp = Join-Path $Root "$dir\.venv\.k1-installed"
  $want = (Get-FileHash (Join-Path $Root "$dir\pyproject.toml") -Algorithm SHA256).Hash.Substring(0, 16) + "-$extras"
  if (-not (Test-Path $py)) {
    Info "creating $dir\.venv"
    $exe = $SysPy[0]; $a = @($SysPy | Select-Object -Skip 1)
    & $exe @a -m venv (Join-Path $Root "$dir\.venv") | Out-Null   # Out-Null: keep the function's return value clean
    if ($LASTEXITCODE -ne 0) { Die "could not create $dir\.venv" }
  }
  $current = if (Test-Path $stamp) { Get-Content $stamp } else { "" }
  if (-not $NoInstall -and $current -ne $want) {
    $name = if ($dir -eq "ai") { "agent" } else { $dir }
    Info "installing $dir dependencies (first run takes a few minutes; output in $Logs\$name.log)"
    Append (Join-Path $LogDir "$name.log") ("`r`n===== {0} installing {1}[{2}] =====`r`n" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $dir, $extras)
    $code = Run-Logged $name $Root "`"$py`" -m pip install --upgrade pip && `"$py`" -m pip install -e `"$dir[$extras]`""
    if ($code -ne 0) { Die "pip install failed for $dir - see $Logs\$name.log" }
    Set-Content -Path $stamp -Value $want
    Ok "$dir dependencies installed"
  }
  return $py
}

if (Wants "agent") {
  $extras = "ollama,openai,anthropic,mongo,sqlite,dev"    # every provider in env\ profiles + tests
  if ((E "EMBEDDING_PROVIDER" "hash") -eq "sentence_transformers") { $extras += ",hf" }
  if (E "OTEL_ENDPOINT" "") { $extras += ",otel" }
  $AiPy = Setup-Python "ai" $extras
}
if (Wants "backend") { $BackendPy = Setup-Python "backend" "dev" }

if ((Wants "frontend") -and -not $NoInstall) {
  $stamp = Join-Path $Root "frontend\node_modules\.k1-installed"
  $want = (Get-FileHash (Join-Path $Root "frontend\package-lock.json") -Algorithm SHA256).Hash.Substring(0, 16)
  $current = if (Test-Path $stamp) { Get-Content $stamp } else { "" }
  if ($current -ne $want) {
    Info "installing frontend dependencies (npm ci; output in $Logs\frontend.log)"
    if ((Run-Logged "frontend" (Join-Path $Root "frontend") "npm.cmd ci --no-audit --no-fund") -ne 0) { Die "npm ci failed - see $Logs\frontend.log" }
    Set-Content -Path $stamp -Value $want
    Ok "frontend dependencies installed"
  }
}

# ---- Ollama: running? Use the configured models, or the best installed ones (env\pick_ollama_models.py)
$usesOllama = ((E "LLM_PROVIDER" "fake") -eq "ollama") -or ((E "EMBEDDING_PROVIDER" "hash") -eq "ollama")
if ((Wants "agent") -and -not $SkipChecks -and $usesOllama) {
  $ollama = (E "OLLAMA_BASE_URL" "http://localhost:11434").TrimEnd("/")
  $pick = & $AiPy (Join-Path $Root "env\pick_ollama_models.py") $ollama (E "LLM_PROVIDER" "fake") (E "LLM_MODEL" "qwen3:8b") `
            (E "EMBEDDING_PROVIDER" "hash") (E "EMBEDDING_MODEL" "nomic-embed-text") (E "EMBEDDING_DIM" "768") (E "LLM_MODEL_SMALL" "")
  foreach ($line in @($pick)) {                     # KEY=VALUE lines from the picker
    if ($line -eq "ERROR=unreachable") { Die "Ollama is not answering at $ollama. Start the Ollama app (or run: ollama serve), then run this script again. Or switch to the offline profile: py env\apply.py offline" }
    elseif ($line -like "NOTE=*") { Warn $line.Substring(5) }                  # a substitution to know about
    elseif ($line -match '^(LLM_PROVIDER|LLM_MODEL|LLM_MODEL_SMALL|EMBEDDING_PROVIDER|EMBEDDING_MODEL|EMBEDDING_DIM)=(.*)$') {
      Set-Item -Path "Env:$($Matches[1])" -Value $Matches[2]                    # this run only; .env is not changed
    }
  }
  $chat = if ((E "LLM_PROVIDER" "") -eq "fake") { "built-in offline model" } else { "$(E 'LLM_PROVIDER' ''):$(E 'LLM_MODEL' '')" }
  $emb = if ((E "EMBEDDING_PROVIDER" "") -eq "hash") { "offline hash embeddings" } else { "$(E 'EMBEDDING_PROVIDER' ''):$(E 'EMBEDDING_MODEL' '')" }
  Ok "models: chat $chat, embeddings $emb ($(E 'EMBEDDING_DIM' '') dims)"
}

# ---- agent service
if (Wants "agent") {
  if (Pid-Alive (Read-Pid "agent")) { Ok "agent already running (pid $(Read-Pid 'agent'))" }
  else {
    if (Port-Busy $AgentHost $AgentPort) { Die (Busy-Msg $AgentPort "AGENT_PORT (and AGENT_URL)") }
    Rotate "agent"; Banner "agent"
    Info "index: checking vectors + knowledge graph for $(E 'EMBEDDING_PROVIDER' 'hash'):$(E 'EMBEDDING_MODEL' '') ($Logs\agent.log)"
    if ((Run-Logged "agent" (Join-Path $Root "ai") "`"$AiPy`" -m scripts.ingest_knowledge --if-needed") -ne 0) { Die "building the index (vectors + knowledge graph) failed - see the end of $Logs\agent.log" }
    Start-Bg "agent" (Join-Path $Root "ai") "`"$AiPy`" -m agent_api"
    Wait-Healthy "agent" "http://${AgentHost}:$AgentPort/health" 60
  }
}

# ---- backend
if (Wants "backend") {
  if (Pid-Alive (Read-Pid "backend")) { Ok "backend already running (pid $(Read-Pid 'backend'))" }
  else {
    if (Port-Busy $BackendHost $BackendPort) { Die (Busy-Msg $BackendPort "BACKEND_PORT (and BACKEND_URL)") }
    Rotate "backend"; Banner "backend"
    Start-Bg "backend" (Join-Path $Root "backend") "`"$BackendPy`" -m app"
    Wait-Healthy "backend" "http://${BackendHost}:$BackendPort/health" 60
  }
}

# ---- frontend
if (Wants "frontend") {
  if (Pid-Alive (Read-Pid "frontend")) { Ok "frontend already running (pid $(Read-Pid 'frontend'))" }
  else {
    if (Port-Busy $FrontHost $FrontPort) { Die (Busy-Msg $FrontPort "FRONTEND_PORT") }
    Rotate "frontend"; Banner "frontend"
    $env:BACKEND_URL = E "BACKEND_URL" "http://127.0.0.1:$BackendPort"   # read by the /api proxy
    $env:NEXT_TELEMETRY_DISABLED = "1"                                   # no usage pings
    $env:NO_COLOR = "1"                                                  # plain text in logs\frontend.log
    $fe = Join-Path $Root "frontend"
    if ($Prod) {
      Info "building the frontend (next build; output in $Logs\frontend.log)"
      if ((Run-Logged "frontend" $fe "npm.cmd run build") -ne 0) { Die "next build failed - see $Logs\frontend.log" }
      Start-Bg "frontend" $fe "npm.cmd run start -- --hostname $FrontHost --port $FrontPort"
    } else {
      Start-Bg "frontend" $fe "npm.cmd run dev -- --hostname $FrontHost --port $FrontPort"
    }
    Wait-Healthy "frontend" "http://${FrontHost}:$FrontPort/login" 120   # first dev compile can take ~20 s
  }
}

Write-Host ""
Write-Host "K1 is running.  Open http://${FrontHost}:$FrontPort  (sign in as carol, then as erin, and ask the same question; frank is the admin)" -ForegroundColor White
Write-Host "  logs:   Get-Content $Logs\agent.log, $Logs\backend.log, $Logs\frontend.log -Wait -Tail 5"
Write-Host "  status: .\start-all.ps1 -Status      stop: .\stop-all.ps1"

if ($Follow) {   # print new lines of every log until Ctrl+C, then stop everything
  $pos = @{}
  foreach ($s in $Services) { $f = Join-Path $LogDir "$s.log"; $pos[$s] = if (Test-Path $f) { (Get-Item $f).Length } else { 0 } }
  try {
    while ($true) {
      foreach ($s in $Services) {
        $f = Join-Path $LogDir "$s.log"
        if (-not (Test-Path $f)) { continue }
        $len = (Get-Item $f).Length
        if ($len -lt $pos[$s]) { $pos[$s] = 0 }                    # deleted and recreated (or rotated): start over
        if ($len -gt $pos[$s]) {
          $fs = [System.IO.File]::Open($f, "Open", "Read", "ReadWrite")
          try { [void]$fs.Seek($pos[$s], "Begin"); $sr = New-Object System.IO.StreamReader($fs); Write-Host -NoNewline $sr.ReadToEnd() }
          finally { $fs.Dispose() }
          $pos[$s] = $len
        }
      }
      Start-Sleep -Milliseconds 500
    }
  } finally {
    Write-Host ""
    & (Join-Path $Root "stop-all.ps1") @Services
  }
}
