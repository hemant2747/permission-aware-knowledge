#!/usr/bin/env bash
# =============================================================================
# start-all.sh - start the agent service, the backend and the Next.js frontend with one command
#
# Purpose : one command for the whole K1 stack, in dependency order, each service logging to its own file:
#
#             agent service  ai/        python -m agent_api   127.0.0.1:8110   logs/agent.log
#             backend        backend/   python -m app         127.0.0.1:8010   logs/backend.log
#             frontend       frontend/  next dev              127.0.0.1:3010   logs/frontend.log
#
#           Logs are APPENDED: every start adds a "===== ... starting ... =====" line and the new output below
#           it, so earlier runs stay readable. A log over LOG_MAX_MB (default 20) is moved to <name>.log.1 first.
#
#           First run (or after a dependency change) it also:
#             * creates .env from .env.example if missing, and generates AGENT_SERVICE_TOKEN if it is empty;
#             * creates ai/.venv and backend/.venv and installs each service (pip install -e);
#             * installs the frontend's node_modules (npm ci);
#             * checks Ollama is running; if a model named in .env is not pulled, uses the best installed one
#               for this run (env/pick_ollama_models.py), or the offline model when none is installed;
#             * builds the index (vectors + knowledge graph) for the configured embedding model if needed (ingest --if-needed).
#
# Usage   : ./start-all.sh                    start everything (returns when all three are healthy)
#           ./start-all.sh -f                 ... then follow all three logs; Ctrl+C stops everything
#           ./start-all.sh backend frontend   start only some services (agent | backend | frontend)
#           ./start-all.sh --status           show what is running
#           ./start-all.sh --prod             frontend as a production build (next build + next start)
#           ./start-all.sh --no-install       skip dependency installs (faster when nothing changed)
#           ./start-all.sh --skip-checks      skip the Ollama check
#           ./stop-all.sh                     stop everything
#
# Works on : Linux, macOS, and Windows in Git Bash (or WSL). Windows PowerShell: start-all.ps1 does the same.
# Needs    : Python 3.10+, Node.js 20.9+, and Ollama when .env selects it (LLM_PROVIDER / EMBEDDING_PROVIDER).
# Settings : .env at the repo root (FRONTEND_PORT, BACKEND_PORT, AGENT_PORT, ... see .env.example).
#            Variables already set in your shell win over .env (same rule as the Python services).
# Logs dir : LOG_DIR in .env or the shell (default logs = <repo>/logs), relative to this repository. The logs always
#            stay inside this repository: a LOG_DIR outside it is ignored (with a warning) and logs/ is used.
# Files    : <LOG_DIR>/*.log (appended), .run/*.pid (process ids for stop-all.sh), ai/.venv, backend/.venv,
#            frontend/node_modules.
# Generated: logs/, ai/data/ and backend/data/ can be deleted at any time, also while the stack runs:
#            logs/         each service runs through tools/run_logged.py, which recreates logs/ and its file with the
#                          next line, or within FOLDER_CHECK_SECONDS (default 5) when the service is quiet;
#            ai/data/      the agent service checks it on every request and every FOLDER_CHECK_SECONDS and recreates it
#                          from ai/seed/ (index rebuilt) - ai/core/bootstrap.py, ai/agent_api/datawatch.py;
#            backend/data/ the backend does the same from backend/seed/ - backend/app/bootstrap.py, app/datawatch.py.
# =============================================================================
{   # the whole script is one block: bash reads it completely before running it, so replacing or editing this
    # file while it runs (a git pull, an update) cannot make the running copy read half-new lines
set -uo pipefail   # unset variables are errors; a failing command in a pipe fails the pipe

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # repository root (folder of this script)
cd "$ROOT" || exit 1
# LOG_DIR (one log file per service) is NOT assigned here: it comes from the shell or .env and is resolved to an
# absolute folder by resolve_log_dir() right after .env is loaded (default: <repo>/logs)
LOGS="logs"                                             # the log folder as shown in messages (set by resolve_log_dir)
RUN_DIR="$ROOT/.run"                                    # pid files read by stop-all.sh - outside logs/, so deleting
                                                        # logs/ while the stack runs never loses track of a service
OLD_PID_DIR="$ROOT/logs/.pids"                          # where older versions of these scripts kept the pid files
RUNNER="$ROOT/tools/run_logged.py"                      # appends a service's output; recreates logs/ if deleted
mkdir -p "$RUN_DIR"                                     # (re)created on every start
logf() { mkdir -p "$LOG_DIR"; printf '%s' "$LOG_DIR/$1.log"; }   # a service's log path; recreates logs/ first

# ----------------------------------------------------------------------------- output helpers
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; N=$'\e[0m'; else B=""; G=""; R=""; Y=""; N=""; fi
say()  { printf '%s\n' "$*"; }                          # plain line
ok()   { printf '%s  ok%s  %s\n' "$G" "$N" "$*"; }      # success line
warn() { printf '%s  !!%s  %s\n' "$Y" "$N" "$*"; }      # warning line
die()  { printf '%s  xx%s  %s\n' "$R" "$N" "$*" >&2; exit 1; }   # error line, then stop

# ----------------------------------------------------------------------------- options
FOLLOW=0; PROD=0; INSTALL=1; CHECKS=1; STATUS=0; ONLY=()
for a in "$@"; do
  case "$a" in
    -f|--follow) FOLLOW=1 ;;                 # tail the logs afterwards
    --prod) PROD=1 ;;                        # production build of the frontend
    --no-install) INSTALL=0 ;;               # skip pip / npm
    --skip-checks) CHECKS=0 ;;               # skip the Ollama check
    --status) STATUS=1 ;;                    # only report
    agent|backend|frontend) ONLY+=("$a") ;;  # subset of services
    -h|--help) sed -n '2,43p' "$0"; exit 0 ;;
    *) die "unknown option '$a' (try --help)" ;;
  esac
