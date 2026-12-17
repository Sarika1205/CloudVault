"""Accounts: sign up, sign in, e-mail verification, password reset, two-step verification, devices."""

from __future__ import annotations

import re
import secrets
from datetime import timedelta

import segno
from flask import Blueprint, current_app, g, jsonify
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app import jobs
from app.config import plans
from app.models import Activity, AuthSession, AuthToken, File, Job, MediaPrint, User, get_session, utcnow
from app.security import (
    SESSION_COOKIE, ApiError, body, client_ip, digest, issue_token, limit, login_required, new_totp_secret, not_found,
    record, set_session_cookie, start_session, totp_uri, totp_verify, use_token,
)
from app.services import crypto, drive, external

bp = Blueprint("auth", __name__, url_prefix="/api")

_USERNAME = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 10
LOCK_AFTER, LOCK_MINUTES = 8, 15
_COMMON = {"password", "1234567890", "qwertyuiop", "password123", "password1234", "0123456789", "iloveyou12"}
#: Compared against when the account does not exist, so response time does not reveal it.
_DUMMY = generate_password_hash(secrets.token_hex(16))


def check_password_rules(password: str, *personal: str) -> None:
    lowered = password.lower()
    if len(password) < MIN_PASSWORD_LENGTH or len(password) > 256:
        raise ApiError(400, "weak_password", f"Use at least {MIN_PASSWORD_LENGTH} characters.")
    if lowered in _COMMON or lowered in {p.lower() for p in personal} or len(set(password)) < 4:
        raise ApiError(400, "weak_password", "That password is too easy to guess.")


def me_json(user: User) -> dict:
    config = current_app.config
    plan = drive.active_plan(user)
    return {
        "id": user.id, "username": user.username, "email": user.email, "name": user.label,
        "display_name": user.display_name, "email_verified": user.email_verified, "is_admin": user.is_admin,
        "mfa": user.totp_enabled, "plan": plan, "plan_name": plans(config)[plan]["name"], "quota": drive.quota_of(user),
        "settings": {"scan_media": True, "index_text": True, "ai_external": False, "scan_skip_kinds": [], **user.settings},
        "created_at": drive.iso(user.created_at),
    }


def send_link(user: User, purpose: str) -> None:
    """Queue a verification or reset e-mail (nothing happens while mail is not configured)."""
    config = current_app.config
    if not external.mail_enabled(config):
        return
    hours = 48 if purpose == "verify" else 1
    token = issue_token(user, purpose, hours)
    path = "verify" if purpose == "verify" else "reset"
    subject = "Confirm your email address" if purpose == "verify" else "Reset your password"
    jobs.enqueue("mail", to=user.email, subject=f"{subject} · {config['BRAND_NAME']}", text=(
        f"Hi {user.label},\n\n{subject} by opening this link (valid for {hours} hour{'s' if hours > 1 else ''}):\n\n"
        f"{config['PUBLIC_URL']}/{path}#{token}\n\nIf you did not ask for this, you can ignore this message."))


@bp.get("/config")
def public_config():
    """What the web app needs to know before anyone signs in."""
    config = current_app.config
    return jsonify(
        brand=config["BRAND_NAME"], registration=config["ALLOW_REGISTRATION"], mail=external.mail_enabled(config),
        require_verification=config["REQUIRE_EMAIL_VERIFICATION"], max_upload=config["MAX_UPLOAD_BYTES"],
        ai=external.ai_label(config) if external.ai_enabled(config) else None, trash_days=config["TRASH_DAYS"],
        payments=external.payments_enabled(config), plans=plans(config), scanner=bool(config["CLAMAV_HOST"]),
    )


