"""agent_api/security.py - only the backend may call the agent service.

Purpose
    The agent service has no users; it trusts exactly one caller, the backend. Every /v1 request must carry
    the shared secret AGENT_SERVICE_TOKEN in the X-Service-Token header. End-user authentication (dev JWT or
    Entra ID) and the Admin-role check happen in the backend, which then tells the agent who approved
    (the "approver" field) - which is why the agent must never be reachable by anyone else.

    Defence in depth:
      * AGENT_HOST=127.0.0.1 by default: the port is not reachable from other machines;
      * the token is compared in constant time (hmac.compare_digest) so timing does not leak it;
      * outside ENV=local the service refuses to start without a token (core/config.py).

Outcome
    require_service_token -> FastAPI dependency; HTTP 401 when the header is missing or wrong.
                             With ENV=local and no token configured, calls are allowed and a warning is logged
                             once (handy for a first run; start-all.sh always generates a token).

Used by
    agent_api/routes.py (router dependency), agent_api/main.py (/metrics).

Uses
    core/config.py (AGENT_SERVICE_TOKEN, ENV).
"""
from __future__ import annotations  # postponed annotations

import hmac  # constant-time comparison
import logging  # warning when no token is configured

from fastapi import Header, HTTPException  # header extraction, errors

from core.config import get_settings  # the shared secret

# used here by require_service_token
log = logging.getLogger("security")  # logger "security"
# used here by require_service_token
_warned = False  # log the "no token" warning only once


# used by agent_api/main.py (create_app, metrics); agent_api/routes.py
# FastAPI dependency on every /v1 route: 401 unless X-Service-Token matches AGENT_SERVICE_TOKEN
def require_service_token(x_service_token: str | None = Header(default=None)) -> None:
    """Allow the request only if X-Service-Token matches AGENT_SERVICE_TOKEN."""
    global _warned  # module-level flag
    expected = get_settings().agent_service_token  # configured secret
    if not expected:  # only possible with ENV=local (config refuses otherwise)
        if not _warned:  # first time
            # visible in logs/agent.log
            # only possible with ENV=local (config.py refuses an empty token elsewhere)
            log.warning("AGENT_SERVICE_TOKEN is empty - accepting unauthenticated calls (ENV=local only)")
            _warned = True  # do not repeat
        return  # allowed
    if not x_service_token or not hmac.compare_digest(x_service_token, expected):  # missing or wrong
        raise HTTPException(401, "invalid or missing X-Service-Token")  # the backend sends it; nobody else should
