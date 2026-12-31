"""Site-wide protection: one username/password for the whole app.

Auth is OFF unless HS_AUTH_USER and HS_AUTH_PASS are set in the environment
(local dev and tests run open). The session cookie is a signed token from
itsdangerous; the signing secret comes from HS_SECRET or, failing that,
data/secret_key (generated on first use, gitignored).
"""
from __future__ import annotations

import hmac
import os
import secrets as pysecrets
from pathlib import Path
from urllib.parse import quote

from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

COOKIE = "hs_session"
MAX_AGE = 30 * 24 * 3600  # 30 days
EXEMPT_PATHS = {"/login", "/logout", "/healthz"}

_SECRET_FILE = Path(__file__).resolve().parent.parent / "data" / "secret_key"


def auth_enabled() -> bool:
    """Auth is active only when credentials are configured."""
    return bool(os.environ.get("HS_AUTH_USER") and os.environ.get("HS_AUTH_PASS"))


def _secret() -> str:
    secret = os.environ.get("HS_SECRET", "").strip()
    if secret:
        return secret
    if _SECRET_FILE.exists():
        return _SECRET_FILE.read_text().strip()
    value = pysecrets.token_hex(32)
    _SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SECRET_FILE.write_text(value + "\n")
    try:
        _SECRET_FILE.chmod(0o600)
    except OSError:
        pass
    return value


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_secret(), salt="hsbadminton-session")


def current_user(request: Request) -> str | None:
    """Username from a valid session cookie, or None."""
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    try:
        user = _serializer().loads(token, max_age=MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    return user if isinstance(user, str) else None


def check_credentials(username: str, password: str) -> bool:
    return (hmac.compare_digest(username, os.environ.get("HS_AUTH_USER", ""))
            and hmac.compare_digest(password, os.environ.get("HS_AUTH_PASS", "")))


def make_session_cookie(user: str) -> str:
    return _serializer().dumps(user)


def safe_next(target: str | None) -> str:
    """Only allow relative same-site redirect targets."""
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return "/"


class AuthMiddleware(BaseHTTPMiddleware):
    """Redirect unauthenticated visitors to /login (HTMX gets HX-Redirect)."""

    async def dispatch(self, request: Request, call_next):
        if not auth_enabled():
            return await call_next(request)
        user = current_user(request)
        if user:
            request.state.user = user
        path = request.url.path
        if path not in EXEMPT_PATHS and not user:
            login_url = f"/login?next={quote(path, safe='')}"
            if request.headers.get("hx-request"):
                return Response(status_code=401, headers={"HX-Redirect": login_url})
            return RedirectResponse(login_url, status_code=303)
        return await call_next(request)