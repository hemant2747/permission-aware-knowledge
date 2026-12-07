"""app/__main__.py - `python -m app` starts the backend.

Purpose
    One start command that reads host, port and log level from the settings (BACKEND_HOST, BACKEND_PORT,
    LOG_LEVEL in .env), so start-all.sh, start-all.ps1, the Dockerfile and a developer start it the same way.

Outcome
    uvicorn serving app.main:app on BACKEND_HOST:BACKEND_PORT (default 127.0.0.1:8010), logging in the
    app/logs.py format to stderr (start-all.* append it to logs/backend.log). Option: --reload.

Used by
    start-all.sh, start-all.ps1, backend/Dockerfile, developers (run inside backend/).

Uses
    app/config.py, app/logs.py, uvicorn.
"""
from __future__ import annotations  # postponed annotations

import sys  # command-line flags

import uvicorn  # ASGI server

from .config import get_settings  # host, port, log level
from .logs import setup_logging  # log format for uvicorn


def main() -> None:  # used here by  and at module level
    """Start uvicorn with the configured host and port."""
    s = get_settings()  # reads .env (fails fast on bad values)
    cfg = setup_logging(s.log_level)  # our format, also for uvicorn's own lines
    uvicorn.run("app.main:app", host=s.backend_host, port=s.backend_port, log_config=cfg,  # serve the app
                access_log=False,  # the request middleware writes one access line per request
                reload="--reload" in sys.argv[1:])  # optional auto-reload for development


if __name__ == "__main__":  # python -m app
    main()  # start
