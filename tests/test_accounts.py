"""Accounts, sessions, CSRF, two-step verification, e-mail flows, admin and billing."""

import hashlib
import hmac
import json
import re
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select

from app import ensure_admin, security
from app.models import Activity, AuthSession, Chunk, File, User, get_session, utcnow
from app.services import external
from tests.conftest import PASSWORD, Person, make_app, random_bytes, work


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(external, "send_mail", lambda config, to, subject, text: sent.append((to, subject, text)))
    return sent


MAIL = {"MAIL_PROVIDER": "smtp", "SMTP_HOST": "x", "MAIL_FROM": "a@example.com"}


def token_from(message) -> str:
    return re.search(r"#(\S+)", message[2]).group(1)


def test_password_and_session_are_only_stored_hashed(alice, app):
    with app.app_context():
        user = get_session().get(User, alice.id)
        assert user.password_hash.startswith("scrypt:") and PASSWORD not in user.password_hash
        cookie = alice.http.get_cookie("cv_session").value
        assert get_session().execute(select(AuthSession.token_hash)).scalar_one() == hashlib.sha256(cookie.encode()).hexdigest()


def test_registration_rules(app, alice):
    guest = Person(app, "guest", register=False)
    for username, email, password in (("x", "a@b.co", PASSWORD), ("okname", "nope", PASSWORD), ("okname", "a@b.co", "short"),
                                      ("okname", "a@b.co", "password123"), ("okname", "a@b.co", "aaaaaaaaaaaa")):
        assert guest.post("/auth/register", username=username, email=email, password=password).status_code == 400
    assert guest.post("/auth/register", username="alice", email="n@b.co", password=PASSWORD).status_code == 409
    assert guest.get("/items").status_code == 401 and guest.get("/me").json == {"user": None}


def test_login_logout_and_lockout(app, alice):
    other = Person(app, "alice", register=False)
    assert other.post("/auth/login", login="nobody", password=PASSWORD).json["error"]["code"] == "bad_login"
    for _ in range(8):
        assert other.post("/auth/login", login="alice", password="wrong password").status_code == 401
    assert other.post("/auth/login", login="alice", password=PASSWORD).json["error"]["code"] == "locked"
    with app.app_context():
        get_session().get(User, alice.id).locked_until = utcnow() - timedelta(seconds=1)
        get_session().commit()
    assert other.post("/auth/login", login="ALICE@example.com", password=PASSWORD).status_code == 200
    other.post("/auth/logout")
    assert other.get("/items").status_code == 401 and alice.get("/items").status_code == 200


def test_csrf_header_and_origin(app, alice):
    raw = alice.http
    assert raw.post("/api/folders", json={"name": "x"}, headers={"Origin": "https://evil.example"}).status_code == 403
    del raw.environ_base["HTTP_X_CLOUDVAULT"]
    assert raw.post("/api/folders", json={"name": "x"}).json["error"]["code"] == "csrf"
    assert raw.post("/api/folders", json={"name": "x"}, headers={"X-CloudVault": "1", "Origin": "http://localhost"}).status_code == 201


def test_rate_limit(tmp_path):
    app, _ = make_app(tmp_path, RATE_LIMITS=True)
    guest = Person(app, "guest", register=False)
    codes = [guest.post("/auth/login", login=f"user{i}", password="x").status_code for i in range(31)]
    assert codes[-1] == 429 and codes[0] == 401


def test_forwarded_for_is_trusted_only_from_own_proxies(tmp_path):
    app, _ = make_app(tmp_path, TRUSTED_PROXIES=1)
    with app.test_request_context(headers={"X-Forwarded-For": "6.6.6.6, 1.2.3.4"}):
        assert security.client_ip() == "1.2.3.4"  # 6.6.6.6 was typed by the visitor
    app.config["TRUSTED_PROXIES"] = 0
    with app.test_request_context(headers={"X-Forwarded-For": "6.6.6.6"}, environ_base={"REMOTE_ADDR": "9.9.9.9"}):
        assert security.client_ip() == "9.9.9.9"


def test_device_sessions_can_be_revoked(app, alice, bob):
    phone = Person(app, "alice", register=False)
    phone.post("/auth/login", login="alice", password=PASSWORD)
    sessions = alice.get("/security").json["sessions"]
    other = next(s for s in sessions if not s["current"])
    assert bob.delete(f"/security/sessions/{other['id']}").status_code == 404
    assert alice.delete(f"/security/sessions/{other['id']}").status_code == 200
    assert phone.get("/items").status_code == 401