@bp.post("/auth/register")
def register():
    limit("register", 10, 3600)
    if not current_app.config["ALLOW_REGISTRATION"]:
        raise ApiError(403, "closed", "Registration is closed on this server.")
    data = body(username=str, email=str, password=str)
    username, email = data["username"].strip(), data["email"].strip().lower()
    if not _USERNAME.match(username):
        raise ApiError(400, "bad_username", "Usernames are 3-32 characters: letters, digits, dot, dash, underscore.")
    if not _EMAIL.match(email) or len(email) > 255:
        raise ApiError(400, "bad_email", "Enter a valid email address.")
    check_password_rules(data["password"], username, email)
    db = get_session()
    taken = ApiError(409, "taken", "That username or email is already registered.")
    if db.execute(select(User.id).where(or_(User.username == username, User.email == email))).first():
        raise taken
    user = User(username=username, email=email, password_hash=generate_password_hash(data["password"]),
                enc_secret=crypto.generate_user_secret())
    db.add(user)
    try:
        db.flush()
    except IntegrityError:  # lost a race with a concurrent registration
        db.rollback()
        raise taken from None
    send_link(user, "verify")
    token = start_session(user)
    record("account.created", scope="security", owner_id=user.id, actor_id=user.id)
    db.commit()
    jobs.wake()
    return set_session_cookie(jsonify(user=me_json(user)), token), 201


@bp.post("/auth/login")
def login():
    limit("login", 30, 300, key=client_ip())
    data = body(login=str, password=str, code=(str, ""))
    name = data["login"].strip()
    db = get_session()
    user = db.execute(
        select(User).where(or_(User.username == name, User.email == name.lower())).with_for_update()
    ).scalars().first()
    wrong = ApiError(401, "bad_login", "Wrong username or password.")
    if user is None:
        check_password_hash(_DUMMY, data["password"])
        raise wrong
    if user.locked_until and user.locked_until > utcnow():
        raise ApiError(429, "locked", f"Too many failed attempts. Try again in {LOCK_MINUTES} minutes.")

    def failed(error: ApiError):
        user.failed_logins += 1
        if user.failed_logins >= LOCK_AFTER:
            user.locked_until, user.failed_logins = utcnow() + timedelta(minutes=LOCK_MINUTES), 0
            record("login.locked", scope="security", owner_id=user.id)
        db.commit()
        raise error

    if not check_password_hash(user.password_hash, data["password"]):
        failed(wrong)
    if user.suspended:
        raise ApiError(403, "suspended", "This account is suspended. Contact the administrator.")
    if user.totp_enabled:
        if not data["code"]:
            raise ApiError(401, "mfa_required", "Enter the code from your authenticator app.")
        if not check_second_factor(user, data["code"]):
            failed(ApiError(401, "bad_code", "That code is not valid."))
    user.failed_logins, user.locked_until = 0, None
    token = start_session(user)
    record("login", scope="security", owner_id=user.id, actor_id=user.id)
    db.commit()
    return set_session_cookie(jsonify(user=me_json(user)), token)


def check_second_factor(user: User, code: str) -> bool:
    """Accept a fresh TOTP code or burn one recovery code."""
    if user.totp_sealed:
        secret = current_app.extensions["keyring"].unseal(user.enc_secret, user.totp_sealed, "totp")
        step = totp_verify(secret, code, user.totp_last_step)
        if step:
            user.totp_last_step = step
            return True
    hashed = digest(code.strip().lower())
    if hashed in user.recovery_hashes:
        user.recovery_hashes = [h for h in user.recovery_hashes if h != hashed]
        return True
    return False


@bp.post("/auth/logout")
def logout():
    if g.session is not None:
        db = get_session()
        db.delete(g.session)
        db.commit()
    response = jsonify(ok=True)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@bp.get("/me")
def me():
    """Current user, or ``null`` for visitors (never an error, so the app can boot)."""
    return jsonify(user=me_json(g.user) if g.user else None)


