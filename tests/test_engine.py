"""Storage engine: upload protocol, deduplication, reference counts, versions, integrity, maintenance."""

import base64
import os
import threading
import tracemalloc

import pytest
from sqlalchemy import create_engine, func, select, text

from app import jobs
from app.models import Chunk, File, FileChunk, FileVersion, Job, Upload, User, get_session
from app.services import crypto, maintenance
from app.services.chunking import ChunkerParams, split_bytes
from app.services.download import stream_version
from app.services.storage import StorageError
from tests.conftest import MASTER_KEY, PG, Person, make_app, random_bytes, work

PARAMS = ChunkerParams(1024, 16 * 1024, 12)


def scalar(app, query):
    with app.app_context():
        return get_session().execute(query).scalar_one()


def refcounts_ok(app) -> bool:
    with app.app_context():
        db = get_session()
        counts = dict(db.execute(select(FileChunk.chunk_id, func.count()).group_by(FileChunk.chunk_id)).all())
        return all(c.reference_count == counts.get(c.id, 0) for c in db.execute(select(Chunk)).scalars())


# --- upload and download ------------------------------------------------------------------------

def test_roundtrip_with_many_parts_and_headers(alice, store):
    data = random_bytes(900_000, 30)
    file_id = alice.upload(data, "orig näme.bin")
    r = alice.download(file_id)
    assert r.data == data and r.headers["Content-Length"] == str(len(data))
    assert "attachment" in r.headers["Content-Disposition"] and "orig%20n%C3%A4me.bin" in r.headers["Content-Disposition"]
    assert data[:64] not in b"".join(store.objects.values())  # only ciphertext is stored


@pytest.mark.parametrize("header,start,end", [("bytes=0-99", 0, 99), ("bytes=5000-60000", 5000, 60000),
                                              ("bytes=-10", 199_990, 199_999), ("bytes=199999-", 199_999, 199_999)])
def test_range_requests(alice, header, start, end):
    data = random_bytes(200_000, 31)
    file_id = alice.upload(data)
    r = alice.get(f"/files/{file_id}/content", headers={"Range": header})
    assert r.status_code == 206 and r.data == data[start:end + 1]
    assert r.headers["Content-Range"] == f"bytes {start}-{end}/200000"
    assert alice.get(f"/files/{file_id}/content", headers={"Range": "bytes=200000-"}).status_code == 416


def test_empty_file_works(alice, store):
    file_id = alice.upload(b"", "empty.txt")
    assert alice.download(file_id).data == b"" and store.objects == {}


def test_resume_returns_received_parts_and_complete_is_idempotent(alice, app):
    data = random_bytes(700_000, 32)
    up = alice.post("/uploads", name="a.bin", size=len(data), client_key="k1").json
    size = up["part_size"]
    alice.http.put(f"/api/uploads/{up['id']}/parts/1", data=data[size:2 * size])
    again = alice.post("/uploads", name="a.bin", size=len(data), client_key="k1").json
    assert again["id"] == up["id"] and again["received"] == [1]
    assert alice.post(f"/uploads/{up['id']}/complete").status_code == 409  # parts missing
    for i in (0, 1, 2):  # part 1 twice: harmless
        assert alice.http.put(f"/api/uploads/{up['id']}/parts/{i}", data=data[i * size:(i + 1) * size]).status_code == 200
    assert alice.post(f"/uploads/{up['id']}/complete").status_code == 202
    assert alice.post(f"/uploads/{up['id']}/complete").status_code == 202
    work(app)
    assert scalar(app, select(func.count(File.id))) == 1
    assert alice.download(alice.get(f"/uploads/{up['id']}").json["file_id"]).data == data


def test_upload_validation(tmp_path):
    app, _ = make_app(tmp_path, MAX_UPLOAD_BYTES=5000)
    alice = Person(app, "alice")
    assert alice.post("/uploads", name="x", size=5001).status_code == 413
    assert alice.post("/uploads", name="x", size=-1).status_code == 413
    assert alice.post("/uploads", name="..", size=1).status_code == 400
    up = alice.post("/uploads", name="../../etc/pass\x00wd".replace("\x00", "\x01"), size=10).json
    assert up["name"] == "passwd"
    assert alice.http.put(f"/api/uploads/{up['id']}/parts/0", data=b"short").status_code == 400
    assert alice.http.put(f"/api/uploads/{up['id']}/parts/1", data=b"x" * 10).status_code == 400
    assert alice.http.put(f"/api/uploads/{up['id']}/parts/0", data=b"x" * 10**6).status_code == 400


