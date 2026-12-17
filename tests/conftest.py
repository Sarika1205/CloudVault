"""Shared fixtures.

Every test runs on SQLite by default. With TEST_DATABASE_URL set (docker compose run --rm test)
the same tests run on a real PostgreSQL database that was created by the Alembic migrations.
"""

from __future__ import annotations

import base64
import os
import random

import pytest
from sqlalchemy import create_engine, text

from app import create_app, jobs
from app.models import Base
from tests.fake_store import FakeObjectStore

MASTER_KEY = base64.b64encode(bytes(range(32))).decode()
PASSWORD = "correct horse 42"
PG = os.environ.get("TEST_DATABASE_URL")
#: Small chunk parameters so most tests run in milliseconds (mean chunk ~ 4 KiB + 1 KiB).
SMALL = {"CHUNK_MIN_SIZE": 1024, "CHUNK_MAX_SIZE": 16 * 1024, "CHUNK_BOUNDARY_BITS": 12}


@pytest.fixture(scope="session", autouse=True)
def _database():
    if PG:
        from alembic import command
        from alembic.config import Config

        admin = create_engine(os.environ["TEST_ADMIN_URL"], isolation_level="AUTOCOMMIT")
        name = PG.rsplit("/", 1)[1]
        with admin.connect() as db:
            db.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            db.execute(text(f"CREATE DATABASE {name}"))
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", PG.replace("%", "%%"))
        command.upgrade(config, "head")
    yield


def make_app(tmp_path, store=None, **overrides):
    """Return ``(app, store)`` using an empty database."""
    store = store or FakeObjectStore()
    if PG:
        engine = create_engine(PG)
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        with engine.begin() as db:
            db.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        engine.dispose()
    config = {
        "SECRET_KEY": "test-secret", "MASTER_KEY": MASTER_KEY, "DATABASE_URL": PG or f"sqlite:///{tmp_path / 'test.db'}",
        "AUTO_CREATE_TABLES": not PG, "UPLOAD_TEMP_DIR": str(tmp_path / "tmp"), "TESTING": True, "RATE_LIMITS": False,
        "PUBLIC_URL": "http://localhost", "UPLOAD_PART_BYTES": 256 * 1024, "MAIL_PROVIDER": "none", "AI_BASE_URL": "",
        **SMALL, **overrides,
    }
    return create_app(config, store=store), store


@pytest.fixture
def app_store(tmp_path):
    app, store = make_app(tmp_path)
    yield app, store
    app.extensions["db_engine"].dispose()


@pytest.fixture
def app(app_store):
    return app_store[0]


@pytest.fixture
def store(app_store):
    return app_store[1]


class Person:
    """A signed-in test client with short helpers."""

    def __init__(self, app, name: str, register: bool = True) -> None:
        self.app, self.name = app, name
        self.http = app.test_client()
        self.http.environ_base["HTTP_X_CLOUDVAULT"] = "1"
        if register:
            r = self.post("/auth/register", username=name, email=f"{name}@example.com", password=PASSWORD)
            assert r.status_code == 201, r.data
            self.id = r.json["user"]["id"]

    def get(self, path: str, **kw):
        return self.http.get("/api" + path, **kw)

    def post(self, path: str, **data):
        return self.http.post("/api" + path, json=data)

    def patch(self, path: str, **data):
        return self.http.patch("/api" + path, json=data)

    def put(self, path: str, **data):
        return self.http.put("/api" + path, json=data)

    def delete(self, path: str):
        return self.http.delete("/api" + path)

    def send(self, data: bytes, name: str = "file.bin", base: str = "", **extra) -> str:
        """Upload through the real resumable protocol; returns the upload id."""
        r = self.post(f"{base}/uploads", name=name, size=len(data), **extra)
        assert r.status_code == 201, r.data
        up = r.json
        for i in range(up["parts"]):
            part = data[i * up["part_size"]:(i + 1) * up["part_size"]]
            assert self.http.put(f"/api{base}/uploads/{up['id']}/parts/{i}", data=part).status_code == 200
        assert self.post(f"{base}/uploads/{up['id']}/complete").status_code == 202
        work(self.app)
        return up["id"]

    def upload(self, data: bytes, name: str = "file.bin", **extra) -> int:
        """Upload and process a file; returns its id."""
        status = self.get("/uploads/" + self.send(data, name, **extra)).json
        assert status["status"] == "done", status
        return status["file_id"]

    def download(self, file_id: int):
        return self.get(f"/files/{file_id}/content")

    def verify_email(self):
        from app.models import User, get_session

        with self.app.app_context():
            get_session().get(User, self.id).email_verified = True
            get_session().commit()
        return self


def work(app) -> int:
    """Run all queued background jobs, including ones scheduled a few seconds ahead."""
    from sqlalchemy import update

    from app.models import Job, get_session, utcnow

    total = 0
    with app.app_context():
        while True:
            db = get_session()
            db.execute(update(Job).where(Job.status == "queued").values(run_after=utcnow()))
            db.commit()
            done = jobs.run_due()
            total += done
            if not done:
                return total


@pytest.fixture
def alice(app):
    return Person(app, "alice")


@pytest.fixture
def bob(app):
    return Person(app, "bob")


def random_bytes(n: int, seed: int) -> bytes:
    return random.Random(seed).randbytes(n)
