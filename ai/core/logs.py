"""core/logs.py - one log format for the agent service, including uvicorn's own messages.

Purpose
    Every line the agent service prints has the same shape, so logs/agent.log is easy to read and grep:

        2026-12-06 11:02:13,481 INFO  [agent] api: rid=7f3a9c01d2e4 POST /v1/detect 200 412.8ms

    The service writes to stdout/stderr only (twelve-factor style). start-all.sh / start-all.ps1 append that
    output to logs/agent.log, so a restart adds to the file instead of replacing it. Run by hand
    (python -m agent_api) the same lines simply appear in the terminal.

Outcome
    setup_logging(level)  -> configures the root logger and returns a dictConfig for uvicorn.run(log_config=...)
                             so uvicorn's start-up and error messages use the same format.

Used by
    agent_api/__main__.py (process start), agent_api/main.py (create_app).

Uses
    Python logging only.
"""
from __future__ import annotations  # postponed annotations

import logging  # standard logging
import logging.config  # dictConfig

# used here by  and at module level
SERVICE = "agent"  # tag shown in every line; the backend uses [backend], the frontend [frontend]
# used here by log_config
FORMAT = f"%(asctime)s %(levelname)-5s [{SERVICE}] %(name)s: %(message)s"  # timestamp, level, service, logger, text


def log_config(level: str = "INFO") -> dict:  # used here by setup_logging
    """dictConfig shared by our loggers and uvicorn's (uvicorn, uvicorn.error; access log is off - we log requests)."""
    return {  # the logging.dictConfig dictionary: one line per record to stderr (run_logged.py writes it to the log file)
        "version": 1,  # dictConfig schema version (always 1)
        "disable_existing_loggers": False,  # keep loggers created at import time (k1.*, core.*)
        "formatters": {"plain": {"format": FORMAT}},  # one formatter for everything
        "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain",  # print to stderr
                                 "stream": "ext://sys.stderr"}},  # stderr is unbuffered: lines reach the log at once
        "root": {"level": level.upper(), "handlers": ["console"]},  # every logger propagates here
        "loggers": {  # uvicorn's loggers: no own handlers, propagate to root so the format is ours
            "uvicorn": {"level": level.upper(), "handlers": [], "propagate": True},  # start-up / shutdown messages
            "uvicorn.error": {"level": level.upper(), "handlers": [], "propagate": True},  # server errors
            "uvicorn.access": {"level": "WARNING", "handlers": [], "propagate": True},  # our middleware logs requests
            "httpx": {"level": "WARNING", "handlers": [], "propagate": True},  # Ollama/OpenAI clients log every call at INFO
        },
    }


def setup_logging(level: str = "INFO") -> dict:  # used by agent_api/__main__.py (main); agent_api/main.py (create_app)
    """Apply the configuration to this process and return it (for uvicorn.run(log_config=...))."""
    cfg = log_config(level)  # build the dict
    logging.config.dictConfig(cfg)  # apply it now, so log lines before uvicorn starts are formatted too
    return cfg  # uvicorn applies it again when it starts (same result)