def test_same_name_is_kept_twice(alice):
    alice.upload(b"one", "a.txt")
    second = alice.upload(b"two", "a.txt")
    assert alice.get(f"/files/{second}").json["name"] == "a (1).txt"


def test_storage_outage_retries_then_fails_cleanly(alice, app, store):
    store.fail_after_puts = 2
    up = alice.get("/uploads/" + alice.send(random_bytes(100_000, 9))).json
    assert up["status"] == "failed" and "again" in up["error"]
    assert store.objects == {}  # everything the failed attempts wrote was removed
    with app.app_context():
        db = get_session()
        assert db.execute(select(File)).first() is None and db.execute(select(Chunk)).first() is None
        job = db.execute(select(Job).where(Job.kind == "ingest")).scalar_one()
        assert (job.status, job.attempts) == ("failed", jobs.MAX_ATTEMPTS)


def test_temporary_outage_recovers_on_retry(alice, app, store):
    data, real_put, failures = random_bytes(50_000, 8), store.put, [2]

    def flaky(key, blob):
        if failures[0]:
            failures[0] -= 1
            raise StorageError("blip")
        real_put(key, blob)

    store.put = flaky
    assert alice.download(alice.upload(data)).data == data


def test_restart_in_the_middle_is_reported(alice, app):
    up = alice.post("/uploads", name="a.bin", size=10).json
    from app.services.drive import discard_parts

    with app.app_context():
        get_session().add(Job(kind="scan", user_id=alice.id, payload={}, status="running"))
        get_session().commit()
        discard_parts(up["id"])  # what an ephemeral disk does on restart
        jobs.recover()
        assert get_session().execute(select(Job.status).where(Job.kind == "scan")).scalar_one() == "queued"
    assert alice.get(f"/uploads/{up['id']}").json["status"] == "failed"


def test_download_memory_stays_flat(alice, app, store):
    file_id = alice.upload(random_bytes(3 * 1024 * 1024, 33))
    with app.app_context():
        db = get_session()
        file = db.get(File, file_id)
        tracemalloc.start()
        total = sum(len(p) for p in stream_version(db, store, app.extensions["keyring"], db.get(User, alice.id), file.version_id))
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert total == 3 * 1024 * 1024 and peak < 1.5 * 1024 * 1024


# --- deduplication and reference counts ----------------------------------------------------------

def test_shared_chunks_are_stored_once(alice, app, store):
    prefix = random_bytes(150_000, 10)
    a, b = prefix + random_bytes(30_000, 11), prefix + random_bytes(30_000, 12)
    alice.upload(a, "a.bin")
    alice.upload(b, "b.bin")
    unique = {bytes(c) for c in split_bytes(a, PARAMS)} | {bytes(c) for c in split_bytes(b, PARAMS)}
    assert len(store.chunks()) == len(unique) == store.put_calls
    out = alice.get("/insights").json
    assert out["logical"] == len(a) + len(b) and out["stored"] == sum(map(len, unique))
    assert refcounts_ok(app)


def test_dedup_never_crosses_users(alice, bob, app, store):
    data = random_bytes(60_000, 13)
    alice.upload(data)
    bob.upload(data)
    assert scalar(app, select(func.max(Chunk.reference_count))) == 1
    assert len(store.chunks()) == 2 * len(split_bytes(data, PARAMS))


def test_repeated_content_inside_one_file(alice, app):
    alice.upload(random_bytes(40_000, 14) * 3)
    assert scalar(app, select(func.sum(Chunk.reference_count))) == scalar(app, select(func.count(FileChunk.id)))
    assert scalar(app, select(func.count(Chunk.id))) < scalar(app, select(func.count(FileChunk.id)))


