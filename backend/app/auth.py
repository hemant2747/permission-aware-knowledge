"""app/auth.py - authentication: every request becomes a Principal (who, which tenant, groups, clearance, roles).

Purpose
    Validate the bearer token on each request and turn it into a Principal. In K1 the Principal IS the permission
    scope: tenant, groups and clearance decide which documents the agent may search for this caller, so they must
    come from a validated token - never from a request body or a header the browser controls.

    AUTH_MODE=dev    HS256 tokens minted by POST /auth/dev-token from data/users.json (only when ENV=local).
                     The frontend's sign-in page lists these users (GET /auth/dev-users): alice (engineering,
                     on-call), bob (finance), carol (CFO), dave (HR confidential), erin (intern), frank (security,
                     Admin), gina (legal), zed (another tenant).
    AUTH_MODE=entra  Microsoft Entra ID (Azure AD) access tokens, RS256, validated against the tenant's
                     JWKS keys, audience and issuer. Claims mapping:
                        preferred_username / oid -> principal id;  name -> display name
                        tid    -> tenant
                        groups -> groups (GUIDs mapped to names via data/group_map.json if present)
                        roles  -> app roles: "Admin" (ingest, audit, evaluation) and "Clearance.0" .. "Clearance.3"
                                  (the highest one wins; none -> ENTRA_DEFAULT_CLEARANCE)

Outcome
    get_principal  -> FastAPI dependency: Principal or HTTP 401
    require_admin  -> FastAPI dependency: Principal with the Admin role or HTTP 403
    rate_limit     -> FastAPI dependency: Principal, or HTTP 429 after RATE_LIMIT_PER_MINUTE questions a minute
    mint_dev_token -> signed dev JWT (HTTP 403 outside ENV=local, 404 for unknown users)
    dev_users      -> [{id, name, title, roles, groups, clearance, tenant}] for the sign-in page (ENV=local only)

Used by
    app/main.py (/auth/dev-token, /auth/dev-users, /auth/me, /metrics), app/routes.py (every /k1 route).

Uses
    app/config.py (AUTH_MODE, JWT_SECRET, ENTRA_*, USERS_FILE, GROUP_MAP_FILE, RATE_LIMIT_PER_MINUTE), PyJWT,
    FastAPI security helpers.
"""
from __future__ import annotations  # postponed annotations

import json  # read users.json / group_map.json
import re  # Clearance.N app roles
import threading  # rate-limit buckets are shared by request threads
import time  # token issue / expiry times, rate-limit windows
from collections import defaultdict, deque  # per-user request timestamps
from functools import lru_cache  # cache the JWKS client and group map

import jwt  # PyJWT: encode/decode/verify JWTs
from fastapi import Depends, HTTPException, Request, status  # dependency injection, request, HTTP errors
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer  # reads "Authorization: Bearer <token>"
from pydantic import BaseModel, Field  # Principal model

from .bootstrap import ensure_data  # recreate backend/data/ if it was deleted
from .config import get_settings  # auth settings

# used here by get_principal
bearer = HTTPBearer(auto_error=False)  # auto_error=False: we return our own 401 message when the header is missing


# used here by _decode, mint_dev_token
DEV_ISSUER = "k1-knowledge-dev"  # "iss" of dev tokens (checked on decode)
# used here by principal_from_claims
CLEARANCE_ROLE = re.compile(r"^Clearance\.([0-3])$")  # Entra app role "Clearance.2" -> clearance 2


# used by backend/app/main.py (me, metrics); backend/app/routes.py (admin_cache_clear, admin_eval_start, admin_eval_status); used
#   here by get_principal, principal_from_claims, rate_limit, require_admin
class Principal(BaseModel):
    """The authenticated caller, as the agents and the audit log see it."""

    id: str  # user id (dev: users.json key; Entra: preferred_username or object id)
    tenant: str  # tenant id: documents of other tenants are invisible
    groups: list[str] = Field(default_factory=list)  # group names: decide which documents are readable
    clearance: int = 0  # 0..3: may read documents with sensitivity <= clearance
    roles: list[str] = Field(default_factory=list)  # app roles, e.g. ["Admin"]
    name: str = ""  # display name
    title: str = ""  # job title (display only)

    # used by backend/app/main.py (me); used here by require_admin; tested in backend/test_api.py
    @property
    def is_admin(self) -> bool:  # -> True when the user has the Admin role (the admin routes require it)
        """Admins may re-index, read the audit log and run the evaluation."""
        return "Admin" in self.roles  # role from the token

    def identity(self) -> dict:  # used by backend/app/routes.py (ask, ask_stream, document)
        """What the agent service needs to scope a search: sent with every /v1 call."""
        # what the backend sends to the agent: id, tenant, groups, clearance (and name/title for display)
        return {"id": self.id, "tenant": self.tenant, "groups": self.groups, "clearance": self.clearance,
                "title": self.title}  # the agent's k1.acl.User


