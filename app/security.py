"""Sessions, CSRF, rate limits, TOTP and request helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
import struct
import threading
import time
from datetime import timedelta
from functools import wraps
from urllib.parse import quote

from flask import Request, current_app, g, jsonify, request
from sqlalchemy import select

from app.models import Activity, AuthSession, AuthToken, User, get_session, utcnow

SESSION_COOKIE = "cv_session"
SESSION_DAYS = 30


class ApiError(Exception):
    """Turned into ``{"error": {"code", "message"}}`` by the app."""

    def __init__(self, status: int, code: str, message: str, **extra) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def response(self):
        return jsonify(error={"code": self.code, "message": self.message, **self.extra}), self.status


def not_found() -> ApiError:
    """Same answer for "missing" and "not yours", so existence is never revealed."""
    return ApiError(404, "not_found", "That item does not exist or you do not have access to it.")


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# --- sessions ---------------------------------------------------------------------------------

def start_session(user: User) -> str:
    """Create a device session and return the raw cookie token (only its hash is stored)."""
    token = secrets.token_urlsafe(32)
    get_session().add(AuthSession(
        user_id=user.id, token_hash=digest(token), user_agent=(request.user_agent.string or "")[:255],
        ip=client_ip(), expires_at=utcnow() + timedelta(days=SESSION_DAYS),
    ))
    return token


def set_session_cookie(response, token: str):
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="Lax", path="/",
        secure=current_app.config["COOKIE_SECURE"],
    )
    return response


def load_user() -> None:
    """Resolve the cookie to ``g.user`` / ``g.session`` (both ``None`` for visitors)."""
    g.user = g.session = None
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return
    db = get_session()
    row = db.execute(
        select(AuthSession, User).join(User, User.id == AuthSession.user_id).where(AuthSession.token_hash == digest(token))
    ).first()
    if row is None or row[0].expires_at < utcnow() or row[1].suspended:
        return
    g.session, g.user = row
    if utcnow() - g.session.last_seen_at > timedelta(minutes=5):
        g.session.last_seen_at = utcnow()
        db.commit()


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.user is None:
            raise ApiError(401, "login_required", "Please sign in.")
        if current_app.config["REQUIRE_EMAIL_VERIFICATION"] and not g.user.email_verified:
            raise ApiError(403, "verify_email", "Confirm your email address to continue.")
        return view(*args, **kwargs)

    return wrapper


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        if not g.user.is_admin:
            raise not_found()
        if current_app.config["REQUIRE_ADMIN_MFA"] and not g.user.totp_enabled:
            raise ApiError(403, "mfa_required", "Admins must turn on two-step verification first.")
        return view(*args, **kwargs)

    return wrapper


# --- CSRF -------------------------------------------------------------------------------------

def check_origin() -> None:
    """Reject cross-site writes.

    Browsers always send ``Origin`` on cross-site POST/PUT/PATCH/DELETE and scripts cannot forge it.
    In addition every write must carry ``X-CloudVault: 1``; a foreign page cannot add a custom header
    without a CORS preflight, which this API never grants. The cookie is SameSite=Lax as a third layer.
    """
    if request.method in {"GET", "HEAD", "OPTIONS"} or request.path == "/api/billing/webhook":
        return
    if request.headers.get("X-CloudVault") != "1":
        raise ApiError(403, "csrf", "Request blocked: missing client header.")
    origin = request.headers.get("Origin")
    allowed = {current_app.config["PUBLIC_URL"], *current_app.config["EXTRA_ORIGINS"], request.host_url.rstrip("/")}
    if origin and origin.rstrip("/") not in allowed:
        raise ApiError(403, "csrf", "Request blocked: unexpected origin.")


# --- rate limiting ----------------------------------------------------------------------------

class RateLimiter:
    """Fixed windows in memory. Per-account login lockout lives in the database as well."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple, list] = {}

    def hit(self, key: tuple, limit: int, seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 50_000:
                self._hits = {k: v for k, v in self._hits.items() if v[1] > now}
            entry = self._hits.get(key)
            if entry is None or entry[1] <= now:
                entry = self._hits[key] = [0, now + seconds]
            entry[0] += 1
            return entry[0] <= limit


def limit(name: str, count: int, seconds: int, key: str | None = None) -> None:
    """Raise 429 when ``name`` is used more than ``count`` times per window by this caller."""
    if not current_app.config["RATE_LIMITS"]:
        return
    who = key or (f"u{g.user.id}" if getattr(g, "user", None) else client_ip())
    if not current_app.extensions["limiter"].hit((name, who), count, seconds):
        raise ApiError(429, "rate_limited", "Too many attempts. Wait a moment and try again.")


def client_ip(req: Request | None = None) -> str:
    """The peer address, or the entry our own trusted proxies appended to X-Forwarded-For."""
    req = req or request
    hops = current_app.config["TRUSTED_PROXIES"]
    if hops:
        chain = [part.strip() for part in req.headers.get("X-Forwarded-For", "").split(",") if part.strip()]
        if chain:
            candidate = chain[max(len(chain) - hops, 0)]
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                pass
    return req.remote_addr or "unknown"


# --- TOTP (RFC 6238) --------------------------------------------------------------------------

def totp_code(secret: bytes, step: int) -> str:
    mac = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_verify(secret: bytes, code: str, last_step: int = 0, now: float | None = None) -> int | None:
    """Return the matching time step (codes are single use: it must be newer than ``last_step``)."""
    current = int((time.time() if now is None else now) // 30)
    for step in (current, current - 1, current + 1):
        if step > last_step and hmac.compare_digest(totp_code(secret, step), code.strip().replace(" ", "")):
            return step
    return None


def new_totp_secret() -> bytes:
    return os.urandom(20)


def totp_uri(secret: bytes, account: str, issuer: str) -> str:
    encoded = base64.b32encode(secret).decode().rstrip("=")
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={encoded}&issuer={quote(issuer)}"


# --- misc -------------------------------------------------------------------------------------

def issue_token(user: User, purpose: str, hours: int) -> str:
    token = secrets.token_urlsafe(32)
    get_session().add(AuthToken(user_id=user.id, purpose=purpose, token_hash=digest(token),
                                expires_at=utcnow() + timedelta(hours=hours)))
    return token


def use_token(token: str, purpose: str) -> User:
    db = get_session()
    row = db.execute(
        select(AuthToken).where(AuthToken.token_hash == digest(token), AuthToken.purpose == purpose).with_for_update()
    ).scalar_one_or_none()
    if row is None or row.used_at or row.expires_at < utcnow():
        raise ApiError(400, "bad_token", "This link has expired or was already used. Request a new one.")
    row.used_at = utcnow()
    return db.get(User, row.user_id)


def record(action: str, target: str = "", *, owner_id: int | None = None, scope: str = "drive",
           file_id: int | None = None, folder_id: int | None = None, actor_id: int | None = None, **meta) -> None:
    """Add a history entry to the current transaction."""
    user = getattr(g, "user", None) if actor_id is None else None
    actor = actor_id if actor_id is not None else (user.id if user else None)
    get_session().add(Activity(
        owner_id=owner_id if owner_id is not None else actor, actor_id=actor, scope=scope, action=action,
        target=target[:512], file_id=file_id, folder_id=folder_id, meta=meta,
        ip=client_ip() if scope != "drive" else "",
    ))


def body(**fields) -> dict:
    """Validate the JSON body. ``fields`` maps a name to ``type`` or ``(type, default)``."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    out = {}
    for name, spec in fields.items():
        kind, required = (spec[0], False) if isinstance(spec, tuple) else (spec, True)
        value = data.get(name)
        if value is None:
            if required:
                raise ApiError(400, "invalid", f"Missing field: {name}.")
            out[name] = spec[1]
            continue
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise ApiError(400, "invalid", f"Field {name} has the wrong type.")
        if isinstance(value, str) and "\x00" in value:
            raise ApiError(400, "invalid", f"Field {name} contains invalid characters.")
        out[name] = value
    return out
