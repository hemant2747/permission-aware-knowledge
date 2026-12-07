"""app/config.py - every setting of the backend (API gateway), read from environment variables and .env.

Purpose
    The backend is the only service users talk to (through the Next.js frontend). It authenticates the caller,
    checks roles, and forwards the work to the AI agent service. Its settings:

        BACKEND_HOST / BACKEND_PORT   where it listens (127.0.0.1:8010)
        AGENT_URL                     where the agent service listens (http://127.0.0.1:8110)
        AGENT_SERVICE_TOKEN           shared secret sent to the agent in X-Service-Token (same value in both services)
        AGENT_TIMEOUT_S               how long to wait for the agent (an answer from a local LLM can take a while)
        AUTH_MODE                     dev (local HS256 tokens) | entra (Microsoft Entra ID access tokens)
        RATE_LIMIT_PER_MINUTE         questions per user per minute (0 = off)
        CORS_ORIGINS                  browser origins allowed to call the API directly (the frontend proxies anyway)

Outcome
    get_settings() returns one cached Settings object; bad values stop the backend at start-up.
    Load order, highest wins: real environment variables > backend/.env (optional) > the shared repo .env
    > defaults below. Variables meant for the agent service or the frontend are ignored (extra="ignore").

Used by
    app/main.py, app/auth.py, app/agent_client.py, app/routes.py, app/__main__.py.

Uses
    pydantic-settings. Paths in this service's comments (app/..., data/...) are relative to backend/.

Tested by
    tests/test_api.py (via tests/conftest.py, which pins the settings).
"""
from __future__ import annotations  # "str | None" on Python 3.10

from functools import lru_cache  # parse .env once per process
from pathlib import Path  # file-system paths
from typing import Literal  # allowed values

from pydantic import field_validator, model_validator  # value hooks
from pydantic_settings import BaseSettings, SettingsConfigDict  # env vars + .env loader

# used by backend/app/bootstrap.py (heal); used here by Settings, Settings._anchor and at module level
ROOT = Path(__file__).resolve().parent.parent  # the backend/ service folder (app/config.py -> app -> backend)
# used here by Settings
REPO_ROOT = ROOT.parent  # the repository root, where the shared .env lives


class Settings(BaseSettings):  # used here by get_settings
    """Backend settings. Each field maps to an UPPER_CASE environment variable."""

    # shared repo .env first, then an optional backend/.env that overrides it; unknown variables are ignored
    model_config = SettingsConfigDict(env_file=(REPO_ROOT / ".env", ROOT / ".env"), env_file_encoding="utf-8",
                                      # settings of the other services in the shared .env are ignored, not an error
                                      extra="ignore")

    # ------------------------------------------------------------------ runtime
    env: Literal["local", "dev", "staging", "prod"] = "local"  # dev tokens only work in "local"
    log_level: str = "INFO"  # Python logging level (app/logs.py)
    backend_host: str = "127.0.0.1"  # bind address (0.0.0.0 inside Docker)
    backend_port: int = 8010  # API port; the frontend's BACKEND_URL points here
    cors_origins: str = "http://localhost:3010,http://127.0.0.1:3010"  # comma-separated browser origins

    # ------------------------------------------------------------------ agent service (app/agent_client.py)
    agent_url: str = "http://127.0.0.1:8110"  # base URL of the AI agent service
    agent_service_token: str = ""  # shared secret; must equal the agent's AGENT_SERVICE_TOKEN
    agent_timeout_s: float = 300.0  # seconds to wait for one agent call (an inline LLM response can be slow)

    # ------------------------------------------------------------------ auth (app/auth.py)
    auth_mode: Literal["dev", "entra"] = "dev"  # dev = local HS256 tokens; entra = Microsoft Entra ID tokens
    jwt_secret: str = "change-me-local-only-32-bytes-minimum!!"  # signing key for dev tokens only
    entra_tenant_id: str = ""  # Entra tenant GUID (auth_mode=entra)
    entra_audience: str = ""  # expected "aud" claim of Entra tokens (your API's app ID URI)
    entra_default_clearance: int = 0  # clearance for Entra users without a "Clearance.N" app role (0 = public only)
    rate_limit_per_minute: int = 30  # questions per user per minute (/k1/ask, /k1/ask/stream); 0 = no limit
    users_file: Path = ROOT / "data" / "users.json"  # dev users (AUTH_MODE=dev); recreated from seed/ (app/bootstrap.py)
    # how often (seconds) the backend checks that the folder of users_file (backend/data/) is complete and recreates it
    # from backend/seed/ if it was deleted (app/datawatch.py); also checked before every request. 0 = requests only
    folder_check_seconds: float = 5.0
    group_map_file: Path = ROOT / "data" / "group_map.json"  # optional Entra group GUID -> name mapping

    # run by pydantic every time Settings is built
    @field_validator("users_file", "group_map_file")  # after the value is read
    @classmethod  # pydantic passes the class, not an instance
    def _anchor(cls, v: Path) -> Path:  # -> the path anchored at backend/ when it was relative
        """Relative paths are relative to backend/, whatever the working directory."""
        return v if v.is_absolute() else ROOT / v  # absolute kept, relative anchored

    # run by pydantic every time Settings is built
    @model_validator(mode="after")  # once all fields are loaded
    def _check(self) -> "Settings":  # -> self, or a ValueError naming what is missing (the backend then refuses to start)
        """Fail fast on unsafe or incomplete combinations."""
        if self.env != "local" and self.auth_mode == "dev":  # dev tokens are for laptops only
            raise ValueError("AUTH_MODE=dev is only allowed with ENV=local")  # stop at start-up
        if self.auth_mode == "entra" and not (self.entra_tenant_id and self.entra_audience):  # incomplete Entra config
            raise ValueError("AUTH_MODE=entra needs ENTRA_TENANT_ID and ENTRA_AUDIENCE")  # stop at start-up
        if self.env != "local" and len(self.agent_service_token) < 16:  # shared environments need a real secret
            raise ValueError("AGENT_SERVICE_TOKEN must be set (16+ characters) outside ENV=local")  # stop at start-up
        return self  # validated settings

    # used by backend/app/main.py (create_app)
    @property
    def cors_list(self) -> list[str]:  # -> CORS_ORIGINS as a list ("a, b" -> ["a", "b"])
        """CORS_ORIGINS as a list."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]  # trimmed, empty dropped

    # used by agent_api/main.py (create_app, ready); agent_api/routes.py (admin_stats); backend/app/main.py (lifespan, ready);
    #   k1/evaluate.py (evaluate); scripts/demo.py (main); scripts/doctor.py (main); tested in test_platform.py
    def describe(self) -> dict:
        """Safe summary for /ready (never secrets)."""
        return {"env": self.env, "auth_mode": self.auth_mode, "agent_url": self.agent_url,  # where requests go
                "service_token_set": bool(self.agent_service_token)}  # whether the shared secret is configured


# used by backend/app/__main__.py (main); backend/app/agent_client.py (_get_client); backend/app/auth.py (_decode, _dev_users,
#   _group_map); backend/app/bootstrap.py (_targets, ensure_data, heal); backend/app/main.py (create_app, lifespan); tested in
#   backend/conftest.py, backend/test_api.py
@lru_cache(maxsize=1)  # one Settings object per process (tests clear it)
def get_settings() -> Settings:  # -> the one Settings object of this process (reset by tests)
    """The one way the backend reads configuration."""
    return Settings()  # env vars + .env, validated