def _dev_users() -> dict:  # used here by dev_users, mint_dev_token
    """users.json, but only in local dev mode."""
    s = get_settings()  # current configuration
    if s.env != "local" or s.auth_mode != "dev":  # never expose or mint dev identities outside local dev mode
        raise HTTPException(status.HTTP_403_FORBIDDEN, "dev tokens are disabled outside ENV=local")  # refuse
    ensure_data()  # users.json comes back from backend/seed/ if backend/data/ was deleted
    return json.loads(s.users_file.read_text(encoding="utf-8"))  # {"frank": {...}, "erin": {...}}


def dev_users() -> list[dict]:  # used by backend/app/main.py (list_dev_users)
    """The dev users for the frontend's sign-in page (no secrets; groups and clearance help explain the demo)."""
    return [{"id": k, "name": v.get("name", k), "title": v.get("title", ""), "roles": v.get("roles", []),  # one per user
             # the sign-in list shows each user's groups, clearance and tenant
             "groups": v.get("groups", []), "clearance": v.get("clearance", 0), "tenant": v.get("tenant", "")}
            for k, v in _dev_users().items()]  # one entry per user in backend/data/users.json


def mint_dev_token(user_id: str, ttl_s: int = 3600) -> str:  # used by backend/app/main.py (dev_token)
    """Create a dev token for a user from data/users.json (local development only)."""
    s = get_settings()  # current configuration
    users = _dev_users()  # 403 outside local dev mode
    if user_id not in users:  # user not in users.json
        raise HTTPException(404, "unknown user")  # not found
    u = users[user_id]  # the user's tenant, groups, clearance and roles
    now = int(time.time())  # seconds since epoch
    # the dev token's claims: subject, tenant, groups, clearance ...
    claims = {"sub": user_id, "tid": u["tenant"], "groups": u["groups"], "clearance": int(u.get("clearance", 0)),
              # ... roles, display name and job title
              "roles": u.get("roles", []), "name": u.get("name", user_id), "title": u.get("title", ""),
              "iat": now, "exp": now + ttl_s,  # issued at / expires (1 hour by default)
              "iss": DEV_ISSUER}  # issuer checked on decode
    return jwt.encode(claims, s.jwt_secret, algorithm="HS256")  # signed with JWT_SECRET


# used here by _decode
@lru_cache(maxsize=1)  # one JWKS client per process; it caches Entra's signing keys
def _jwks_client() -> jwt.PyJWKClient:  # -> the Entra ID signing-key client (cached; AUTH_MODE=entra only)
    tid = get_settings().entra_tenant_id  # Entra tenant id
    # Entra's public signing keys for this tenant
    return jwt.PyJWKClient(f"https://login.microsoftonline.com/{tid}/discovery/v2.0/keys", cache_keys=True)


# used here by principal_from_claims
@lru_cache(maxsize=1)
# -> Entra group object id -> K1 group name (ENTRA_GROUP_MAP); ids without a mapping keep their id
def _group_map() -> dict[str, str]:
    """Optional GUID -> group name mapping for Entra group claims (data/group_map.json)."""
    p = get_settings().group_map_file  # optional mapping file
    return json.loads(p.read_text()) if p.exists() else {}  # empty mapping if the file is absent


def _decode(token: str) -> dict:  # used here by get_principal
    """Verify the token's signature and standard claims; return its claims."""
    s = get_settings()  # current configuration
    if s.auth_mode == "dev":  # HS256 with the shared secret
        return jwt.decode(token, s.jwt_secret, algorithms=["HS256"], issuer=DEV_ISSUER)  # verify signature + issuer
    key = _jwks_client().get_signing_key_from_jwt(token).key  # Entra public key matching the token's "kid"
    return jwt.decode(  # verify signature, expiry and audience of the token
        token, key, algorithms=["RS256"], audience=s.entra_audience,  # must be issued for THIS API
        issuer=f"https://login.microsoftonline.com/{s.entra_tenant_id}/v2.0",  # by OUR tenant
        options={"require": ["exp", "iat", "aud", "iss"]},  # these claims must be present
    )


