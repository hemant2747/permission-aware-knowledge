#!/usr/bin/env bash
# =============================================================================
# stop-all.sh - stop the services started by start-all.sh
#
# Purpose : read .run/<service>.pid and stop each service together with its child processes
#           (log runner -> npm -> node -> next workers; log runner -> uvicorn), politely first (TERM, up to 10 s),
#           then forcefully. Pid files of a run started by an older start-all (logs/.pids/) are read too.
#           No pid file (deleted with logs/ or .run/)? The service is found by its port instead: whatever listens on
#           AGENT_PORT / BACKEND_PORT / FRONTEND_PORT is stopped ONLY if it is that K1 service of THIS repository
#           (its command line names the service and its path or working folder is inside this repository) -
#           another program on the port is left alone and reported.
#           Stops in reverse dependency order: frontend, backend, agent. Writes a "stopped" line into each
#           service's log so the appended history shows where a run ended.
# Used by : you (./stop-all.sh), make stop, start-all.sh (Ctrl+C after --follow), CI job e2e (always, at the end).
# Outcome : each K1 service stopped with its children; a "stopped" line in its log; pid files removed; exit code 0.
# Usage   : ./stop-all.sh                 stop everything
#           ./stop-all.sh frontend        stop only some services (agent | backend | frontend)
# Works on : Linux, macOS, Windows Git Bash (uses taskkill /T there; the port search runs stop-all.ps1 -ByPortOnly).
#            PowerShell: stop-all.ps1.
# =============================================================================
{   # the whole script is one block: bash reads it completely before running it, so replacing or editing this
    # file while it runs (a git pull, an update) cannot make the running copy read half-new lines
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # repository root
RUN_DIR="$ROOT/.run"                                    # pid files written by start-all.sh
OLD_PID_DIR="$ROOT/logs/.pids"                          # where older versions kept them
# Git Bash / MSYS / Cygwin = Windows (taskkill and the PowerShell port search are used there)
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) WINDOWS=1 ;; *) WINDOWS=0 ;; esac

