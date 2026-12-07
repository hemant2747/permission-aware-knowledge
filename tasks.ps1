<#
  tasks.ps1 - task runner for Windows PowerShell (the Makefile has the same targets for bash).

  Purpose : one short command per common job across the three services (ai\, backend\, frontend\).
  Used by : you in PowerShell (.\tasks.ps1 <task>); Makefile has the same targets for bash.
  Outcome :
    .\tasks.ps1 start | stop | status | logs | smoke     # the whole stack (start-all.ps1 / stop-all.ps1)
    .\tasks.ps1 recreate                                 # delete each data folder + logs\ while running; check they return
    .\tasks.ps1 env ollama-json                          # switch .env to a profile from env\ (keeps secrets)
                                                         # profiles: offline | ollama-json | ollama-mongo | openai |
                                                         #           azure-openai | anthropic-ollama | lmstudio
    .\tasks.ps1 setup                                    # ai\.venv, backend\.venv, frontend\node_modules
    .\tasks.ps1 test                                     # agent, backend, log runner tests, frontend lint/types
    .\tasks.ps1 ingest | doctor | demo | eval | chunking | corpus   # agent-service tools (run inside ai\)
    .\tasks.ps1 mongo-up | mongo-down | docker-up | docker-down

  If scripts are blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
#>
# first argument = task name, second = optional argument (profile name, demo option)
param([Parameter(Position = 0)][string]$Task = "help", [Parameter(Position = 1)][string]$Arg = "")
# "Continue": native tools write progress to stderr; failures are checked with exit codes
$ErrorActionPreference = "Continue"
# always run from the repository folder, wherever the script was called from
Set-Location $PSScriptRoot
# each service's interpreter (created by setup or start-all.ps1)
$aiPy = Join-Path $PSScriptRoot "ai\.venv\Scripts\python.exe"
$bePy = Join-Path $PSScriptRoot "backend\.venv\Scripts\python.exe"  # backend venv's Python
# system Python for env\apply.py, e2e\smoke.py and creating the venvs
$sysPy = if (Get-Command py -ErrorAction SilentlyContinue) { @("py", "-3") } else { @("python") }
# SysPy <args>: run the system Python (py -3 / python / python3)
function SysPy { & $sysPy[0] @($sysPy | Select-Object -Skip 1) @args }

switch ($Task) {  # one branch per task
  "start" { & .\start-all.ps1 }                                         # agent, backend, frontend
  "stop" { & .\stop-all.ps1 }                                           # stop all three
  "status" { & .\start-all.ps1 -Status }                                # what is running
  "logs" { Get-Content logs\agent.log, logs\backend.log, logs\frontend.log -Tail 20 -Wait }   # follow (newest file first)
  "smoke" { SysPy e2e\smoke.py }                                        # end-to-end check of the running stack
  "recreate" { SysPy e2e\recreate.py --yes }                            # deletes vectors, graph, corpus, backend\data, logs, then all
  "env" {  # switch .env to a profile from env\
    if (-not $Arg) { SysPy env\apply.py --list; break }                 # show the profiles
    SysPy env\apply.py $Arg                                             # .env = example + profile, secrets kept
  }
  "setup" {  # create .env and both venvs, install everything
    if (-not (Test-Path ".env")) { Copy-Item .env.example .env }  # first run: start from the offline defaults
    if (-not (Test-Path $aiPy)) { SysPy -m venv ai\.venv }  # the agent's venv
    & $aiPy -m pip install -e "ai[all]"                                 # agent service with every provider
    if (-not (Test-Path $bePy)) { SysPy -m venv backend\.venv }  # the backend's venv
    & $bePy -m pip install -e "backend[dev]"                            # backend
    Push-Location frontend; npm.cmd ci; Pop-Location                    # frontend
  }
  "test" {  # every test suite and the frontend's lint + type check
    Push-Location ai; & $aiPy -m pytest -q; $a = $LASTEXITCODE; Pop-Location  # agent tests
    Push-Location backend; & $bePy -m pytest -q; $b = $LASTEXITCODE; Pop-Location  # backend tests
    & $bePy -m pytest -q tools\tests; $b += $LASTEXITCODE                 # the log runner (tools\run_logged.py)
    # frontend lint and type check
    Push-Location frontend; npm.cmd run lint; $c = $LASTEXITCODE; npm.cmd run typecheck; $d = $LASTEXITCODE; Pop-Location
    if ($a + $b + $c + $d -ne 0) { Write-Host "some checks failed" -ForegroundColor Red; exit 1 }  # any failure -> exit code 1
  }
  "ingest" { Push-Location ai; & $aiPy -m scripts.ingest_knowledge --force; Pop-Location }   # rebuild vectors + graph
  "doctor" { Push-Location ai; & $aiPy -m scripts.doctor; Pop-Location }                     # OK/FAIL per component
  "demo" { Push-Location ai; & $aiPy -m scripts.demo; Pop-Location }                         # three users, injection, PII, audit
  "eval" { Push-Location ai; & $aiPy -m k1.evaluate; Pop-Location }                          # ai\data\eval\k1_report.json
  "chunking" { Push-Location ai; & $aiPy -m scripts.chunking_experiment --k 1; Pop-Location } # compare chunking strategies
  "corpus" { Push-Location ai; & $aiPy -m scripts.make_corpus; Pop-Location }                # regenerate seed corpus + users
  "mongo-up" { docker compose up -d mongo }                                                  # MongoDB with vector search
  "mongo-down" { docker compose down }  # stop MongoDB
  "docker-up" { docker compose --profile app up -d --build }                                 # whole stack in containers
  "docker-down" { docker compose --profile app down }  # stop everything started with the app profile
  default { Get-Content $PSCommandPath -TotalCount 17 | Select-Object -Skip 1 }              # print the help block above
}
