"""agent_api/__main__.py - `python -m agent_api` starts the agent service.

Purpose
    One start command that reads host, port and log level from the settings (AGENT_HOST, AGENT_PORT,
    LOG_LEVEL in .env), so start-all.sh, start-all.ps1, the Dockerfile and a developer all start it the same way.

Outcome
    uvicorn serving agent_api.main:app on AGENT_HOST:AGENT_PORT (default 127.0.0.1:8110), logging in the
    core/logs.py format to stderr (start-all.* append it to logs/agent.log).
    Options: --reload (restart on code changes, development only).

Used by
    start-all.sh, start-all.ps1, ai/Dockerfile, developers (run inside ai/).

Uses
    core/config.py, core/logs.py, uvicorn.
"""
from __future__ import annotations  # postponed annotations

import sys  # command-line flags

import uvicorn  # ASGI server

from core.config import get_settings  # host, port, log level
from core.logs import setup_logging  # log format for uvicorn


def main() -> None:  # used here by  and at module level
    """Start uvicorn with the configured host and port."""
    s = get_settings()  # reads .env (fails fast on bad values)
    cfg = setup_logging(s.log_level)  # our format, also for uvicorn's own lines
    uvicorn.run("agent_api.main:app", host=s.agent_host, port=s.agent_port, log_config=cfg,  # serve the app
                access_log=False,  # the request middleware writes one access line per request
                reload="--reload" in sys.argv[1:])  # optional auto-reload for development


if __name__ == "__main__":  # python -m agent_api
    main()  # start
