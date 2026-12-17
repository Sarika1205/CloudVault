"""Operator console, billing and health checks. Admins see numbers and names of accounts, never file contents."""

from __future__ import annotations

import json
import time
from datetime import timedelta

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import aliased

from app import jobs
from app.config import plans
from app.models import (
    AbuseReport, Activity, AuthSession, Chunk, File, Job, Link, Payment, User, get_session, utcnow,
)
from app.security import ApiError, admin_required, body, limit, login_required, not_found, record
from app.services import drive, external, maintenance, media, rabin

bp = Blueprint("admin", __name__)
STARTED = time.time()


# --- health -----------------------------------------------------------------------------------

@bp.get("/healthz")
def healthz():
    """Liveness: the process answers. Touches nothing else, so it never wakes a sleeping database."""
    return jsonify(ok=True)


def check_dependencies() -> dict:
    out = {}
    for name, probe in (("database", lambda: get_session().execute(text("SELECT 1"))),
                        ("storage", lambda: current_app.extensions["object_store"].exists("chunks/healthcheck"))):
        start = time.perf_counter()
        try:
            probe()
            out[name] = {"ok": True, "ms": round((time.perf_counter() - start) * 1000)}
        except Exception:
            current_app.logger.exception("%s check failed", name)
            out[name] = {"ok": False, "ms": None}
    worker = current_app.extensions.get("worker")
    out["worker"] = {"ok": worker is None or worker[0].is_alive(), "ms": None}
    return out


@bp.get("/readyz")
def readyz():
    limit("readyz", 30, 60)
    checks = check_dependencies()
    ok = all(c["ok"] for c in checks.values())
    return jsonify(ok=ok, checks=checks), 200 if ok else 503


# --- console ----------------------------------------------------------------------------------

@bp.get("/api/admin/overview")
@admin_required
def overview():
    db, config = get_session(), current_app.config

    def count(model, *where) -> int:
        return db.execute(select(func.count()).select_from(model).where(*where)).scalar_one()

    stored = int(db.execute(select(func.coalesce(func.sum(Chunk.size), 0))).scalar_one())
    logical = int(db.execute(select(func.coalesce(func.sum(File.size), 0))).scalar_one())
    statuses = dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    failures = db.execute(select(Job).where(or_(Job.status == "failed", Job.error.is_not(None)))
                          .order_by(Job.id.desc()).limit(12)).scalars()
    return jsonify(
        users=count(User), suspended=count(User, User.suspended.is_(True)), files=count(File), stored=stored, logical=logical,
        active_week=db.execute(select(func.count(func.distinct(AuthSession.user_id))).where(
            AuthSession.last_seen_at > utcnow() - timedelta(days=7))).scalar_one(),
        online=current_app.extensions["events"].online(), links=count(Link, Link.revoked_at.is_(None)),
        jobs=statuses, reports=count(AbuseReport, AbuseReport.status == "open"), health=check_dependencies(),
        uptime=int(time.time() - STARTED),
        failures=[{"id": j.id, "kind": j.kind, "status": j.status, "attempts": j.attempts, "error": j.error,
                   "at": drive.iso(j.created_at)} for j in failures],
        integrations={
            "Email": external.mail_enabled(config), "AI provider": external.ai_enabled(config),
            "Malware scanner": bool(config["CLAMAV_HOST"]), "Payments": external.payments_enabled(config),
            "Video analysis": media.ffmpeg_available(), "Native chunker": rabin._native is not None},
    )


@bp.get("/api/admin/users")
@admin_required
def users():
    db, page = get_session(), max(request.args.get("page", 0, int), 0)
    usage = select(Chunk.owner_id, func.sum(Chunk.size).label("stored")).group_by(Chunk.owner_id).subquery()
    query = select(User, func.coalesce(usage.c.stored, 0)).outerjoin(usage, usage.c.owner_id == User.id)
    if q := request.args.get("q", "").strip().lower()[:100]:
        query = query.where(or_(func.lower(User.username).contains(q, autoescape=True), User.email.contains(q, autoescape=True)))
    rows = db.execute(query.order_by(User.id.desc()).offset(page * 50).limit(51)).all()
    return jsonify(users=[{
        "id": u.id, "username": u.username, "email": u.email, "name": u.label, "verified": u.email_verified,
        "admin": u.is_admin, "suspended": u.suspended, "plan": drive.active_plan(u), "quota": drive.quota_of(u),
        "override": u.quota_override is not None, "stored": int(stored), "mfa": u.totp_enabled,
        "created_at": drive.iso(u.created_at)} for u, stored in rows[:50]], next=page + 1 if len(rows) > 50 else None)