def principal_from_claims(c: dict) -> Principal:  # used here by get_principal; tested in backend/test_api.py
    """Map token claims to a Principal (dev and Entra tokens use different claim names)."""
    if get_settings().auth_mode == "dev":  # dev tokens: claims map 1:1
        # dev token: the claims are already K1's names
        return Principal(id=c["sub"], tenant=c["tid"], groups=c.get("groups", []), clearance=int(c.get("clearance", 0)),
                         # roles, name and title from the dev token
                         roles=c.get("roles", []), name=c.get("name", ""), title=c.get("title", ""))
    gm = _group_map()  # GUID -> name map
    roles = c.get("roles", [])  # app roles assigned in Entra
    levels = [int(m.group(1)) for r in roles if (m := CLEARANCE_ROLE.match(r))]  # Clearance.N roles
    return Principal(id=c.get("preferred_username") or c["oid"], tenant=c["tid"],  # Entra claims
                     groups=[gm.get(g, g) for g in c.get("groups", [])],  # Entra groups mapped to K1 group names
                     clearance=max(levels) if levels else get_settings().entra_default_clearance,  # highest wins
                     roles=roles, name=c.get("name", ""))  # Entra roles (e.g. Admin) and display name


# used by backend/app/main.py (me, metrics); backend/app/routes.py (document, documents); used here by rate_limit, require_admin
def get_principal(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
    """FastAPI dependency: the authenticated caller, or 401. Also records the user for the access log."""
    if creds is None:  # no Authorization header
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token",  # 401 with a hint for the client
                            headers={"WWW-Authenticate": "Bearer"})  # tells the client a bearer token is expected
    try:  # token validation may fail
        p = principal_from_claims(_decode(creds.credentials))  # valid token -> Principal
    except jwt.PyJWTError as exc:  # bad signature, expired, wrong audience/issuer...
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"invalid token: {exc}") from exc  # 401 with the reason
    request.state.user = p.id  # app/main.py writes it into the access log line (also for 403s)
    return p  # the caller


# used by backend/app/routes.py (admin_cache_clear, admin_eval_start, admin_eval_status)
def require_admin(p: Principal = Depends(get_principal)) -> Principal:
    """FastAPI dependency: the caller must have the Admin role, or 403."""
    if not p.is_admin:  # not an admin
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin role required")  # 403
    return p  # the admin principal


# used here by rate_limit, reset_rate_limits
_CALLS: dict[str, deque] = defaultdict(deque)  # principal id -> timestamps of recent questions
# used here by rate_limit, reset_rate_limits
_CALLS_LOCK = threading.Lock()  # sync routes run in a thread pool


def rate_limit(p: Principal = Depends(get_principal)) -> Principal:  # used by backend/app/routes.py (ask, ask_stream)
    """FastAPI dependency: at most RATE_LIMIT_PER_MINUTE questions per user per minute (sliding window), else 429.

    Questions are the expensive calls (LLM + retrieval) and the ones an attacker repeats when probing for
    restricted content. In-memory per process: with several backend replicas use a shared store (Redis)."""
    limit = get_settings().rate_limit_per_minute  # 0 = off
    if limit <= 0:  # disabled
        return p  # no limit
    now = time.monotonic()  # clock that never jumps
    with _CALLS_LOCK:  # one writer at a time
        q = _CALLS[f"{p.tenant}/{p.id}"]  # this user's window
        while q and now - q[0] > 60:  # forget calls older than a minute
            q.popleft()  # drop
        if len(q) >= limit:  # over the limit
            retry = int(60 - (now - q[0])) + 1  # seconds until the oldest call leaves the window
            # 429 with the seconds until the next question is allowed
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, f"too many questions - try again in {retry} s",
                                headers={"Retry-After": str(retry)})  # standard header
        q.append(now)  # count this call
    return p  # allowed


def reset_rate_limits() -> None:  # tested in backend/conftest.py
    """Forget every window (tests)."""
    with _CALLS_LOCK:  # one writer
        _CALLS.clear()  # empty
