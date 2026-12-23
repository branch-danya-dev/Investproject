import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from fastapi import HTTPException, Request
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.market.sync import aware, now
from app.portfolio.models import LocalAuth, LocalSession

COOKIE = "portfolio_session"
ITERATIONS = 600_000
LOOPBACK = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::([1-9][0-9]{0,4}))?")


def password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("password_length")
    salt = secrets.token_bytes(16)
    value = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return "$".join(("pbkdf2_sha256", str(ITERATIONS), salt.hex(), value.hex()))


def verify_password(password, encoded):
    try:
        alg, iterations, salt, value = encoded.split("$")
        if alg != "pbkdf2_sha256" or int(iterations) != ITERATIONS: return False
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS)
        return hmac.compare_digest(candidate.hex(), value)
    except (ValueError, TypeError, AttributeError):
        return False


def local_origin(request: Request, *, write=False):
    host = request.headers.get("host", "").lower()
    match = LOOPBACK.fullmatch(host)
    if not match or (match[1] and int(match[1]) > 65535):
        raise HTTPException(403, "local_origin_required")
    origin = request.headers.get("origin")
    if (write or origin is not None) and origin != "http://" + host:
        raise HTTPException(403, "local_origin_required")
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403, "local_origin_required")


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def authenticated(engine, request, access, *, write=False):
    local_origin(request, write=write)
    if access == "local":
        # A browser must preflight cross-origin requests with this header.
        # Local processes are trusted in this mode. This is not a secret.
        return request.headers.get("x-portfolio-request") == "1"
    token = request.cookies.get(COOKIE, "")
    if len(token) != 64: return False
    with Session(engine) as s:
        row = s.get(LocalSession, token_digest(token))
        return bool(row and aware(row.expires_at) > now())


def require_auth(engine, request, access, *, write=False):
    if not authenticated(engine, request, access, write=write):
        raise HTTPException(401, "authentication_required")


def login(engine, password, seconds):
    if not isinstance(password, str) or len(password) > 256: return None
    with Session(engine) as s, s.begin():
        auth = s.get(LocalAuth, 1, with_for_update=True)
        if not auth: raise HTTPException(503, "password_not_configured")
        if auth.locked_until and aware(auth.locked_until) > now():
            raise HTTPException(429, "try_later")
        if not verify_password(password, auth.password_hash):
            auth.failures += 1
            if auth.failures >= 5:
                auth.locked_until = now() + timedelta(minutes=5)
                auth.failures = 0
            return None
        auth.failures, auth.locked_until = 0, None
        s.execute(delete(LocalSession).where(LocalSession.expires_at <= now()))
        token = secrets.token_hex(32)
        s.add(LocalSession(digest=token_digest(token), expires_at=now() + timedelta(seconds=max(60, min(seconds, 86400)))))
        return token


def logout(engine, request):
    token = request.cookies.get(COOKIE, "")
    with Session(engine) as s, s.begin():
        s.execute(delete(LocalSession).where(LocalSession.digest == token_digest(token)))
