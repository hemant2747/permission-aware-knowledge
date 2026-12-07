# logs/

One log file per service, written while `start-all.sh` / `start-all.ps1` runs the stack. The folder is generated and
not in git, and you can delete it **at any time, also while everything runs**: it comes back by itself.

**Where.** `logs/` in this repository by default. `LOG_DIR` (in `.env` or the shell) moves it: a path relative to the
repository, or an absolute one. The launcher in `E:\DEC-PROJECT-2026` (`start-k1.sh` / `start-k1.ps1`, settings in
`E:\DEC-PROJECT-2026\.env`) sets `LOG_DIR` so the three files below land in `E:\DEC-PROJECT-2026\logs\`;
`stop-k1.*` writes the `stopped` lines there too. The end-to-end checks read the same setting
(`LOG_DIR=E:/DEC-PROJECT-2026/logs python e2e/smoke.py`).

Files are **appended**: each start adds a line like `===== 2026-12-06 11:02:10 agent starting (start-all.sh) =====`
and `stop-all.*` adds a `stopped` line, so earlier runs stay readable. When a file grows past `LOG_MAX_MB` (default 20)
it is moved to `<name>.log.1` and a new file is started.

| File | Service | What is in it |
|---|---|---|
| `agent.log` | AI agent service (`ai/`, port 8110) | index builds (documents indexed, graph), one access line per request, one `ask` line per question (counts of citations, denials, injection findings - never the text), agent/LLM errors with stack traces, `data:` lines when `ai/data/` was recreated, `pip install` output on first run |
| `backend.log` | backend (`backend/`, port 8010) | one access line per request **with the signed-in user**, agent-call failures (unreachable, timeout, token mismatch), `data:` lines when `backend/data/` was recreated, `pip install` output |
| `frontend.log` | Next.js frontend (`frontend/`, port 3010) | server start, page requests (dev mode), one line per `/api` call proxied to the backend, server errors, browser console warnings/errors (dev mode), `npm ci` / `next build` output |

## Deleting logs/ while the stack runs

Every service is started through `tools/run_logged.py`, which appends the service's output to its log file. It
opens the file for each line and closes it again, so:

- the next line a service prints recreates `logs/` and its file. The first line of the new file explains the gap:
  `===== 2026-12-06 14:55:02 agent.log was missing (deleted) - recreated by run_logged.py =====`;
- when a service prints nothing, the runner still checks every `FOLDER_CHECK_SECONDS` (default 5) and recreates
  the folder and file, so `logs/` reappears within seconds anyway;
- nothing holds the files open, so on Windows you can delete `logs/` in Explorer while everything runs.

The process ids that `stop-all.*` needs are kept in `.run/` (not in `logs/`), so deleting `logs/` never stops
`stop-all` from finding the services. `.run/log-dir` records where the running stack writes its logs (also when the
`E:\DEC-PROJECT-2026` launcher moved them with `LOG_DIR`), so `stop-all.*`, `e2e/smoke.py` and `e2e/recreate.py`
use the same folder without `LOG_DIR` being set in your shell. Even without pid files (an older version kept them in `logs/.pids/`),
`stop-all` finds the K1 services by their ports and stops only processes that belong to this repository.

## One request across the services

All three logs use the same line format, and the same **request id** (`rid=...`) travels frontend -> backend -> agent:

```
2026-12-06 11:02:13,095 INFO  [frontend] proxy: rid=7f3a9c01d2e4 POST /k1/ask 200 470.2ms
2026-12-06 11:02:13,102 INFO  [backend] api: rid=7f3a9c01d2e4 user=carol POST /k1/ask 200 455.1ms
2026-12-06 11:02:13,481 INFO  [agent] api: rid=7f3a9c01d2e4 POST /v1/ask 200 412.8ms
```

Follow everything while you work:

```bash
tail -F logs/agent.log logs/backend.log logs/frontend.log       # Git Bash / Linux / macOS (-F follows a recreated file)
Get-Content logs\agent.log, logs\backend.log -Wait -Tail 20     # PowerShell
grep rid=7f3a9c01d2e4 logs/*.log                                # one request across all services
```

The whole `logs/` folder is git-ignored; this description lives in `docs/LOGS.md`.