def test_password_change_signs_out_other_devices(app, alice):
    phone = Person(app, "alice", register=False)
    phone.post("/auth/login", login="alice", password=PASSWORD)
    assert alice.post("/security/password", current="nope", password="another good one").status_code == 403
    assert alice.post("/security/password", current=PASSWORD, password="another good one").status_code == 200
    assert phone.get("/items").status_code == 401 and alice.get("/items").status_code == 200


def test_totp_matches_rfc6238_vectors():
    secret = b"12345678901234567890"
    for moment, code in ((59, "287082"), (1111111109, "081804"), (2000000000, "279037")):
        assert security.totp_code(secret, moment // 30) == code


def test_two_step_verification(app, alice):
    assert alice.post("/security/mfa/start", password="wrong one").status_code == 403
    uri = alice.post("/security/mfa/start", password=PASSWORD).json["uri"]
    import base64

    encoded = parse_qs(urlparse(uri).query)["secret"][0]
    secret = base64.b32decode(encoded + "=" * (-len(encoded) % 8))
    step = int(time.time() // 30)
    assert alice.post("/security/mfa/enable", code="000000").status_code == 400
    codes = alice.post("/security/mfa/enable", code=security.totp_code(secret, step - 1)).json["recovery_codes"]
    phone = Person(app, "alice", register=False)
    assert phone.post("/auth/login", login="alice", password=PASSWORD).json["error"]["code"] == "mfa_required"
    used = security.totp_code(secret, step - 1)
    assert phone.post("/auth/login", login="alice", password=PASSWORD, code=used).json["error"]["code"] == "bad_code"  # replay
    assert phone.post("/auth/login", login="alice", password=PASSWORD, code=security.totp_code(secret, step + 1)).status_code == 200
    assert phone.post("/auth/login", login="alice", password=PASSWORD, code=codes[0]).status_code == 200
    assert phone.post("/auth/login", login="alice", password=PASSWORD, code=codes[0]).status_code == 401  # single use


def test_email_verification_and_reset(tmp_path, outbox):
    app, _ = make_app(tmp_path, REQUIRE_EMAIL_VERIFICATION=True, **MAIL)
    alice = Person(app, "alice")
    assert alice.get("/items").json["error"]["code"] == "verify_email"
    work(app)
    token = token_from(outbox[0])
    assert alice.post("/auth/verify", token="x" * 20).status_code == 400
    assert alice.post("/auth/verify", token=token).status_code == 200
    assert alice.post("/auth/verify", token=token).status_code == 400  # single use
    assert alice.get("/items").status_code == 200
    guest = Person(app, "guest", register=False)
    assert guest.post("/auth/forgot", email="nobody@example.com").status_code == 200
    work(app)
    assert len(outbox) == 1  # same answer, but no mail
    guest.post("/auth/forgot", email="alice@example.com")
    work(app)
    assert guest.post("/auth/reset", token=token_from(outbox[1]), password="a brand new secret").status_code == 200
    assert alice.get("/items").status_code == 401  # every session ended
    assert guest.post("/auth/login", login="alice", password="a brand new secret").status_code == 200


def test_mail_off_is_reported_honestly(app, alice):
    assert alice.post("/auth/forgot", email="alice@example.com").json["error"]["code"] == "mail_off"
    assert alice.post("/auth/verify/resend").status_code == 503


def test_account_deletion_erases_everything(app, store, alice, bob):
    alice.upload(random_bytes(40_000, 1))
    bob.upload(random_bytes(40_000, 2))
    folder = alice.post("/folders", name="F").json["id"]
    alice.post("/shares", folder_id=folder, who="@bob", role="viewer")
    assert alice.post("/me/delete", password=PASSWORD, confirm="wrong").status_code == 400
    assert alice.post("/me/delete", password=PASSWORD, confirm="alice").status_code == 200
    assert alice.get("/items").status_code == 401
    work(app)
    with app.app_context():
        db = get_session()
        assert db.get(User, alice.id) is None
        assert db.execute(select(func.count(Chunk.id)).where(Chunk.owner_id == alice.id)).scalar_one() == 0
        assert db.execute(select(File.owner_id)).scalars().all() == [bob.id]
    assert all(k.startswith(f"chunks/{bob.id}/") for k in store.objects)


# --- admin ------------------------------------------------------------------------------------

@pytest.fixture
def root(app):
    app.config.update(ADMIN_EMAIL="root@example.com", ADMIN_PASSWORD="root password 1")
    ensure_admin(app)
    ensure_admin(app)  # idempotent
    person = Person(app, "admin", register=False)
    assert person.post("/auth/login", login="root@example.com", password="root password 1").status_code == 200
    return person


def test_admin_area_is_invisible_to_others(alice, app):
    for path in ("overview", "users", "audit", "reports"):
        assert alice.get(f"/admin/{path}").status_code == 404
    assert alice.patch(f"/admin/users/{alice.id}", plan="business").status_code == 404
    assert Person(app, "guest", register=False).get("/admin/users").status_code == 401


def test_admin_manages_accounts_but_not_files(root, alice):
    secret = alice.upload(b"private diary", "diary.txt")
    overview = root.get("/admin/overview").json
    assert overview["users"] == 2 and overview["health"]["database"]["ok"] and overview["integrations"]["Email"] is False
    assert root.get(f"/files/{secret}").status_code == 404 and root.download(secret).status_code == 404
    assert "diary" not in json.dumps(root.get("/admin/audit").json)
    assert root.patch(f"/admin/users/{alice.id}", plan="pro", quota=5).status_code == 200
    me = alice.get("/me").json["user"]
    assert me["plan"] == "pro" and me["quota"] == 5
    root.patch(f"/admin/users/{alice.id}", reset_quota=True)
    assert alice.get("/me").json["user"]["quota"] == 100 * 1024**3
    root.patch(f"/admin/users/{alice.id}", suspended=True)
    assert alice.get("/items").status_code == 401
    assert alice.post("/auth/login", login="alice", password=PASSWORD).json["error"]["code"] == "suspended"
    assert root.post("/admin/reconcile").json["missing"] == 0
    assert any(e["action"] == "admin.user_changed" for e in root.get("/admin/audit").json["events"])


# --- billing ----------------------------------------------------------------------------------

def test_payments_need_configuration_and_valid_signatures(tmp_path, monkeypatch):
    app, _ = make_app(tmp_path)
    alice = Person(app, "alice")
    assert alice.post("/billing/order", plan="pro").json["error"]["code"] == "payments_off"
    app.config.update(RAZORPAY_KEY_ID="rzp_test", RAZORPAY_KEY_SECRET="s3cret", RAZORPAY_WEBHOOK_SECRET="hook")
    monkeypatch.setattr(external, "create_order", lambda config, amount, receipt: "order_1")
    assert alice.post("/billing/order", plan="free").status_code == 400
    assert alice.post("/billing/order", plan="pro").json["order"] == "order_1"
    assert alice.post("/billing/confirm", order="order_1", payment="pay_1", signature="forged").status_code == 400
    assert alice.get("/me").json["user"]["plan"] == "free"
    payload = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": "pay_1", "order_id": "order_1", "amount": app.config["PRICE_PRO"]}}}}).encode()
    sign = hmac.new(b"hook", payload, hashlib.sha256).hexdigest()
    hook = app.test_client()
    assert hook.post("/api/billing/webhook", data=payload, headers={"X-Razorpay-Signature": "0" * 64}).status_code == 400
    assert hook.post("/api/billing/webhook", data=payload, headers={"X-Razorpay-Signature": sign}).status_code == 200
    assert alice.get("/me").json["user"]["plan"] == "pro"
    good = hmac.new(b"s3cret", b"order_1|pay_1", hashlib.sha256).hexdigest()
    assert alice.post("/billing/confirm", order="order_1", payment="pay_1", signature=good).status_code == 200
    with app.app_context():
        db = get_session()
        until = db.get(User, alice.id).plan_until
        assert until < utcnow() + timedelta(days=31)  # webhook + callback together grant one month, not two
        db.get(User, alice.id).plan_until = utcnow() - timedelta(days=1)
        db.commit()
        assert db.execute(select(func.count(Activity.id)).where(Activity.action == "plan.activated")).scalar_one() == 1
    assert alice.get("/me").json["user"]["plan"] == "free"  # expired


def test_health_endpoints_and_headers(app, alice):
    http = app.test_client()
    assert http.get("/healthz").json == {"ok": True} and http.get("/readyz").status_code == 200
    r = http.get("/api/config")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and "frame-ancestors" in r.headers["Content-Security-Policy"]
    assert "Access-Control-Allow-Origin" not in r.headers
    assert http.get("/api/nope").status_code == 404