SERVICES=("$@")  # services named on the command line (none = all three)
[ ${#SERVICES[@]} -eq 0 ] && SERVICES=(frontend backend agent)   # reverse of the start order

descendants() {   # every child, grandchild ... of a pid (Linux/macOS)
  local c  # child pid of the loop
  # every child (deepest first), then the child itself
  for c in $(pgrep -P "$1" 2>/dev/null); do descendants "$c"; echo "$c"; done
}

env_val() {   # env_val <NAME>: the shell's value, else the last NAME=... line of .env (same rule as start-all.sh)
  local v="${!1:-}"  # the shell's value of that variable, if any
  # else the last NAME=... line of .env
  if [ -z "$v" ] && [ -f "$ROOT/.env" ]; then v="$(sed -n "s/^$1=//p" "$ROOT/.env" | tail -n 1 | tr -d '\r')"; fi
  printf '%s' "$v"  # -> the value (empty when not set)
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

log_dir() {   # the log folder: LOG_DIR from the shell, else where start-all wrote this run's logs (.run/log-dir),
               # else LOG_DIR in .env (relative = relative to this repository), default logs - always inside this
               # repository (a folder outside it is ignored, like start-all.sh does)
  local d="${LOG_DIR:-}"
  # else what start-all noted for this run
  if [ -z "$d" ] && [ -s "$RUN_DIR/log-dir" ]; then d="$(head -n 1 "$RUN_DIR/log-dir" | tr -d '\r')"; fi
  [ -n "$d" ] || d="$(env_val LOG_DIR)"; d="${d:-logs}"  # else LOG_DIR in .env, else logs
  d="${d//\\//}"                                        # E:\x\logs -> E:/x/logs
  case "$d" in /*|[A-Za-z]:/*) ;; *) d="$ROOT/$d" ;; esac  # absolute stays, relative is anchored at the repository
  if [ "$WINDOWS" = 1 ] && command -v cygpath >/dev/null 2>&1; then d="$(cygpath -u "$d")"; fi   # E:/x -> /e/x
  inside_repo "$d" || d="$ROOT/logs"                      # never outside this repository
  printf '%s' "$d"  # -> the absolute log folder
}

port_of() {   # port_of <service>: the port it listens on
  local p  # the configured port
  case "$1" in  # per service
    agent) p="$(env_val AGENT_PORT)"; printf '%s' "${p:-8110}" ;;  # agent: AGENT_PORT, default 8110
    backend) p="$(env_val BACKEND_PORT)"; printf '%s' "${p:-8010}" ;;  # backend: BACKEND_PORT, default 8010
    frontend) p="$(env_val FRONTEND_PORT)"; printf '%s' "${p:-3010}" ;;  # frontend: FRONTEND_PORT, default 3010
  esac
}

stopped_line() {   # stopped_line <service> <how>: the "stopped" marker in the service's log
  local dir; dir="$(log_dir)"                            # where the service logged
  mkdir -p "$dir"                                        # logs/ may have been deleted: recreate it
  # one "stopped" line at the end of the service's log
  printf '===== %s %s stopped (stop-all.sh%s) =====\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" "$2" >> "$dir/$1.log"
}

kill_tree() {   # kill_tree <pid>: TERM the process, its group and its descendants; KILL what is left after 10 s
  local pid="$1" tree i  # the pid, its descendants, loop counter
  tree="$(descendants "$pid") $pid"                     # children first, then the process itself
  kill -TERM -- "-$pid" 2>/dev/null                      # process group (started with setsid on Linux)
  kill -TERM $tree 2>/dev/null                           # and each process (macOS / no setsid)
  for (( i = 0; i < 20; i++ )); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done  # wait up to 10 s for it to end
  kill -KILL $tree 2>/dev/null                           # anything still alive after 10 s
}

# ----------------------------------------------------------------------------- finding a service by its port
listen_pid() {   # listen_pid <port>: pid of the process listening on that TCP port (Linux/macOS), or nothing
  local hex inode fd  # port in hex, socket inode, file descriptor
  if [ -r /proc/net/tcp ]; then   # Linux: the kernel's socket table (state 0A = LISTEN), then who holds that socket
    hex="$(printf ':%04X' "$1")"  # /proc/net/tcp lists ports as upper-case hex (":1F72")
    # sockets in LISTEN state (0A) on that port -> their inode
    for inode in $(awk -v h="$hex" '$4 == "0A" && toupper($2) ~ h"$" {print $10}' /proc/net/tcp /proc/net/tcp6 2>/dev/null); do
      fd="$(find /proc/[0-9]*/fd -maxdepth 1 -lname "socket:\[$inode\]" 2>/dev/null | head -n 1)"   # /proc/<pid>/fd/<n>
      # found: print the pid (the folder name under /proc) and stop
      if [ -n "$fd" ]; then fd="${fd#/proc/}"; printf '%s\n' "${fd%%/*}"; return; fi
    done
  fi
  if command -v lsof >/dev/null 2>&1; then   # macOS (and Linux without /proc access)
    lsof -nP -t -iTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -n 1  # macOS: lsof lists the listening process
  fi
}

proc_text() {   # proc_text <pid>: its command line and working folder, for the ownership check
  local cwd  # the process's working folder
  cwd="$(readlink "/proc/$1/cwd" 2>/dev/null)"           # Linux
  [ -n "$cwd" ] || cwd="$(lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"   # macOS
  printf '%s %s' "$(ps -o args= -p "$1" 2>/dev/null)" "$cwd"  # -> "<command line> <working folder>"
}

ours() {   # ours <pid> <service>: true if the process is that K1 service (or its log runner) of this repository
  local t; t="$(proc_text "$1")"  # what the process runs and where
  [[ "$t" == *"$ROOT"* ]] || return 1                    # started from somewhere else: not ours
  case "$2" in  # the service decides what its command line must contain
    agent) [[ "$t" == *agent_api* ]] ;;                  # python -m agent_api
    backend) [[ "$t" =~ -m[[:space:]]+app([[:space:]]|$) ]] ;;   # python -m app
    frontend) [[ "$t" == *next* ]] ;;                    # next dev / next start / next-server
  esac
}

