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
# Used by  : you (./start-all.sh), make start (Makefile), CI job e2e (.github/workflows/ci.yml, .gitlab-ci.yml);
#            stop-all.sh is its counterpart; start-all.ps1 does the same in PowerShell.
# Outcome  : agent (AGENT_PORT 8110), backend (8010) and frontend (3010) running in the background, pids in .run/,
#            logs in logs/; exit code 0 when every service asked for answers its health URL, 1 (with the reason)
#            otherwise.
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
cd "$ROOT" || exit 1  # every relative path below is relative to the repository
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
for a in "$@"; do  # walk through the command-line options
  case "$a" in  # which option is this
    -f|--follow) FOLLOW=1 ;;                 # tail the logs afterwards
    --prod) PROD=1 ;;                        # production build of the frontend
    --no-install) INSTALL=0 ;;               # skip pip / npm
    --skip-checks) CHECKS=0 ;;               # skip the Ollama check
    --status) STATUS=1 ;;                    # only report
    agent|backend|frontend) ONLY+=("$a") ;;  # subset of services
    -h|--help) sed -n '2,49p' "$0"; exit 0 ;;  # print the header of this file (the usage) and stop
    *) die "unknown option '$a' (try --help)" ;;  # anything else is a mistake: say so and stop
  esac
done
[ ${#ONLY[@]} -eq 0 ] && ONLY=(agent backend frontend)   # default: all three, in dependency order
# wants <service>: true when that service was asked for (all three by default)
wants() { local s; for s in "${ONLY[@]}"; do [ "$s" = "$1" ] && return 0; done; return 1; }

# ----------------------------------------------------------------------------- platform
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) WINDOWS=1 ;; *) WINDOWS=0 ;; esac   # Git Bash on Windows?
# venv_py <dir>: the Python of that folder's virtual environment (Windows and Linux/macOS layouts)
venv_py() { if [ "$WINDOWS" = 1 ]; then echo "$1/.venv/Scripts/python.exe"; else echo "$1/.venv/bin/python"; fi; }

# ----------------------------------------------------------------------------- .env
new_secret() {   # 43 random URL-safe characters
  # new_secret: 32 random bytes, URL-safe (openssl when available ...
  if command -v openssl >/dev/null 2>&1; then openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n'
  else head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'; fi  # ... else /dev/urandom)
}

ensure_env() {   # .env exists and has a service token shared by backend and agent
  if [ ! -f .env ]; then  # first run: no .env yet
    # start from the offline defaults
    cp .env.example .env && ok "created .env from .env.example (offline defaults - see env/ for other profiles)"
  fi
  if ! grep -Eq '^AGENT_SERVICE_TOKEN=.+' .env; then   # empty or missing
    local tok; tok="$(new_secret)"  # a fresh random token
    if grep -q '^AGENT_SERVICE_TOKEN=' .env; then  # the line exists but is empty: fill it in
      # rewrite .env with the token on that line
      awk -v t="$tok" '/^AGENT_SERVICE_TOKEN=/{print "AGENT_SERVICE_TOKEN=" t; next} {print}' .env > .env.tmp && mv .env.tmp .env
    else
      # no such line: append it with an explanation
      printf '\n# shared secret between backend and agent service (generated by start-all.sh)\nAGENT_SERVICE_TOKEN=%s\n' "$tok" >> .env
    fi
    ok "generated AGENT_SERVICE_TOKEN in .env"  # tell the user
  fi
}