def test_trash_restore_and_purge_keep_counts_right(alice, app, store):
    prefix = random_bytes(120_000, 20)
    a = alice.upload(prefix + random_bytes(30_000, 21), "a.bin")
    b = alice.upload(prefix + random_bytes(30_000, 22), "b.bin")
    before = len(store.chunks())
    assert alice.post("/items/purge", files=[a]).status_code == 409  # only from the trash
    assert alice.post("/items/trash", files=[a]).status_code == 200
    assert len(store.chunks()) == before
    assert [f["id"] for f in alice.get("/items?view=trash").json["files"]] == [a]
    alice.post("/items/restore", files=[a])
    assert len(alice.get("/items").json["files"]) == 2
    alice.post("/items/trash", files=[a])
    freed = alice.post("/items/purge", files=[a]).json["freed"]
    assert 30_000 <= freed < 60_000 and 0 < len(store.chunks()) < before
    assert refcounts_ok(app) and alice.download(b).status_code == 200
    alice.post("/items/trash", files=[b])
    assert alice.post("/trash/empty").json["files"] == 1
    assert store.objects == {} and scalar(app, select(func.count(Chunk.id))) == 0


def test_crash_between_commit_and_object_removal_leaves_only_orphans(alice, app, store):
    data = random_bytes(80_000, 23)
    a = alice.upload(data)
    alice.post("/items/trash", files=[a])
    real, store.remove = store.remove, lambda key: (_ for _ in ()).throw(StorageError("crash"))
    alice.post("/items/purge", files=[a])
    store.remove = real
    with app.app_context():
        report = maintenance.reconcile(get_session(), store)
        assert report["orphans"] == len(store.objects) > 0 and report["missing"] == 0
        maintenance.reconcile(get_session(), store, fix=True)
    assert store.objects == {}


def test_reconcile_spares_fresh_objects_and_reports_damage(alice, app, store):
    from datetime import timedelta

    alice.upload(random_bytes(60_000, 24))
    store.put(f"chunks/{alice.id}/999999", b"upload in progress")
    store.age = timedelta(minutes=1)
    with app.app_context():
        db = get_session()
        assert maintenance.reconcile(db, store, fix=True)["orphans"] == 0
        lost = next(iter(store.chunks()))
        del store.objects[lost]
        db.execute(text("UPDATE chunks SET reference_count = reference_count + 5"))
        db.commit()
        report = maintenance.reconcile(db, store, fix=True)
        assert report["missing"] == 1 and report["bad_refcounts"] > 0
    assert refcounts_ok(app)


def test_copy_stores_no_new_bytes(alice, app, store):
    a = alice.upload(random_bytes(90_000, 25), "a.bin")
    before = len(store.chunks())
    folder = alice.post("/folders", name="Copies").json["id"]
    assert alice.post("/items/copy", files=[a], folder_id=folder).status_code == 200
    work(app)
    assert len(store.chunks()) == before and refcounts_ok(app)
    copy = alice.get(f"/items?folder={folder}").json["files"][0]
    alice.post("/items/trash", files=[a])
    alice.post("/items/purge", files=[a])
    assert alice.download(copy["id"]).data == random_bytes(90_000, 25)


# --- versions, quota, integrity -------------------------------------------------------------------

def test_versions_restore_and_prune(tmp_path):
    app, _ = make_app(tmp_path, MAX_VERSIONS=3)
    alice = Person(app, "alice")
    first = random_bytes(30_000, 40)
    file_id = alice.upload(first, "doc.bin")
    for seed in (41, 42):
        alice.upload(random_bytes(30_000, seed), "ignored.bin", file_id=file_id)
    versions = alice.get(f"/files/{file_id}").json["versions"]
    assert [v["number"] for v in versions] == [3, 2, 1] and versions[0]["current"]
    assert alice.get(f"/files/{file_id}/content?version={versions[2]['id']}").data == first
    assert alice.post(f"/files/{file_id}/versions/{versions[2]['id']}/restore").status_code == 200
    work(app)
    assert alice.download(file_id).data == first
    assert [v["number"] for v in alice.get(f"/files/{file_id}").json["versions"]] == [4, 3, 2]  # oldest pruned
    assert refcounts_ok(app)