@bp.patch("/api/admin/users/<int:user_id>")
@admin_required
def update_user(user_id: int):
    data = body(suspended=(bool, None), verified=(bool, None), plan=(str, None), quota=(int, None), reset_quota=(bool, False))
    db = get_session()
    user = db.get(User, user_id)
    if user is None:
        raise not_found()
    changes = {}
    if data["suspended"] is not None:
        if user.id == g.user.id:
            raise ApiError(400, "self", "You cannot suspend your own account.")
        user.suspended = changes["suspended"] = data["suspended"]
        if data["suspended"]:
            db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    if data["verified"] is not None:
        user.email_verified = changes["verified"] = data["verified"]
    if data["plan"] is not None:
        if data["plan"] not in plans(current_app.config):
            raise ApiError(400, "invalid", "Unknown plan.")
        user.plan, user.plan_until = data["plan"], None
        changes["plan"] = data["plan"]
    if data["reset_quota"]:
        user.quota_override = None
        changes["quota"] = "plan default"
    elif data["quota"] is not None:
        if not 0 <= data["quota"] <= 2**50:
            raise ApiError(400, "invalid", "Quota is out of range.")
        user.quota_override = changes["quota"] = data["quota"]
    record("admin.user_changed", user.username, scope="admin", owner_id=user.id, **changes)
    db.commit()
    return jsonify(ok=True)


@bp.get("/api/admin/audit")
@admin_required
def audit():
    """Security and admin events only. File names in drive history stay private to their owners."""
    owner, actor = aliased(User), aliased(User)
    query = (select(Activity, owner.username, actor.username).outerjoin(owner, owner.id == Activity.owner_id)
             .outerjoin(actor, actor.id == Activity.actor_id).where(Activity.scope.in_(("security", "admin"))))
    if before := request.args.get("before", None, int):
        query = query.where(Activity.id < before)
    rows = get_session().execute(query.order_by(Activity.id.desc()).limit(50)).all()
    return jsonify(events=[{"id": a.id, "action": a.action, "account": o, "actor": who, "ip": a.ip, "meta": a.meta,
                            "at": drive.iso(a.created_at)} for a, o, who in rows],
                   next=rows[-1][0].id if len(rows) == 50 else None)


@bp.get("/api/admin/reports")
@admin_required
def reports():
    rows = get_session().execute(select(AbuseReport, User.username, Link.revoked_at).outerjoin(User, User.id == AbuseReport.owner_id)
                                 .outerjoin(Link, Link.id == AbuseReport.link_id)
                                 .order_by(AbuseReport.status.desc(), AbuseReport.id.desc()).limit(100)).all()
    return jsonify(reports=[{"id": r.id, "link_id": r.link_id, "owner": name, "reason": r.reason, "details": r.details,
                             "status": r.status, "link_off": revoked is not None or r.link_id is None,
                             "at": drive.iso(r.created_at)} for r, name, revoked in rows])


@bp.post("/api/admin/reports/<int:report_id>")
@admin_required
def handle_report(report_id: int):
    data, db = body(disable_link=(bool, False)), get_session()
    report = db.get(AbuseReport, report_id)
    if report is None:
        raise not_found()
    link = db.get(Link, report.link_id) if report.link_id else None
    if data["disable_link"] and link is not None:
        link.revoked_at = utcnow()
    report.status = "closed"
    record("admin.report_closed", report.reason, scope="admin", owner_id=report.owner_id, link_disabled=data["disable_link"])
    db.commit()
    return jsonify(ok=True)


