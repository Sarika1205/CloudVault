"""Shared fixtures: app factory with SQLite + fake object store."""

from __future__ import annotations

import base64
import io
import random

import pytest

from app import create_app
from tests.fake_store import FakeObjectStore

MASTER_KEY = base64.b64encode(bytes(range(32))).decode()


def make_app(tmp_path, **overrides):
    """Return ``(app, store)`` using a throw-away SQLite database."""
    store = FakeObjectStore()
    config = {
        "SECRET_KEY": "test-secret",
        "MASTER_KEY": MASTER_KEY,
        "DATABASE_URL": f"sqlite:///{tmp_path / 'test.db'}",
        "UPLOAD_TEMP_DIR": str(tmp_path / "tmp"),
        "CSRF_ENABLED": False,
        "TESTING": True,
    }
    config.update(overrides)
    return create_app(config, store=store), store


#: Small chunk parameters so most tests run in milliseconds (mean chunk ~ 4 KiB + 1 KiB).
SMALL = {"CHUNK_MIN_SIZE": 1024, "CHUNK_MAX_SIZE": 16 * 1024, "CHUNK_BOUNDARY_BITS": 12}


@pytest.fixture
def app_store(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def small_app_store(tmp_path):
    return make_app(tmp_path, **SMALL)


def register_and_login(client, username="alice", password="correct horse"):
    client.post("/register", data={"username": username, "email": f"{username}@example.com", "password": password})
    return client.post("/login", data={"username": username, "password": password})


def upload(client, data: bytes, name="file.bin"):
    return client.post("/upload", data={"file": (io.BytesIO(data), name)}, content_type="multipart/form-data")


def random_bytes(n: int, seed: int) -> bytes:
    return random.Random(seed).randbytes(n)