def test_quota_counts_unique_bytes_only(tmp_path):
    app, store = make_app(tmp_path, QUOTA_FREE=100_000)
    alice = Person(app, "alice")
    data = random_bytes(70_000, 50)
    alice.upload(data, "a.bin")
    alice.upload(data, "again.bin")  # a duplicate needs no space, so it fits
    objects = len(store.objects)
    up = alice.get("/uploads/" + alice.send(random_bytes(70_000, 51), "b.bin")).json
    assert up["status"] == "failed" and "storage" in up["error"]
    assert len(store.objects) == objects and refcounts_ok(app)


def test_verify_detects_damage(alice, store):
    file_id = alice.upload(random_bytes(50_000, 60))
    good = alice.post(f"/files/{file_id}/verify").json
    assert good["ok"] and good["bytes"] == 50_000
    key = next(iter(store.chunks()))
    store.objects[key] = store.objects[key][:-1] + bytes([store.objects[key][-1] ^ 1])
    assert alice.post(f"/files/{file_id}/verify").json["ok"] is False


def test_key_rotation_re_encrypts_everything(tmp_path):
    app, store = make_app(tmp_path)
    alice = Person(app, "alice")
    data = b"A plain text about key rotation. " * 900
    file_id = alice.upload(data, "notes.txt")
    link = alice.post("/links", file_id=file_id, permission="download").json["url"]
    old_keys = set(store.chunks())
    new = base64.b64encode(os.urandom(32)).decode()
    ring = crypto.KeyRing.from_settings(new, 2, f"1:{MASTER_KEY}")
    app.extensions["keyring"] = ring
    assert alice.download(file_id).data == data  # readable before the rotation ran
    with app.app_context():
        done = maintenance.rotate_keys(get_session(), store, ring)
        assert done["chunks"] == len(old_keys) and done["passages"] > 0 and done["links"] == 1
        assert maintenance.rotate_keys(get_session(), store, ring)["chunks"] == 0
    assert not old_keys & set(store.chunks())
    app.extensions["keyring"] = crypto.KeyRing.from_settings(new, 2)  # the old key is gone for good
    assert alice.download(file_id).data == data
    assert alice.get(f"/shares?file_id={file_id}").json["links"][0]["url"] == link
    assert alice.post("/assistant", question="what is the rotation about?").json["sources"]


def test_trash_retention_removes_nested_folders(alice, app, store):
    from datetime import timedelta

    from app.models import Folder, utcnow

    top = alice.post("/folders", name="Top").json["id"]
    inner = alice.post("/folders", name="Inner", parent_id=top).json["id"]
    alice.upload(random_bytes(20_000, 70), "deep.bin", folder_id=inner)
    alice.post("/items/trash", folders=[top])
    with app.app_context():
        db = get_session()
        assert maintenance.purge_trash(db, store, utcnow() - timedelta(days=30)) == 0
        assert maintenance.purge_trash(db, store, utcnow()) == 1
        assert db.execute(select(func.count(Folder.id))).scalar_one() == 0
    assert store.objects == {}


# --- PostgreSQL only -----------------------------------------------------------------------------