load_env() {   # export KEY=VALUE lines of .env, unless already set in the shell
  local line key val  # one line of .env at a time
  while IFS= read -r line || [ -n "$line" ]; do  # also reads a last line without a newline
    line="${line%$'\r'}"                                  # tolerate Windows line endings
    [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue       # comment or blank
    [[ "$line" == *=* ]] || continue                      # not an assignment
    key="${line%%=*}"; val="${line#*=}"  # KEY=VALUE split at the first "="
    key="${key//[[:space:]]/}"                            # trim the key
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue  # valid variable names only
    if [ -z "${!key+x}" ]; then export "$key=$val"; fi    # the shell's value wins
  done < .env  # from the repository's .env
}

inside_repo() {   # inside_repo <absolute path>: true when it is a folder below this repository (no .. segments)
  local p="$1" r="$ROOT"  # the path to check and the repository root
  while [ "${p#*/./}" != "$p" ]; do p="${p//\/.\//\/}"; done   # ./logs -> logs (harmless)
  case "/$p/" in */../*) return 1 ;; esac               # logs/../../x would climb out
  if [ "$WINDOWS" = 1 ]; then                           # Windows paths ignore case (E:\X = e:\x)
    # lower-case both on Windows
    p="$(printf '%s' "$p" | tr '[:upper:]' '[:lower:]')"; r="$(printf '%s' "$r" | tr '[:upper:]' '[:lower:]')"
  fi
  # the path must be a folder below the root (the root itself does not count)
  case "$p" in "$r"/?*) return 0 ;; *) return 1 ;; esac
}

resolve_log_dir() {   # LOG_DIR from the shell or .env -> absolute folder inside this repository (default <repo>/logs)
  local d="${LOG_DIR:-logs}"                              # default: <repo>/logs
  d="${d//\\//}"                                        # E:\x\logs -> E:/x/logs (Windows style from .env)
  case "$d" in /*|[A-Za-z]:/*) ;; *) d="$ROOT/$d" ;; esac  # relative is anchored at the repository
  if [ "$WINDOWS" = 1 ] && command -v cygpath >/dev/null 2>&1; then d="$(cygpath -u "$d")"; fi   # E:/x -> /e/x
  if ! inside_repo "$d"; then                             # nothing is ever written outside this repository
    warn "LOG_DIR=$LOG_DIR is outside this repository - ignored, the logs go to $ROOT/logs"  # say so, and use the default
    d="$ROOT/logs"                                        # the default
  fi
  mkdir -p "$d" || die "cannot create the log folder $d (LOG_DIR)"  # create it (also when it was deleted)
  LOG_DIR="$(cd "$d" && pwd)"; export LOG_DIR             # absolute; exported so tools see the same folder
  LOGS="${LOG_DIR#"$ROOT"/}"                              # "logs" (relative to the repository) for messages
}

# ----------------------------------------------------------------------------- process helpers
pid_alive() { [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null; }          # is this pid running?
read_pid() {   # stored pid of a service: .run/, or logs/.pids/ when an older start-all started it
  local f  # the pid file of this run, or of an older version's logs/.pids
  for f in "$RUN_DIR/$1.pid" "$OLD_PID_DIR/$1.pid"; do  # .run/ first, then the old place
    if [ -f "$f" ]; then cat "$f" 2>/dev/null; return 0; fi  # print the pid and stop looking
  done
  return 1  # no pid file: not started by start-all
}

http_ok() {   # 0 if the URL answers 2xx
  # curl when available: -f fails on HTTP errors, 3 s timeout ...
  if command -v curl >/dev/null 2>&1; then curl -fsS -o /dev/null --max-time 3 "$1" 2>/dev/null
  # ... else Python's urllib
  else $SYS_PY -c "import sys,urllib.request; urllib.request.urlopen(sys.argv[1], timeout=3)" "$1" >/dev/null 2>&1; fi
}

port_busy() {   # 0 if something already listens on host:port
  (exec 3<>"/dev/tcp/$1/$2") 2>/dev/null  # opening a TCP connection succeeds only when something listens there
}

busy_msg() {   # busy_msg <port> <setting>: what to do when a port is taken
  # message when the port is taken: maybe K1 is still running ...
  printf 'port %s is already in use. If K1 is still running from an earlier start (for example its pid files were\n' "$1"
  # ... stop-all finds it by its port ...
  printf '      deleted with logs/), run ./stop-all.sh first - it finds K1 services by their port. Otherwise stop that\n'
  printf '      program or change %s in .env' "$2"  # ... or change the port setting
}

rotate() {   # move a big log aside before appending
  local f max; f="$(logf "$1")"; max=$(( ${LOG_MAX_MB:-20} * 1024 * 1024 ))  # log path and size limit (LOG_MAX_MB, default 20)
  # too big: keep it as <name>.log.1 and start a new file
  if [ -f "$f" ] && [ "$(wc -c < "$f")" -gt "$max" ]; then mv -f "$f" "$f.1"; fi
}

banner() {   # separator line at the top of each run in the log
  # one "starting" line per start in the service's log
  printf '\n===== %s %s starting (start-all.sh) =====\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" >> "$(logf "$1")"
}

LAUNCH=""   # detach services from this terminal so closing it does not stop them
# setsid: the service gets its own process group (stop-all kills the group); nohup elsewhere
if command -v setsid >/dev/null 2>&1; then LAUNCH="setsid"; elif command -v nohup >/dev/null 2>&1; then LAUNCH="nohup"; fi

note_log_dir() {   # .run/log-dir: this run's log folder, so stop-all and e2e/*.py find it without LOG_DIR set
  local d="$LOG_DIR"  # the folder this run logs to
  if [ "$WINDOWS" = 1 ] && command -v cygpath >/dev/null 2>&1; then d="$(cygpath -w "$d")"; fi   # /e/x -> E:\x (Python)
  printf '%s\n' "$d" > "$RUN_DIR/log-dir"  # one line: the absolute log folder
}

start_bg() {   # start_bg <name> <dir> <command...>: run in the background, append output to logs/<name>.log
  local name="$1" dir="$2" log; shift 2  # service name and folder; the rest is the command
  log="$(logf "$name")"; mkdir -p "$RUN_DIR"; note_log_dir  # the log path, .run/ and the log-dir note
  if [ -n "$SYS_PY" ]; then  # Python found: start through the log runner
    # through the log runner: it opens the log per line, so a deleted logs/ comes back with the next line (or within
    # FOLDER_CHECK_SECONDS while the service is quiet). exec: the pid is the runner; the service is its child and
    # shares its process group, so stop-all.sh stops both. The runner's own messages (if any) go to .run/<name>.out.
    ( cd "$dir" && exec $LAUNCH $SYS_PY "$RUNNER" "$log" -- "$@" < /dev/null > "$RUN_DIR/$name.out" 2>&1 ) &
  else
    # no Python (frontend started alone): plain redirection; a deleted logs/ then comes back on the next start
    ( cd "$dir" && exec $LAUNCH "$@" >> "$log" 2>&1 < /dev/null ) &
  fi
  local pid=$!  # the background process's pid (the runner, or the service)
  echo "$pid" > "$RUN_DIR/$name.pid"  # stop-all reads it from .run/<name>.pid
  rm -f "$OLD_PID_DIR/$name.pid" "$OLD_PID_DIR/$name.winpid" 2>/dev/null   # forget a pid file of an older version
  if [ "$WINDOWS" = 1 ] && [ -r "/proc/$pid/winpid" ]; then cat "/proc/$pid/winpid" > "$RUN_DIR/$name.winpid"; fi   # for taskkill
}

wait_healthy() {   # wait_healthy <name> <url> <seconds>: until the URL answers, the process dies, or time runs out
  local name="$1" url="$2" secs="$3" pid; pid="$(read_pid "$name")"  # service name, health URL, seconds to wait; and its pid
  local i  # loop counter
  for (( i = 0; i < secs; i++ )); do  # try once a second
    if http_ok "$url"; then ok "$(printf '%-9s' "$name") is up   $url"; return 0; fi  # answered: done
    if ! pid_alive "$pid"; then  # the process ended while starting
      warn "$name stopped while starting - last lines of $LOGS/$name.log:"  # show why: the end of its log
      tail -n 25 "$LOG_DIR/$name.log" 2>/dev/null | sed 's/^/      /'  # indented so it stands out
      return 1  # failed
    fi
    sleep 1  # wait a second and try again
  done
  warn "$name did not answer $url within ${secs}s - see $LOGS/$name.log"  # still no answer after secs seconds
  return 1  # failed
}

# ----------------------------------------------------------------------------- status
show_status() {
  local s pid port url  # per service: pid, port, health URL
  for s in agent backend frontend; do  # each service in turn
    pid="$(read_pid "$s")"  # from .run/<service>.pid
    case "$s" in  # its port and health URL
      agent) port="${AGENT_PORT:-8110}"; url="http://${AGENT_HOST:-127.0.0.1}:$port/health" ;;  # agent: /health on AGENT_PORT
      # backend: /health on BACKEND_PORT
      backend) port="${BACKEND_PORT:-8010}"; url="http://${BACKEND_HOST:-127.0.0.1}:$port/health" ;;
      # frontend: the sign-in page on FRONTEND_PORT
      frontend) port="${FRONTEND_PORT:-3010}"; url="http://${FRONTEND_HOST:-127.0.0.1}:$port/login" ;;
    esac
    # running and answering
    if pid_alive "$pid" && http_ok "$url"; then ok "$(printf '%-9s' "$s") running  pid $pid  port $port  log $LOGS/$s.log"
    # running but not answering (yet)
    elif pid_alive "$pid"; then warn "$(printf '%-9s' "$s") starting or unhealthy  pid $pid  ($LOGS/$s.log)"
    else say "  --  $(printf '%-9s' "$s") stopped"; fi  # not running
  done
}

# ============================================================================= main
ensure_env
load_env  # .env -> environment (the shell's own values win)
resolve_log_dir  # LOG_DIR -> an absolute folder inside this repository

if [ "$STATUS" = 1 ]; then show_status; exit 0; fi  # --status: report and stop

say "${B}K1 - starting: ${ONLY[*]}${N}   (logs in $LOGS/, stop with ./stop-all.sh)"  # what will start and where the logs go

# ---- Python 3.10+ (used to create the virtual environments)
SYS_PY=""
for c in python3 python "py -3"; do  # the first Python 3.10+ found
  # the version check runs that Python
  if $c -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then SYS_PY="$c"; break; fi
done
if wants agent || wants backend; then  # the agent and the backend are Python services
  # none found: stop with what to install
  [ -n "$SYS_PY" ] || die "Python 3.10 or newer is needed (python3 / python / py -3 not found or too old)"
fi

# ---- Node.js 20.9+ for the frontend
if wants frontend; then
  # the frontend needs Node.js and npm
  command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 || die "Node.js 20.9+ (with npm) is needed for the frontend - https://nodejs.org"
  # Next.js 16 needs Node 20.9 or newer
  node -e 'const [a,b]=process.versions.node.split(".").map(Number); process.exit(a>20||(a===20&&b>=9)?0:1)' \
    || die "Node.js $(node --version) is too old for Next.js 16; install 20.9 or newer"  # say which version is installed
fi

# ---- dependencies (only when missing or changed: a stamp file remembers what was installed)
setup_python() {   # setup_python <service dir> <extras>
  local dir="$1" extras="$2" py stamp want  # folder, pip extras, and helpers
  py="$(venv_py "$dir")"; stamp="$dir/.venv/.k1-installed"  # the venv's Python and the "installed" stamp
  want="$(cksum < "$dir/pyproject.toml" | cut -d' ' -f1)-$extras"   # changes when dependencies or extras change
  if [ ! -x "$py" ] && [ ! -f "$py" ]; then  # no virtual environment yet
    say "  ..  creating $dir/.venv"  # tell the user
    $SYS_PY -m venv "$dir/.venv" || die "could not create $dir/.venv"  # create it with the system Python
  fi
  # dependencies changed (or never installed): install
  if [ "$INSTALL" = 1 ] && [ "$(cat "$stamp" 2>/dev/null)" != "$want" ]; then
    local name; name="$( [ "$dir" = ai ] && echo agent || echo "$dir")"  # the log is named after the service (ai -> agent)
    # tell the user where the output goes
    say "  ..  installing $dir dependencies (first run takes a few minutes; output in $LOGS/$name.log)"
    # a header line in the log
    printf '\n===== %s installing %s[%s] =====\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$dir" "$extras" >> "$(logf "$name")"
    # upgrade pip, then install the folder as a package with its extras ...
    { "$py" -m pip install --upgrade pip && "$py" -m pip install -e "${dir}[${extras}]"; } >> "$(logf "$name")" 2>&1 \
      || die "pip install failed for $dir - see $LOGS/$name.log"  # ... and stop with where to look when it fails
    echo "$want" > "$stamp"  # remember what was installed
    ok "$dir dependencies installed"  # tell the user
  fi
}

if wants agent; then  # the agent service
  AI_EXTRAS="ollama,openai,anthropic,mongo,sqlite,dev"                              # every provider in env/ profiles + tests
  [ "${EMBEDDING_PROVIDER:-}" = "sentence_transformers" ] && AI_EXTRAS="$AI_EXTRAS,hf"   # big (PyTorch): only if used
  [ -n "${OTEL_ENDPOINT:-}" ] && AI_EXTRAS="$AI_EXTRAS,otel"                             # tracing exporter
  setup_python ai "$AI_EXTRAS"  # its venv with every provider's extras
fi
wants backend && setup_python backend "dev"  # the backend's venv (with its test tools)

if wants frontend && [ "$INSTALL" = 1 ]; then  # the frontend's node_modules
  # stamp file and a checksum of package-lock.json
  stamp="frontend/node_modules/.k1-installed"; want="$(cksum < frontend/package-lock.json | cut -d' ' -f1)"
  if [ "$(cat "$stamp" 2>/dev/null)" != "$want" ]; then  # the lock file changed (or never installed)
    say "  ..  installing frontend dependencies (npm ci; output in $LOGS/frontend.log)"  # tell the user
    printf '\n===== %s npm ci =====\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$(logf frontend)"  # a header line in frontend.log
    # npm ci: exactly the versions of package-lock.json
    ( cd frontend && npm ci --no-audit --no-fund ) >> "$(logf frontend)" 2>&1 || die "npm ci failed - see $LOGS/frontend.log"
    echo "$want" > "$stamp"  # remember what was installed
    ok "frontend dependencies installed"  # tell the user
  fi
fi

# ---- Ollama: running? Use the configured models, or the best installed ones (env/pick_ollama_models.py)
if wants agent && [ "$CHECKS" = 1 ] && { [ "${LLM_PROVIDER:-fake}" = ollama ] || [ "${EMBEDDING_PROVIDER:-hash}" = ollama ]; }; then
  OLLAMA="${OLLAMA_BASE_URL:-http://localhost:11434}"  # where Ollama listens
  # ask env/pick_ollama_models.py which installed models to use ...
  PICK="$("$(venv_py ai)" env/pick_ollama_models.py "$OLLAMA" "${LLM_PROVIDER:-fake}" "${LLM_MODEL:-qwen3:8b}" \
          "${EMBEDDING_PROVIDER:-hash}" "${EMBEDDING_MODEL:-nomic-embed-text}" "${EMBEDDING_DIM:-768}" "${LLM_MODEL_SMALL:-}")"
  while IFS= read -r line; do                      # KEY=VALUE lines from the picker
    line="${line%$'\r'}"  # Windows line endings
    case "$line" in  # each line of the answer
      ERROR=unreachable)  # Ollama does not answer
        # stop with what to do
        die "Ollama is not answering at $OLLAMA. Start the Ollama app (or run: ollama serve), then run this script again.
      Or switch .env to the offline profile:  python env/apply.py offline" ;;  # (the message ends here)
      NOTE=*) warn "${line#NOTE=}" ;;              # a substitution the person should know about
      # a setting to use for this run (exported, not written to .env)
      LLM_PROVIDER=*|LLM_MODEL=*|LLM_MODEL_SMALL=*|EMBEDDING_PROVIDER=*|EMBEDDING_MODEL=*|EMBEDDING_DIM=*)
        export "${line?}" ;;                       # this run only; .env is not changed
    esac
  done <<< "$PICK"  # the lines of the answer
  # how to describe the chat model ...
  CHAT="${LLM_PROVIDER}:${LLM_MODEL}"; [ "$LLM_PROVIDER" = fake ] && CHAT="built-in offline model"
  # ... and the embeddings
  EMB="${EMBEDDING_PROVIDER}:${EMBEDDING_MODEL}"; [ "$EMBEDDING_PROVIDER" = hash ] && EMB="offline hash embeddings"
  ok "models: chat $CHAT, embeddings $EMB (${EMBEDDING_DIM} dims)"  # one line: which models this run uses
fi

# ---- agent service
if wants agent; then
  # already running (pid file + process alive): nothing to do
  if pid_alive "$(read_pid agent)"; then ok "agent already running (pid $(read_pid agent))"
  else
    # the port is taken by something else: stop with advice
    port_busy "${AGENT_HOST:-127.0.0.1}" "${AGENT_PORT:-8110}" && die "$(busy_msg "${AGENT_PORT:-8110}" "AGENT_PORT (and AGENT_URL)")"
    rotate agent; banner agent  # new log file if too big, then the "starting" line
    # the index is checked (and built if needed) before the agent starts
    say "  ..  index: checking vectors + knowledge graph for ${EMBEDDING_PROVIDER:-hash}:${EMBEDDING_MODEL:-} ($LOGS/agent.log)"
    # build or update the vectors and the knowledge graph (only what changed) ...
    ( cd ai && "$(venv_py .)" -m scripts.ingest_knowledge --if-needed ) >> "$(logf agent)" 2>&1 \
      || die "building the index (vectors + knowledge graph) failed - see the end of $LOGS/agent.log"
    start_bg agent ai "$(venv_py .)" -m agent_api  # start the agent service in the background
    # wait up to 60 s for /health
    wait_healthy agent "http://${AGENT_HOST:-127.0.0.1}:${AGENT_PORT:-8110}/health" 60 || die "agent service did not start"
  fi
fi

# ---- backend
if wants backend; then
  # already running: nothing to do
  if pid_alive "$(read_pid backend)"; then ok "backend already running (pid $(read_pid backend))"
  else
    # the port is taken by something else: stop with advice
    port_busy "${BACKEND_HOST:-127.0.0.1}" "${BACKEND_PORT:-8010}" && die "$(busy_msg "${BACKEND_PORT:-8010}" "BACKEND_PORT (and BACKEND_URL)")"
    rotate backend; banner backend  # new log file if too big, then the "starting" line
    start_bg backend backend "$(venv_py .)" -m app  # start the backend in the background
    # wait up to 60 s for /health
    wait_healthy backend "http://${BACKEND_HOST:-127.0.0.1}:${BACKEND_PORT:-8010}/health" 60 || die "backend did not start"
  fi
fi

# ---- frontend
if wants frontend; then
  # already running: nothing to do
  if pid_alive "$(read_pid frontend)"; then ok "frontend already running (pid $(read_pid frontend))"
  else
    # the port is taken by something else: stop with advice
    port_busy "${FRONTEND_HOST:-127.0.0.1}" "${FRONTEND_PORT:-3010}" && die "$(busy_msg "${FRONTEND_PORT:-3010}" "FRONTEND_PORT")"
    rotate frontend; banner frontend  # new log file if too big, then the "starting" line
    export BACKEND_URL="${BACKEND_URL:-http://127.0.0.1:${BACKEND_PORT:-8010}}"   # read by the /api proxy
    export NEXT_TELEMETRY_DISABLED=1                                              # no usage pings to Vercel
    export NO_COLOR=1                                                             # plain text in the frontend log
    if [ "$PROD" = 1 ]; then  # --prod: optimised build
      say "  ..  building the frontend (next build; output in $LOGS/frontend.log)"  # tell the user
      # next build ...
      ( cd frontend && npm run build ) >> "$(logf frontend)" 2>&1 || die "next build failed - see $LOGS/frontend.log"
      # ... then serve it
      start_bg frontend frontend npm run start -- --hostname "${FRONTEND_HOST:-127.0.0.1}" --port "${FRONTEND_PORT:-3010}"
    else
      # default: the development server (hot reload)
      start_bg frontend frontend npm run dev -- --hostname "${FRONTEND_HOST:-127.0.0.1}" --port "${FRONTEND_PORT:-3010}"
    fi
    # /login is a static page: answering it means the server is up (the first dev compile can take ~20 s)
    wait_healthy frontend "http://${FRONTEND_HOST:-127.0.0.1}:${FRONTEND_PORT:-3010}/login" 120 || die "frontend did not start"
  fi
fi

say ""  # an empty line
# where to open K1 and what to try first
say "${B}K1 is running.${N}  Open http://${FRONTEND_HOST:-127.0.0.1}:${FRONTEND_PORT:-3010}  (sign in as carol, then as erin, and ask the same question; frank is the admin)"
say "  logs:   tail -F $LOGS/agent.log $LOGS/backend.log $LOGS/frontend.log"  # how to follow the logs
say "  status: ./start-all.sh --status      stop: ./stop-all.sh"  # how to check and stop

if [ "$FOLLOW" = 1 ]; then   # follow the logs; Ctrl+C stops everything that was started
  trap 'say ""; "$ROOT/stop-all.sh" "${ONLY[@]}"; exit 0' INT TERM  # Ctrl+C stops the services too
  files=(); for s in "${ONLY[@]}"; do files+=("$LOG_DIR/$s.log"); done  # the logs of the started services
  tail -n 0 -F "${files[@]}" &  # follow them in the background ...
  wait $!  # ... until Ctrl+C
fi

exit  # the whole script has been read before any of it ran (safe if this file is replaced while it runs)
}   # end of the block opened at the top
