"""Authentication behaviour."""

from sqlalchemy import select

from app.models import User, get_session
from tests.conftest import make_app, register_and_login


def test_unauthenticated_access_redirects_to_login(app_store):
    app, _ = app_store
    client = app.test_client()
    for path in ("/dashboard", "/files/1/download"):
        response = client.get(path)
        assert response.status_code == 302 and "/login" in response.headers["Location"]
    assert client.post("/upload").status_code == 302
    assert client.post("/files/1/delete").status_code == 302


def test_wrong_password_is_rejected(app_store):
    app, _ = app_store
    client = app.test_client()
    register_and_login(client)
    client.post("/logout")
    response = client.post("/login", data={"username": "alice", "password": "wrong password"})
    assert response.status_code == 200 and b"Invalid username or password" in response.data
    assert client.get("/dashboard").status_code == 302


def test_passwords_are_stored_hashed_and_salted(app_store):
    app, _ = app_store
    for name in ("alice", "bob"):
        register_and_login(app.test_client(), name, "same password!")
    with app.app_context():
        users = get_session().execute(select(User)).scalars().all()
        hashes = [u.password_hash for u in users]
    assert all("same password!" not in h for h in hashes)
    assert hashes[0] != hashes[1]  # random salt per user
    assert hashes[0].startswith(("scrypt:", "pbkdf2:"))


def test_duplicate_registration_rejected(app_store):
    app, _ = app_store
    client = app.test_client()
    register_and_login(client)
    response = client.post("/register", data={"username": "alice", "email": "x@example.com", "password": "password123"})
    assert b"already registered" in response.data


def test_csrf_blocks_posts_without_token(tmp_path):
    app, _ = make_app(tmp_path, CSRF_ENABLED=True)
    client = app.test_client()
    assert client.post("/login", data={"username": "a", "password": "b"}).status_code == 400
    page = client.get("/login").data.decode()
    token = page.split('name="csrf_token" value="')[1].split('"')[0]
    assert client.post("/login", data={"username": "a", "password": "b", "csrf_token": token}).status_code == 200