done
[ ${#ONLY[@]} -eq 0 ] && ONLY=(agent backend frontend)   # default: all three, in dependency order
wants() { local s; for s in "${ONLY[@]}"; do [ "$s" = "$1" ] && return 0; done; return 1; }

# ----------------------------------------------------------------------------- platform
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) WINDOWS=1 ;; *) WINDOWS=0 ;; esac   # Git Bash on Windows?
venv_py() { if [ "$WINDOWS" = 1 ]; then echo "$1/.venv/Scripts/python.exe"; else echo "$1/.venv/bin/python"; fi; }

# ----------------------------------------------------------------------------- .env
new_secret() {   # 43 random URL-safe characters
  if command -v openssl >/dev/null 2>&1; then openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n'
  else head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'; fi
}

ensure_env() {   # .env exists and has a service token shared by backend and agent
  if [ ! -f .env ]; then
    cp .env.example .env && ok "created .env from .env.example (offline defaults - see env/ for other profiles)"
  fi
  if ! grep -Eq '^AGENT_SERVICE_TOKEN=.+' .env; then   # empty or missing
    local tok; tok="$(new_secret)"
    if grep -q '^AGENT_SERVICE_TOKEN=' .env; then
      awk -v t="$tok" '/^AGENT_SERVICE_TOKEN=/{print "AGENT_SERVICE_TOKEN=" t; next} {print}' .env > .env.tmp && mv .env.tmp .env
    else
      printf '\n# shared secret between backend and agent service (generated by start-all.sh)\nAGENT_SERVICE_TOKEN=%s\n' "$tok" >> .env
    fi
    ok "generated AGENT_SERVICE_TOKEN in .env"
  fi
}

