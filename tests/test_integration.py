"""Integration test against real PostgreSQL and an S3/MinIO endpoint.

Runs only when both are reachable. Configure with the same variables as the app
(DATABASE_URL, MINIO_ENDPOINT, MINIO_ACCESS_KEY, MINIO_SECRET_KEY); otherwise it is skipped.
"""

import os
import socket
import uuid

import pytest

from app import create_app
from tests.conftest import MASTER_KEY, random_bytes, register_and_login, upload


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _endpoints():
    db_url = os.environ.get("DATABASE_URL", "")
    endpoint = os.environ.get("MINIO_ENDPOINT", "")
    if not db_url.startswith("postgresql") or not endpoint:
        return None
    from sqlalchemy.engine import make_url

    url = make_url(db_url)
    m_host, _, m_port = endpoint.partition(":")
    if _reachable(url.host or "localhost", url.port or 5432) and _reachable(m_host, int(m_port or 9000)):
        return db_url, endpoint
    return None


@pytest.mark.skipif(_endpoints() is None, reason="PostgreSQL and MinIO are not both reachable")
def test_full_stack_upload_download_delete(tmp_path):
    db_url, endpoint = _endpoints()
    bucket = f"it-{uuid.uuid4().hex[:12]}"
    app = create_app(
        {
            "SECRET_KEY": "x",
            "MASTER_KEY": MASTER_KEY,
            "DATABASE_URL": db_url,
            "MINIO_ENDPOINT": endpoint,
            "MINIO_ACCESS_KEY": os.environ.get("MINIO_ACCESS_KEY", "minioadmin"),
            "MINIO_SECRET_KEY": os.environ.get("MINIO_SECRET_KEY", "minioadmin"),
            "MINIO_BUCKET": bucket,
            "UPLOAD_TEMP_DIR": str(tmp_path),
            "CSRF_ENABLED": False,
            "CHUNK_MIN_SIZE": 1024,
            "CHUNK_MAX_SIZE": 16384,
            "CHUNK_BOUNDARY_BITS": 12,
        }
    )
    store = app.extensions["object_store"]
    client = app.test_client()
    username = f"it_{uuid.uuid4().hex[:8]}"
    register_and_login(client, username)
    data = random_bytes(200_000, seed=40)
    upload(client, data, "it.bin")
    from sqlalchemy import select

    from app.models import File, get_session

    with app.app_context():
        file = get_session().execute(select(File).where(File.original_name == "it.bin")).scalars().all()[-1]
        fid = file.id
    keys = list(store.list_keys())
    assert keys and client.get(f"/files/{fid}/download").data == data
    client.post(f"/files/{fid}/delete")
    assert list(store.list_keys()) == []
    store._client.remove_bucket(bucket)