@pytest.mark.skipif(not PG, reason="needs PostgreSQL")
def test_concurrent_uploads_of_overlapping_content(tmp_path):
    """The original upsert could deadlock here: same chunks, opposite order, many threads."""
    app, store = make_app(tmp_path)
    alice = Person(app, "alice")
    x, y = random_bytes(60_000, 80), random_bytes(60_000, 81)
    errors = []

    def job(index: int):
        try:
            with app.app_context():
                db = get_session()
                import io

                from app.services.upload import store_file

                data = (x + y if index % 2 else y + x) + bytes([index]) * 500
                store_file(db, store, app.extensions["keyring"], db.get(User, alice.id), f"{index}.bin", io.BytesIO(data),
                           len(data), app.config["CHUNKER_PARAMS"], created_by=alice.id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=job, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and scalar(app, select(func.count(File.id))) == 12 and refcounts_ok(app)


@pytest.mark.skipif(not PG, reason="needs PostgreSQL")
def test_migration_keeps_files_of_the_original_app(tmp_path):
    """Build a database exactly as the old app left it, migrate it, and read the file back."""
    from alembic import command
    from alembic.config import Config

    from tests.fake_store import FakeObjectStore

    url = PG.rsplit("/", 1)[0] + "/cloudvault_legacy"
    admin = create_engine(os.environ["TEST_ADMIN_URL"], isolation_level="AUTOCOMMIT")
    with admin.connect() as db:
        db.execute(text("DROP DATABASE IF EXISTS cloudvault_legacy WITH (FORCE)"))
        db.execute(text("CREATE DATABASE cloudvault_legacy"))
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0001")
    secret, store, data = os.urandom(32), FakeObjectStore(), b"legacy words " * 4000
    key = crypto.derive_user_key(crypto.load_master_key(MASTER_KEY), secret)
    engine = create_engine(url)
    with engine.begin() as db:
        db.execute(text("INSERT INTO users (username,email,password_hash,enc_secret) VALUES ('old','old@example.com','x',:s)"), {"s": secret})
        db.execute(text("INSERT INTO files (owner_id,original_name,stored_name,size) VALUES (1,'old.txt','old.txt',:n)"), {"n": len(data)})
        from app.services.chunking import sha256_hex

        for order, piece in enumerate(split_bytes(data, PARAMS)):
            digest = sha256_hex(piece)
            chunk = db.execute(text("INSERT INTO chunks (owner_id,hash,size,reference_count) VALUES (1,:h,:n,1) "
                                    "ON CONFLICT (owner_id,hash) DO UPDATE SET reference_count=chunks.reference_count+1 RETURNING id"),
                               {"h": digest, "n": len(piece)}).scalar_one()
            store.objects[f"chunks/1/{chunk}"] = crypto.encrypt_chunk(key, piece, crypto.chunk_aad(1, digest))
            db.execute(text("INSERT INTO file_chunks (file_id,chunk_id,chunk_order) VALUES (1,:c,:o)"), {"c": chunk, "o": order})
    command.upgrade(config, "head")
    app, _ = make_app(tmp_path, store=store, DATABASE_URL=url)
    with app.app_context():
        get_session().add(Job(kind="housekeeping", payload={}))
        get_session().commit()
    work(app)
    with app.app_context():
        db = get_session()
        file = db.execute(select(File)).scalar_one()
        version = db.get(FileVersion, file.version_id)
        content = b"".join(stream_version(db, store, app.extensions["keyring"], db.get(User, 1), version.id))
        assert content == data and file.kind == "document" and len(file.sha256) == 64 and version.number == 1
    app.extensions["db_engine"].dispose()


@pytest.mark.skipif(not os.environ.get("MINIO_ENDPOINT") or not PG, reason="needs MinIO")
def test_full_stack_on_real_object_storage(tmp_path):
    import uuid

    from app.services.storage import MinioStore

    bucket = f"it-{uuid.uuid4().hex[:12]}"
    real = MinioStore(os.environ["MINIO_ENDPOINT"], os.environ["MINIO_ACCESS_KEY"], os.environ["MINIO_SECRET_KEY"], bucket)
    app, _ = make_app(tmp_path, store=real)
    alice = Person(app, "alice")
    data = random_bytes(200_000, 90)
    file_id = alice.upload(data)
    keys = list(real.list_keys())
    assert keys and alice.download(file_id).data == data
    with app.app_context():
        assert maintenance.reconcile(get_session(), real)["missing"] == 0
    alice.post("/items/trash", files=[file_id])
    alice.post("/trash/empty")
    assert list(real.list_keys()) == []
    with pytest.raises(StorageError):
        real.get(keys[0])
    real._client.remove_bucket(bucket)


def test_unreachable_storage_raises_storage_error():
    from app.services.storage import MinioStore

    with pytest.raises(StorageError):  # the original code let raw urllib3 errors escape
        MinioStore("127.0.0.1:9", "a", "b", "bucket").get("x")


def test_uploads_table_is_cleaned(alice, app):
    from datetime import timedelta

    from app.models import utcnow

    up = alice.post("/uploads", name="a.bin", size=10).json
    with app.app_context():
        db = get_session()
        db.get(Upload, up["id"]).created_at = utcnow() - timedelta(days=2)
        db.add(Job(kind="housekeeping", payload={}))
        db.commit()
    work(app)
    assert alice.get(f"/uploads/{up['id']}").status_code == 404