load_env() {   # export KEY=VALUE lines of .env, unless already set in the shell
  local line key val
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"                                  # tolerate Windows line endings
    [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue       # comment or blank
    [[ "$line" == *=* ]] || continue                      # not an assignment
    key="${line%%=*}"; val="${line#*=}"
    key="${key//[[:space:]]/}"                            # trim the key
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue  # valid variable names only
    if [ -z "${!key+x}" ]; then export "$key=$val"; fi    # the shell's value wins
  done < .env
}

inside_repo() {   # inside_repo <absolute path>: true when it is a folder below this repository (no .. segments)
  local p="$1" r="$ROOT"
  while [ "${p#*/./}" != "$p" ]; do p="${p//\/.\//\/}"; done   # ./logs -> logs (harmless)
  case "/$p/" in */../*) return 1 ;; esac               # logs/../../x would climb out
  if [ "$WINDOWS" = 1 ]; then                           # Windows paths ignore case (E:\X = e:\x)
    p="$(printf '%s' "$p" | tr '[:upper:]' '[:lower:]')"; r="$(printf '%s' "$r" | tr '[:upper:]' '[:lower:]')"
  fi
  case "$p" in "$r"/?*) return 0 ;; *) return 1 ;; esac
}

resolve_log_dir() {   # LOG_DIR from the shell or .env -> absolute folder inside this repository (default <repo>/logs)
  local d="${LOG_DIR:-logs}"                              # default: <repo>/logs
  d="${d//\\//}"                                        # E:\x\logs -> E:/x/logs (Windows style from .env)
  case "$d" in /*|[A-Za-z]:/*) ;; *) d="$ROOT/$d" ;; esac  # relative is anchored at the repository
  if [ "$WINDOWS" = 1 ] && command -v cygpath >/dev/null 2>&1; then d="$(cygpath -u "$d")"; fi   # E:/x -> /e/x
  if ! inside_repo "$d"; then                             # nothing is ever written outside this repository
    warn "LOG_DIR=$LOG_DIR is outside this repository - ignored, the logs go to $ROOT/logs"
    d="$ROOT/logs"                                        # the default
  fi
  mkdir -p "$d" || die "cannot create the log folder $d (LOG_DIR)"
  LOG_DIR="$(cd "$d" && pwd)"; export LOG_DIR             # absolute; exported so tools see the same folder
  LOGS="${LOG_DIR#"$ROOT"/}"                              # "logs" (relative to the repository) for messages
}

# ----------------------------------------------------------------------------- process helpers
pid_alive() { [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null; }          # is this pid running?
read_pid() {   # stored pid of a service: .run/, or logs/.pids/ when an older start-all started it
  local f
  for f in "$RUN_DIR/$1.pid" "$OLD_PID_DIR/$1.pid"; do
    if [ -f "$f" ]; then cat "$f" 2>/dev/null; return 0; fi
  done
  return 1
}

http_ok() {   # 0 if the URL answers 2xx
  if command -v curl >/dev/null 2>&1; then curl -fsS -o /dev/null --max-time 3 "$1" 2>/dev/null
  else $SYS_PY -c "import sys,urllib.request; urllib.request.urlopen(sys.argv[1], timeout=3)" "$1" >/dev/null 2>&1; fi
}

port_busy() {   # 0 if something already listens on host:port
  (exec 3<>"/dev/tcp/$1/$2") 2>/dev/null
}

busy_msg() {   # busy_msg <port> <setting>: what to do when a port is taken
  printf 'port %s is already in use. If K1 is still running from an earlier start (for example its pid files were\n' "$1"
  printf '      deleted with logs/), run ./stop-all.sh first - it finds K1 services by their port. Otherwise stop that\n'
  printf '      program or change %s in .env' "$2"
}

rotate() {   # move a big log aside before appending
  local f max; f="$(logf "$1")"; max=$(( ${LOG_MAX_MB:-20} * 1024 * 1024 ))
  if [ -f "$f" ] && [ "$(wc -c < "$f")" -gt "$max" ]; then mv -f "$f" "$f.1"; fi
}

banner() {   # separator line at the top of each run in the log
  printf '\n===== %s %s starting (start-all.sh) =====\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" >> "$(logf "$1")"
}

LAUNCH=""   # detach services from this terminal so closing it does not stop them
if command -v setsid >/dev/null 2>&1; then LAUNCH="setsid"; elif command -v nohup >/dev/null 2>&1; then LAUNCH="nohup"; fi

note_log_dir() {   # .run/log-dir: this run's log folder, so stop-all and e2e/*.py find it without LOG_DIR set
  local d="$LOG_DIR"
  if [ "$WINDOWS" = 1 ] && command -v cygpath >/dev/null 2>&1; then d="$(cygpath -w "$d")"; fi   # /e/x -> E:\x (Python)
  printf '%s\n' "$d" > "$RUN_DIR/log-dir"
}

start_bg() {   # start_bg <name> <dir> <command...>: run in the background, append output to logs/<name>.log
  local name="$1" dir="$2" log; shift 2
  log="$(logf "$name")"; mkdir -p "$RUN_DIR"; note_log_dir
  if [ -n "$SYS_PY" ]; then
    # through the log runner: it opens the log per line, so a deleted logs/ comes back with the next line (or within
    # FOLDER_CHECK_SECONDS while the service is quiet). exec: the pid is the runner; the service is its child and
    # shares its process group, so stop-all.sh stops both. The runner's own messages (if any) go to .run/<name>.out.
    ( cd "$dir" && exec $LAUNCH $SYS_PY "$RUNNER" "$log" -- "$@" < /dev/null > "$RUN_DIR/$name.out" 2>&1 ) &
  else
    # no Python (frontend started alone): plain redirection; a deleted logs/ then comes back on the next start
    ( cd "$dir" && exec $LAUNCH "$@" >> "$log" 2>&1 < /dev/null ) &
  fi
  local pid=$!
  echo "$pid" > "$RUN_DIR/$name.pid"
  rm -f "$OLD_PID_DIR/$name.pid" "$OLD_PID_DIR/$name.winpid" 2>/dev/null   # forget a pid file of an older version
  if [ "$WINDOWS" = 1 ] && [ -r "/proc/$pid/winpid" ]; then cat "/proc/$pid/winpid" > "$RUN_DIR/$name.winpid"; fi   # for taskkill
}

wait_healthy() {   # wait_healthy <name> <url> <seconds>: until the URL answers, the process dies, or time runs out
  local name="$1" url="$2" secs="$3" pid; pid="$(read_pid "$name")"
  local i
  for (( i = 0; i < secs; i++ )); do
    if http_ok "$url"; then ok "$(printf '%-9s' "$name") is up   $url"; return 0; fi
    if ! pid_alive "$pid"; then
      warn "$name stopped while starting - last lines of $LOGS/$name.log:"
      tail -n 25 "$LOG_DIR/$name.log" 2>/dev/null | sed 's/^/      /'
      return 1
    fi
    sleep 1
  done
  warn "$name did not answer $url within ${secs}s - see $LOGS/$name.log"
  return 1
}

# ----------------------------------------------------------------------------- status
show_status() {
  local s pid port url
  for s in agent backend frontend; do
    pid="$(read_pid "$s")"
    case "$s" in
      agent) port="${AGENT_PORT:-8110}"; url="http://${AGENT_HOST:-127.0.0.1}:$port/health" ;;
      backend) port="${BACKEND_PORT:-8010}"; url="http://${BACKEND_HOST:-127.0.0.1}:$port/health" ;;
      frontend) port="${FRONTEND_PORT:-3010}"; url="http://${FRONTEND_HOST:-127.0.0.1}:$port/login" ;;
    esac
    if pid_alive "$pid" && http_ok "$url"; then ok "$(printf '%-9s' "$s") running  pid $pid  port $port  log $LOGS/$s.log"
    elif pid_alive "$pid"; then warn "$(printf '%-9s' "$s") starting or unhealthy  pid $pid  ($LOGS/$s.log)"
    else say "  --  $(printf '%-9s' "$s") stopped"; fi
  done
}

# ============================================================================= main
ensure_env
load_env
resolve_log_dir

if [ "$STATUS" = 1 ]; then show_status; exit 0; fi

say "${B}K1 - starting: ${ONLY[*]}${N}   (logs in $LOGS/, stop with ./stop-all.sh)"

# ---- Python 3.10+ (used to create the virtual environments)
SYS_PY=""
for c in python3 python "py -3"; do
  if $c -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then SYS_PY="$c"; break; fi
done
if wants agent || wants backend; then
  [ -n "$SYS_PY" ] || die "Python 3.10 or newer is needed (python3 / python / py -3 not found or too old)"
fi

# ---- Node.js 20.9+ for the frontend
if wants frontend; then
  command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 || die "Node.js 20.9+ (with npm) is needed for the frontend - https://nodejs.org"
  node -e 'const [a,b]=process.versions.node.split(".").map(Number); process.exit(a>20||(a===20&&b>=9)?0:1)' \
    || die "Node.js $(node --version) is too old for Next.js 16; install 20.9 or newer"
fi

# ---- dependencies (only when missing or changed: a stamp file remembers what was installed)
setup_python() {   # setup_python <service dir> <extras>
  local dir="$1" extras="$2" py stamp want
  py="$(venv_py "$dir")"; stamp="$dir/.venv/.k1-installed"
  want="$(cksum < "$dir/pyproject.toml" | cut -d' ' -f1)-$extras"   # changes when dependencies or extras change
  if [ ! -x "$py" ] && [ ! -f "$py" ]; then
    say "  ..  creating $dir/.venv"
    $SYS_PY -m venv "$dir/.venv" || die "could not create $dir/.venv"
  fi
  if [ "$INSTALL" = 1 ] && [ "$(cat "$stamp" 2>/dev/null)" != "$want" ]; then
    local name; name="$( [ "$dir" = ai ] && echo agent || echo "$dir")"
    say "  ..  installing $dir dependencies (first run takes a few minutes; output in $LOGS/$name.log)"
    printf '\n===== %s installing %s[%s] =====\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$dir" "$extras" >> "$(logf "$name")"
    { "$py" -m pip install --upgrade pip && "$py" -m pip install -e "${dir}[${extras}]"; } >> "$(logf "$name")" 2>&1 \
      || die "pip install failed for $dir - see $LOGS/$name.log"
    echo "$want" > "$stamp"
    ok "$dir dependencies installed"
  fi
}

if wants agent; then
  AI_EXTRAS="ollama,openai,anthropic,mongo,sqlite,dev"                              # every provider in env/ profiles + tests
  [ "${EMBEDDING_PROVIDER:-}" = "sentence_transformers" ] && AI_EXTRAS="$AI_EXTRAS,hf"   # big (PyTorch): only if used
  [ -n "${OTEL_ENDPOINT:-}" ] && AI_EXTRAS="$AI_EXTRAS,otel"                             # tracing exporter
  setup_python ai "$AI_EXTRAS"
fi
wants backend && setup_python backend "dev"

if wants frontend && [ "$INSTALL" = 1 ]; then
  stamp="frontend/node_modules/.k1-installed"; want="$(cksum < frontend/package-lock.json | cut -d' ' -f1)"
  if [ "$(cat "$stamp" 2>/dev/null)" != "$want" ]; then
    say "  ..  installing frontend dependencies (npm ci; output in $LOGS/frontend.log)"
    printf '\n===== %s npm ci =====\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$(logf frontend)"
    ( cd frontend && npm ci --no-audit --no-fund ) >> "$(logf frontend)" 2>&1 || die "npm ci failed - see $LOGS/frontend.log"
    echo "$want" > "$stamp"
    ok "frontend dependencies installed"
  fi
fi

# ---- Ollama: running? Use the configured models, or the best installed ones (env/pick_ollama_models.py)
if wants agent && [ "$CHECKS" = 1 ] && { [ "${LLM_PROVIDER:-fake}" = ollama ] || [ "${EMBEDDING_PROVIDER:-hash}" = ollama ]; }; then
  OLLAMA="${OLLAMA_BASE_URL:-http://localhost:11434}"
  PICK="$("$(venv_py ai)" env/pick_ollama_models.py "$OLLAMA" "${LLM_PROVIDER:-fake}" "${LLM_MODEL:-qwen3:8b}" \
          "${EMBEDDING_PROVIDER:-hash}" "${EMBEDDING_MODEL:-nomic-embed-text}" "${EMBEDDING_DIM:-768}" "${LLM_MODEL_SMALL:-}")"
  while IFS= read -r line; do                      # KEY=VALUE lines from the picker
    line="${line%$'\r'}"
    case "$line" in
      ERROR=unreachable)
        die "Ollama is not answering at $OLLAMA. Start the Ollama app (or run: ollama serve), then run this script again.
      Or switch .env to the offline profile:  python env/apply.py offline" ;;
      NOTE=*) warn "${line#NOTE=}" ;;              # a substitution the person should know about
      LLM_PROVIDER=*|LLM_MODEL=*|LLM_MODEL_SMALL=*|EMBEDDING_PROVIDER=*|EMBEDDING_MODEL=*|EMBEDDING_DIM=*)
        export "${line?}" ;;                       # this run only; .env is not changed
    esac
  done <<< "$PICK"
  CHAT="${LLM_PROVIDER}:${LLM_MODEL}"; [ "$LLM_PROVIDER" = fake ] && CHAT="built-in offline model"
  EMB="${EMBEDDING_PROVIDER}:${EMBEDDING_MODEL}"; [ "$EMBEDDING_PROVIDER" = hash ] && EMB="offline hash embeddings"
  ok "models: chat $CHAT, embeddings $EMB (${EMBEDDING_DIM} dims)"
fi

# ---- agent service
if wants agent; then
  if pid_alive "$(read_pid agent)"; then ok "agent already running (pid $(read_pid agent))"
  else
    port_busy "${AGENT_HOST:-127.0.0.1}" "${AGENT_PORT:-8110}" && die "$(busy_msg "${AGENT_PORT:-8110}" "AGENT_PORT (and AGENT_URL)")"
    rotate agent; banner agent
    say "  ..  index: checking vectors + knowledge graph for ${EMBEDDING_PROVIDER:-hash}:${EMBEDDING_MODEL:-} ($LOGS/agent.log)"
    ( cd ai && "$(venv_py .)" -m scripts.ingest_knowledge --if-needed ) >> "$(logf agent)" 2>&1 \
      || die "building the index (vectors + knowledge graph) failed - see the end of $LOGS/agent.log"
    start_bg agent ai "$(venv_py .)" -m agent_api
    wait_healthy agent "http://${AGENT_HOST:-127.0.0.1}:${AGENT_PORT:-8110}/health" 60 || die "agent service did not start"
  fi
fi

# ---- backend
if wants backend; then
  if pid_alive "$(read_pid backend)"; then ok "backend already running (pid $(read_pid backend))"
  else
    port_busy "${BACKEND_HOST:-127.0.0.1}" "${BACKEND_PORT:-8010}" && die "$(busy_msg "${BACKEND_PORT:-8010}" "BACKEND_PORT (and BACKEND_URL)")"
    rotate backend; banner backend
    start_bg backend backend "$(venv_py .)" -m app
    wait_healthy backend "http://${BACKEND_HOST:-127.0.0.1}:${BACKEND_PORT:-8010}/health" 60 || die "backend did not start"
  fi
fi

# ---- frontend
if wants frontend; then
  if pid_alive "$(read_pid frontend)"; then ok "frontend already running (pid $(read_pid frontend))"
  else
    port_busy "${FRONTEND_HOST:-127.0.0.1}" "${FRONTEND_PORT:-3010}" && die "$(busy_msg "${FRONTEND_PORT:-3010}" "FRONTEND_PORT")"
    rotate frontend; banner frontend
    export BACKEND_URL="${BACKEND_URL:-http://127.0.0.1:${BACKEND_PORT:-8010}}"   # read by the /api proxy
    export NEXT_TELEMETRY_DISABLED=1                                              # no usage pings to Vercel
    export NO_COLOR=1                                                             # plain text in the frontend log
    if [ "$PROD" = 1 ]; then
      say "  ..  building the frontend (next build; output in $LOGS/frontend.log)"
      ( cd frontend && npm run build ) >> "$(logf frontend)" 2>&1 || die "next build failed - see $LOGS/frontend.log"
      start_bg frontend frontend npm run start -- --hostname "${FRONTEND_HOST:-127.0.0.1}" --port "${FRONTEND_PORT:-3010}"
    else
      start_bg frontend frontend npm run dev -- --hostname "${FRONTEND_HOST:-127.0.0.1}" --port "${FRONTEND_PORT:-3010}"
    fi
    # /login is a static page: answering it means the server is up (the first dev compile can take ~20 s)
    wait_healthy frontend "http://${FRONTEND_HOST:-127.0.0.1}:${FRONTEND_PORT:-3010}/login" 120 || die "frontend did not start"
  fi
fi

say ""
say "${B}K1 is running.${N}  Open http://${FRONTEND_HOST:-127.0.0.1}:${FRONTEND_PORT:-3010}  (sign in as carol, then as erin, and ask the same question; frank is the admin)"
say "  logs:   tail -F $LOGS/agent.log $LOGS/backend.log $LOGS/frontend.log"
say "  status: ./start-all.sh --status      stop: ./stop-all.sh"

if [ "$FOLLOW" = 1 ]; then   # follow the logs; Ctrl+C stops everything that was started
  trap 'say ""; "$ROOT/stop-all.sh" "${ONLY[@]}"; exit 0' INT TERM
  files=(); for s in "${ONLY[@]}"; do files+=("$LOG_DIR/$s.log"); done
  tail -n 0 -F "${files[@]}" &
  wait $!
fi

exit
}   # end of the block opened at the top
