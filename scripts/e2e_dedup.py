"""End-to-end dedup measurement through the real HTTP stack (Flask test client).

Creates two 10 MiB files that share their first 8 MiB, registers a user, uploads both,
downloads them back (byte-for-byte check) and prints logical bytes, stored bytes and dedup %.

Uses the services configured in the environment / .env (PostgreSQL + MinIO). With --fake it
uses SQLite and an in-memory object store instead, so it runs without any server.

Usage: python scripts/e2e_dedup.py [--fake]
"""
import base64
import io
import os
import random
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sqlalchemy import select  # noqa: E402

from app import create_app  # noqa: E402
from app.models import Chunk, File, get_session  # noqa: E402
from app.services.crypto import OVERHEAD  # noqa: E402

MIB = 1024 * 1024
fake = "--fake" in sys.argv
tmp = tempfile.mkdtemp(prefix="scs-e2e-")
if fake:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tests.fake_store import FakeObjectStore

    store = FakeObjectStore()
    app = create_app(
        {
            "SECRET_KEY": "e2e",
            "MASTER_KEY": base64.b64encode(os.urandom(32)).decode(),
            "DATABASE_URL": f"sqlite:///{tmp}/e2e.db",
            "UPLOAD_TEMP_DIR": tmp,
            "CSRF_ENABLED": False,
        },
        store=store,
    )
else:
    app = create_app({"UPLOAD_TEMP_DIR": tmp, "CSRF_ENABLED": False})
    store = app.extensions["object_store"]

rng = random.Random(2024)
prefix = rng.randbytes(8 * MIB)
file_a = prefix + rng.randbytes(2 * MIB)
file_b = prefix + rng.randbytes(2 * MIB)
assert len(file_a) == len(file_b) == 10 * MIB and file_a[: 8 * MIB] == file_b[: 8 * MIB]

client = app.test_client()
user = f"e2e_{uuid.uuid4().hex[:8]}"
client.post("/register", data={"username": user, "email": f"{user}@example.com", "password": "e2e-password-1"})
client.post("/login", data={"username": user, "password": "e2e-password-1"})
for name, data in (("a.bin", file_a), ("b.bin", file_b)):
    r = client.post("/upload", data={"file": (io.BytesIO(data), name)}, content_type="multipart/form-data")
    assert r.status_code == 302, r.status_code

with app.app_context():
    db = get_session()
    files = db.execute(select(File).order_by(File.id)).scalars().all()
    ids = {f.original_name: f.id for f in files if f.owner.username == user}
    from app.models import User
    from app.services.stats import get_stats

    uid = db.execute(select(User.id).where(User.username == user)).scalar_one()
    stats = get_stats(db, uid)
    shared = db.execute(select(Chunk).where(Chunk.owner_id == uid, Chunk.reference_count > 1)).scalars().all()

ok_a = client.get(f"/files/{ids['a.bin']}/download").data == file_a
ok_b = client.get(f"/files/{ids['b.bin']}/download").data == file_b
objects = len(list(store.list_keys())) if fake else None

print(f"mode                : {'fake (SQLite + in-memory store)' if fake else 'configured PostgreSQL + object store'}")
print(f"files               : 2 x {10 * MIB} bytes (10 MiB each), shared prefix {8 * MIB} bytes (8 MiB)")
print(f"logical bytes       : {stats.logical_bytes}")
print(f"stored unique bytes : {stats.stored_bytes}   (plaintext length of unique chunks)")
print(f"chunks stored       : {stats.chunk_count}")
print(f"shared chunks (ref>1): {len(shared)} holding {sum(c.size for c in shared)} bytes")
print(f"bytes saved         : {stats.saved_bytes}")
print(f"dedup percentage    : {stats.dedup_percent}%")
print(f"ciphertext overhead : {stats.chunk_count * OVERHEAD} bytes ({OVERHEAD} B per chunk: 12 nonce + 16 tag)")
if objects is not None:
    print(f"objects in store    : {objects}")
print(f"download a.bin identical: {ok_a}; download b.bin identical: {ok_b}")
assert ok_a and ok_b