@bp.post("/api/admin/reconcile")
@admin_required
def reconcile():
    """Compare metadata with object storage; ``fix`` removes orphans and repairs reference counts."""
    limit("reconcile", 6, 600)
    fix, db = body(fix=(bool, False))["fix"], get_session()
    result = maintenance.reconcile(db, current_app.extensions["object_store"], fix=fix)
    record("admin.reconciled", scope="admin", fix=fix, orphans=result["orphans"], missing=result["missing"])
    db.commit()
    return jsonify(result)


@bp.post("/api/admin/jobs/<int:job_id>/retry")
@admin_required
def retry_job(job_id: int):
    db = get_session()
    job = db.get(Job, job_id)
    if job is None or job.status != "failed":
        raise not_found()
    job.status, job.attempts, job.error, job.run_after = "queued", 0, None, utcnow()
    db.commit()
    jobs.wake()
    return jsonify(ok=True)


# --- billing (Razorpay) -----------------------------------------------------------------------

@bp.post("/api/billing/order")
@login_required
def create_order():
    limit("order", 10, 3600)
    config, plan = current_app.config, body(plan=str)["plan"]
    if not external.payments_enabled(config):
        raise ApiError(503, "payments_off", "Payments are not set up on this server.")
    offer = plans(config).get(plan)
    if not offer or not offer["price"]:
        raise ApiError(400, "invalid", "Choose a paid plan.")
    try:
        order = external.create_order(config, offer["price"], f"u{g.user.id}-{int(time.time())}")
    except external.ExternalError:
        raise ApiError(502, "provider", "The payment provider is not answering. Please try again.") from None
    db = get_session()
    db.add(Payment(user_id=g.user.id, plan=plan, amount=offer["price"], provider_order=order))
    db.commit()
    return jsonify(order=order, key=config["RAZORPAY_KEY_ID"], amount=offer["price"], plan=plan)


def activate(order: str, payment_id: str, amount: int | None = None) -> bool:
    """Grant 30 days once per order. Only called after a signature was verified."""
    db = get_session()
    row = db.execute(select(Payment).where(Payment.provider_order == order).with_for_update()).scalar_one_or_none()
    if row is None or (amount is not None and amount != row.amount):
        return False
    if row.status != "paid":
        user = db.get(User, row.user_id)
        base = user.plan_until if user.plan == row.plan and user.plan_until and user.plan_until > utcnow() else utcnow()
        user.plan, user.plan_until = row.plan, base + timedelta(days=30)
        row.status, row.provider_payment = "paid", payment_id[:64]
        record("plan.activated", row.plan, scope="security", owner_id=user.id, actor_id=user.id)
    db.commit()
    return True


@bp.post("/api/billing/confirm")
@login_required
def confirm_payment():
    """Checkout callback. The signature is HMAC(order|payment) with our secret, so it cannot be forged."""
    data, config = body(order=str, payment=str, signature=str), current_app.config
    mine = get_session().execute(select(Payment).where(
        Payment.provider_order == data["order"], Payment.user_id == g.user.id)).scalar_one_or_none()
    if mine is None or not external.signature_ok(
            config["RAZORPAY_KEY_SECRET"], f"{data['order']}|{data['payment']}".encode(), data["signature"]):
        raise ApiError(400, "bad_signature", "The payment could not be verified.")
    activate(data["order"], data["payment"])
    return jsonify(ok=True)


@bp.post("/api/billing/webhook")
def webhook():
    """Server-to-server confirmation; also covers users who close the tab right after paying."""
    raw = request.get_data()
    if not external.signature_ok(current_app.config["RAZORPAY_WEBHOOK_SECRET"], raw,
                                 request.headers.get("X-Razorpay-Signature", "")):
        raise ApiError(400, "bad_signature", "Invalid signature.")
    event = json.loads(raw)
    if event.get("event") == "payment.captured":
        entity = event["payload"]["payment"]["entity"]
        activate(entity.get("order_id") or "", entity["id"], entity.get("amount"))
    return jsonify(ok=True)