@bp.patch("/me")
@login_required
def update_me():
    data = body(display_name=(str, None), settings=(dict, None))
    db, user = get_session(), g.user
    if data["display_name"] is not None:
        user.display_name = data["display_name"].strip()[:80]
    if data["settings"] is not None:
        new = dict(user.settings)
        for key in ("scan_media", "index_text", "ai_external"):
            if isinstance(data["settings"].get(key), bool):
                new[key] = data["settings"][key]
        kinds = data["settings"].get("scan_skip_kinds")
        if isinstance(kinds, list):
            new["scan_skip_kinds"] = [k for k in kinds if k in ("image", "video", "audio", "document", "archive", "code", "other")]
        was = {"scan_media": True, "index_text": True, **user.settings}
        user.settings = new
        drive.drop_derived(db, user, media_prints=was["scan_media"] and not new.get("scan_media", True),
                           text=was["index_text"] and not new.get("index_text", True))
        redo = []
        if not was["scan_media"] and new.get("scan_media", True):
            redo += db.execute(select(File).join(MediaPrint, MediaPrint.file_id == File.id).where(
                File.owner_id == user.id, MediaPrint.data.is_(None))).scalars().all()
        if not was["index_text"] and new.get("index_text", True):
            redo += db.execute(select(File).where(
                File.owner_id == user.id, File.kind.in_(("document", "code")))).scalars().all()
        for file in redo:
            jobs.enqueue("analyse", user.id, file=file.id, version=file.version_id)
        jobs.enqueue("scan", user.id, delay=2, unique=True)
        record("settings.changed", scope="security")
    db.commit()
    jobs.wake()
    return jsonify(user=me_json(user))


# --- e-mail links -----------------------------------------------------------------------------

@bp.post("/auth/verify")
def verify():
    limit("verify", 30, 3600)
    user = use_token(body(token=str)["token"], "verify")
    user.email_verified = True
    record("email.verified", scope="security", owner_id=user.id, actor_id=user.id)
    get_session().commit()
    return jsonify(ok=True)


@bp.post("/auth/verify/resend")
def resend():
    if g.user is None:
        raise ApiError(401, "login_required", "Please sign in.")
    limit("resend", 4, 3600)
    if not external.mail_enabled(current_app.config):
        raise ApiError(503, "mail_off", "This server has no email provider configured yet.")
    if not g.user.email_verified:
        send_link(g.user, "verify")
        get_session().commit()
        jobs.wake()
    return jsonify(ok=True)


@bp.post("/auth/forgot")
def forgot():
    """Always answers the same, whether or not the address has an account."""
    limit("forgot", 6, 3600)
    email = body(email=str)["email"].strip().lower()
    if not external.mail_enabled(current_app.config):
        raise ApiError(503, "mail_off", "This server cannot send email yet. Ask the administrator to reset your password.")
    db = get_session()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if user is not None and not user.suspended:
        send_link(user, "reset")
        db.commit()
        jobs.wake()
    return jsonify(ok=True)


@bp.post("/auth/reset")
def reset():
    limit("reset", 20, 3600)
    data = body(token=str, password=str)
    check_password_rules(data["password"])
    user = use_token(data["token"], "reset")
    db = get_session()
    user.password_hash = generate_password_hash(data["password"])
    user.failed_logins, user.locked_until = 0, None
    user.email_verified = True  # the link proves control of the mailbox
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.execute(update(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == "reset").values(used_at=utcnow()))
    record("password.reset", scope="security", owner_id=user.id, actor_id=user.id)
    db.commit()
    return jsonify(ok=True)


# --- security settings ------------------------------------------------------------------------

def confirm_password(password: str) -> None:
    limit("confirm", 10, 600)
    if not check_password_hash(g.user.password_hash, password):
        raise ApiError(403, "bad_password", "That is not your current password.")


@bp.post("/security/password")
@login_required
def change_password():
    data = body(current=str, password=str)
    confirm_password(data["current"])
    check_password_rules(data["password"], g.user.username, g.user.email)
    db = get_session()
    g.user.password_hash = generate_password_hash(data["password"])
    db.execute(delete(AuthSession).where(AuthSession.user_id == g.user.id, AuthSession.id != g.session.id))
    record("password.changed", scope="security")
    db.commit()
    return jsonify(ok=True)


