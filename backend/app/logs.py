"""app/logs.py - one log format for the backend, including uvicorn's own messages.

Purpose
    Every backend line looks like the agent's, tagged [backend], so logs/backend.log and logs/agent.log can be
    read side by side and joined on the request id:

        2026-12-06 11:02:13,102 INFO  [backend] api: rid=7f3a9c01d2e4 user=carol POST /k1/ask 200 455.1ms

    The backend writes to stderr only; start-all.sh / start-all.ps1 append it to logs/backend.log.

Outcome
    setup_logging(level) -> configures logging now and returns the dictConfig for uvicorn.run(log_config=...).

Used by
    app/__main__.py, app/main.py.

Uses
    Python logging only.
"""
from __future__ import annotations  # postponed annotations

import logging.config  # dictConfig

# used here by  and at module level
SERVICE = "backend"  # tag shown in every line
# used here by log_config
FORMAT = f"%(asctime)s %(levelname)-5s [{SERVICE}] %(name)s: %(message)s"  # timestamp, level, service, logger, text


def log_config(level: str = "INFO") -> dict:  # used here by setup_logging
    """dictConfig for our loggers and uvicorn's (uvicorn's access log is off - the middleware logs requests)."""
    return {  # the logging.dictConfig dictionary: one line per record to stderr (run_logged.py writes it to logs/backend.log)
        "version": 1,  # dictConfig schema version
        "disable_existing_loggers": False,  # keep loggers created at import time
        "formatters": {"plain": {"format": FORMAT}},  # one formatter
        "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain",  # print to stderr
                                 "stream": "ext://sys.stderr"}},  # unbuffered
        "root": {"level": level.upper(), "handlers": ["console"]},  # everything propagates here
        "loggers": {  # uvicorn's loggers use our handler through the root
            "uvicorn": {"level": level.upper(), "handlers": [], "propagate": True},  # start-up / shutdown
            "uvicorn.error": {"level": level.upper(), "handlers": [], "propagate": True},  # server errors
            "uvicorn.access": {"level": "WARNING", "handlers": [], "propagate": True},  # replaced by our access log
            "httpx": {"level": "WARNING", "handlers": [], "propagate": True},  # the agent client would log every call
        },
    }


def setup_logging(level: str = "INFO") -> dict:  # used by backend/app/__main__.py (main); backend/app/main.py (create_app)
    """Apply the configuration and return it."""
    cfg = log_config(level)  # build
    logging.config.dictConfig(cfg)  # apply now
    return cfg  # for uvicorn
