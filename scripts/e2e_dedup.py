"""End-to-end dedup measurement through the real HTTP API (Flask test client).

Creates two 10 MiB files that share their first 8 MiB, registers a user, uploads both through the
resumable upload protocol (/api/uploads), runs the background jobs that chunk and encrypt them,
downloads them back (byte-for-byte check) and prints logical bytes, stored bytes and dedup %.

By default it uses the PostgreSQL database and object store configured in the environment / .env
(the schema must already be migrated: ``alembic upgrade head``). With --fake it uses SQLite and an
in-memory object store instead, so it runs without any server.

Usage: python scripts/e2e_dedup.py [--fake]
"""
import base64
import os
import random
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sqlalchemy import select  # noqa: E402

from app import create_app, jobs  # noqa: E402
from app.models import Chunk, User, get_session  # noqa: E402
from app.services.crypto import OVERHEAD  # noqa: E402
from app.services.stats import get_stats  # noqa: E402

MIB = 1024 * 1024
fake = "--fake" in sys.argv
tmp = tempfile.mkdtemp(prefix="cloudvault-e2e-")
common = {"UPLOAD_TEMP_DIR": tmp, "RATE_LIMITS": False, "MAIL_PROVIDER": "none", "AI_BASE_URL": ""}
if fake:
    from tests.fake_store import FakeObjectStore

    store = FakeObjectStore()
    app = create_app({
        **common,
        "SECRET_KEY": "e2e",
        "MASTER_KEY": base64.b64encode(os.urandom(32)).decode(),
        "DATABASE_URL": f"sqlite:///{tmp}/e2e.db",
        "AUTO_CREATE_TABLES": True,
    }, store=store)
else:
    app = create_app(common)
    store = app.extensions["object_store"]

rng = random.Random(2024)
prefix = rng.randbytes(8 * MIB)
file_a = prefix + rng.randbytes(2 * MIB)
file_b = prefix + rng.randbytes(2 * MIB)
assert len(file_a) == len(file_b) == 10 * MIB and file_a[: 8 * MIB] == file_b[: 8 * MIB]

client = app.test_client()
client.environ_base["HTTP_X_CLOUDVAULT"] = "1"  # the API requires this header on every write
user = f"e2e_{uuid.uuid4().hex[:8]}"
r = client.post("/api/auth/register", json={"username": user, "email": f"{user}@example.com",
                                            "password": "e2e correct horse 42"})
assert r.status_code == 201, r.data


def run_jobs() -> None:
    from sqlalchemy import update

    from app.models import Job, utcnow

    with app.app_context():
        while True:
            db = get_session()
            db.execute(update(Job).where(Job.status == "queued").values(run_after=utcnow()))
            db.commit()
            if not jobs.run_due():
                return


def upload(name: str, data: bytes) -> int:
    r = client.post("/api/uploads", json={"name": name, "size": len(data)})
    assert r.status_code == 201, r.data
    up = r.json
    for i in range(up["parts"]):
        part = data[i * up["part_size"]:(i + 1) * up["part_size"]]
        assert client.put(f"/api/uploads/{up['id']}/parts/{i}", data=part).status_code == 200
    assert client.post(f"/api/uploads/{up['id']}/complete").status_code == 202
    run_jobs()
    status = client.get(f"/api/uploads/{up['id']}").json
    assert status["status"] == "done", status
    return status["file_id"]


ids = {name: upload(name, data) for name, data in (("a.bin", file_a), ("b.bin", file_b))}

with app.app_context():
    db = get_session()
    uid = db.execute(select(User.id).where(User.username == user)).scalar_one()
    stats = get_stats(db, uid)
    shared = db.execute(select(Chunk).where(Chunk.owner_id == uid, Chunk.reference_count > 1)).scalars().all()
    shared_bytes = sum(c.size for c in shared)

ok_a = client.get(f"/api/files/{ids['a.bin']}/content").data == file_a
ok_b = client.get(f"/api/files/{ids['b.bin']}/content").data == file_b
objects = len(list(store.list_keys())) if fake else None

print(f"mode                : {'fake (SQLite + in-memory store)' if fake else 'configured PostgreSQL + object store'}")
print(f"files               : 2 x {10 * MIB} bytes (10 MiB each), shared prefix {8 * MIB} bytes (8 MiB)")
print(f"logical bytes       : {stats.logical_bytes}")
print(f"stored unique bytes : {stats.stored_bytes}   (plaintext length of unique chunks)")
print(f"chunks stored       : {stats.chunk_count}")
print(f"shared chunks (ref>1): {len(shared)} holding {shared_bytes} bytes")
print(f"bytes saved         : {stats.saved_bytes}")
print(f"dedup percentage    : {stats.dedup_percent}%")
print(f"ciphertext overhead : {stats.chunk_count * OVERHEAD} bytes ({OVERHEAD} B per chunk: 12 nonce + 16 tag)")
if objects is not None:
    print(f"objects in store    : {objects}")
print(f"download a.bin identical: {ok_a}; download b.bin identical: {ok_b}")
assert ok_a and ok_b
assert stats.saved_bytes > 0, "expected the shared prefix to be stored only once"