@bp.get("/security")
@login_required
def security():
    db = get_session()
    sessions = db.execute(
        select(AuthSession).where(AuthSession.user_id == g.user.id).order_by(AuthSession.last_seen_at.desc())).scalars()
    events = db.execute(
        select(Activity).where(Activity.owner_id == g.user.id, Activity.scope == "security")
        .order_by(Activity.id.desc()).limit(30)).scalars()
    return jsonify(
        sessions=[{"id": s.id, "agent": s.user_agent, "ip": s.ip, "created_at": drive.iso(s.created_at),
                   "last_seen_at": drive.iso(s.last_seen_at), "current": s.id == g.session.id} for s in sessions],
        events=[{"id": e.id, "action": e.action, "ip": e.ip, "at": drive.iso(e.created_at)} for e in events],
        recovery_left=len(g.user.recovery_hashes),
    )


@bp.delete("/security/sessions/<int:session_id>")
@login_required
def revoke_session(session_id: int):
    db = get_session()
    gone = db.execute(delete(AuthSession).where(AuthSession.id == session_id, AuthSession.user_id == g.user.id))
    if not gone.rowcount:
        raise not_found()
    record("session.revoked", scope="security")
    db.commit()
    return jsonify(ok=True)


@bp.delete("/security/sessions")
@login_required
def revoke_others():
    db = get_session()
    db.execute(delete(AuthSession).where(AuthSession.user_id == g.user.id, AuthSession.id != g.session.id))
    record("session.revoked_all", scope="security")
    db.commit()
    return jsonify(ok=True)


@bp.post("/security/mfa/start")
@login_required
def mfa_start():
    confirm_password(body(password=str)["password"])
    if g.user.totp_enabled:
        raise ApiError(409, "already_on", "Two-step verification is already on.")
    secret = new_totp_secret()
    g.user.totp_sealed = current_app.extensions["keyring"].seal(g.user.enc_secret, secret, "totp")
    g.user.totp_last_step = 0
    get_session().commit()
    uri = totp_uri(secret, g.user.email, current_app.config["BRAND_NAME"])
    return jsonify(uri=uri, qr=segno.make(uri).svg_data_uri(scale=5, border=2))


@bp.post("/security/mfa/enable")
@login_required
def mfa_enable():
    limit("mfa", 10, 600)
    code = body(code=str)["code"]
    if g.user.totp_enabled or not g.user.totp_sealed:
        raise ApiError(409, "not_started", "Start the setup again.")
    if not check_second_factor(g.user, code):
        raise ApiError(400, "bad_code", "That code is not valid. Check the clock on your phone.")
    codes = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(8)]
    g.user.totp_enabled, g.user.recovery_hashes = True, [digest(c) for c in codes]
    record("mfa.enabled", scope="security")
    get_session().commit()
    return jsonify(recovery_codes=codes)


@bp.post("/security/mfa/disable")
@login_required
def mfa_disable():
    data = body(password=str, code=str)
    confirm_password(data["password"])
    if g.user.totp_enabled and not check_second_factor(g.user, data["code"]):
        raise ApiError(400, "bad_code", "That code is not valid.")
    g.user.totp_enabled, g.user.totp_sealed, g.user.recovery_hashes = False, None, []
    record("mfa.disabled", scope="security")
    get_session().commit()
    return jsonify(ok=True)


@bp.post("/me/delete")
@login_required
def delete_me():
    """Lock the account at once; the worker then erases files, chunks and metadata."""
    data = body(password=str, confirm=str)
    confirm_password(data["password"])
    if data["confirm"] != g.user.username:
        raise ApiError(400, "confirm", "Type your username exactly to confirm.")
    db = get_session()
    g.user.suspended = True
    db.execute(delete(AuthSession).where(AuthSession.user_id == g.user.id))
    db.execute(delete(Job).where(Job.user_id == g.user.id, Job.status == "queued"))
    jobs.enqueue("purge_user", None, user=g.user.id)  # not tied to the user row, which is about to vanish
    db.commit()
    jobs.wake()
    response = jsonify(ok=True)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