stop_by_port() {   # stop_by_port <service>: no pid file - stop it if this repository's service holds its port
  local s="$1" port pid top parent i  # service, port, pids, loop counter
  port="$(port_of "$s")"  # AGENT_PORT / BACKEND_PORT / FRONTEND_PORT
  if [ "$WINDOWS" = 1 ]; then                            # Git Bash: Windows processes -> PowerShell does the search
    # Windows: stop-all.ps1 finds and stops it by port ...
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w "$ROOT/stop-all.ps1")" -ByPortOnly "$s" \
      | tr -d '\r'
    return  # done (PowerShell did it)
  fi
  pid="$(listen_pid "$port")"  # who listens on the port
  if [ -z "$pid" ]; then printf '  --  %-9s not running\n' "$s"; return; fi  # nobody: the service is not running
  if ! ours "$pid" "$s"; then                            # someone else's program: never touch it
    # someone else's program: never touch it ...
    printf '  !!  %-9s not stopped: port %s is used by another program (pid %s: %s)\n' "$s" "$port" "$pid" \
      "$(ps -o comm= -p "$pid" 2>/dev/null)"
    return  # done
  fi
  top="$pid"                                             # climb to the top of the service's own chain
  for (( i = 0; i < 6; i++ )); do                        # (next-server -> next dev -> sh, or uvicorn -> log runner)
    parent="$(ps -o ppid= -p "$top" 2>/dev/null | tr -d ' ')"  # the parent of the current top
    # still a K1 process of this service: climb one level; else stop climbing
    if [ -n "$parent" ] && [ "$parent" != 1 ] && ours "$parent" "$s"; then top="$parent"; else break; fi
  done
  kill_tree "$top"                                       # the whole chain below it
  stopped_line "$s" ", found by port $port"  # "stopped" line in the service's log
  printf '  ok  %-9s stopped (no pid file; found by port %s, pid %s)\n' "$s" "$port" "$top"  # tell the user how it was found
}

# ----------------------------------------------------------------------------- one service
stop_one() {
  local s="$1" pid dir="$RUN_DIR"  # service, its pid, the folder its pid file is in
  [ -f "$RUN_DIR/$s.pid" ] || dir="$OLD_PID_DIR"           # started by an older start-all.sh
  pid="$(cat "$dir/$s.pid" 2>/dev/null)"  # the stored pid
  if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then   # no pid file, or a stale one
    rm -f "$dir/$s.pid" "$dir/$s.winpid" "$RUN_DIR/$s.out"  # forget the stale pid file
    stop_by_port "$s"                                      # still running without a pid file?
    return  # done
  fi
  if [ "$WINDOWS" = 1 ] && [ -f "$dir/$s.winpid" ]; then  # Windows: taskkill ends the whole Windows process tree
    taskkill //F //T //PID "$(cat "$dir/$s.winpid")" >/dev/null 2>&1   # whole Windows process tree
  else
    kill_tree "$pid"                                       # runner, service and children
  fi
  stopped_line "$s" ""  # "stopped" line in the service's log
  rm -f "$dir/$s.pid" "$dir/$s.winpid" "$RUN_DIR/$s.out"  # forget the pid file
  printf '  ok  %-9s stopped (pid %s)\n' "$s" "$pid"  # tell the user
}

for s in "${SERVICES[@]}"; do  # each service asked for (frontend, backend, agent by default)
  # known name: stop it; else say so
  case "$s" in agent|backend|frontend) stop_one "$s" ;; *) echo "unknown service '$s' (agent | backend | frontend)" >&2 ;; esac
done

exit  # the whole script has been read before any of it ran (safe if this file is replaced while it runs)
}   # end of the block opened at the top
