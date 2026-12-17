"""Reference counting on delete."""

from sqlalchemy import func, select

from app.models import Chunk, File, FileChunk, get_session
from tests.conftest import random_bytes, register_and_login, upload


def _setup(app_store_pair):
    app, store = app_store_pair
    client = app.test_client()
    register_and_login(client)
    prefix = random_bytes(120_000, seed=20)
    upload(client, prefix + random_bytes(30_000, seed=21), "a.bin")
    upload(client, prefix + random_bytes(30_000, seed=22), "b.bin")
    with app.app_context():
        files = get_session().execute(select(File).order_by(File.id)).scalars().all()
        ids = [f.id for f in files]
    return app, store, client, ids


def test_deleting_one_file_keeps_shared_chunks(small_app_store):
    app, store, client, (a_id, b_id) = _setup(small_app_store)
    before = len(store.objects)
    assert client.post(f"/files/{a_id}/delete").status_code == 302
    with app.app_context():
        db = get_session()
        assert db.get(File, a_id) is None
        shared_ok = db.execute(select(func.count(Chunk.id))).scalar_one()
        assert 0 < shared_ok < before  # a's private chunks went, shared ones stayed
        assert db.execute(select(func.min(Chunk.reference_count))).scalar_one() == 1
        # b is still fully downloadable
    assert client.get(f"/files/{b_id}/download").status_code == 200
    assert len(store.objects) == shared_ok


def test_deleting_the_last_file_removes_chunks_and_objects(small_app_store):
    app, store, client, (a_id, b_id) = _setup(small_app_store)
    client.post(f"/files/{a_id}/delete")
    client.post(f"/files/{b_id}/delete")
    with app.app_context():
        db = get_session()
        assert db.execute(select(func.count(Chunk.id))).scalar_one() == 0
        assert db.execute(select(func.count(FileChunk.id))).scalar_one() == 0
        assert db.execute(select(func.count(File.id))).scalar_one() == 0
    assert store.objects == {}


def test_reference_counts_always_match_file_chunk_rows(small_app_store):
    app, _, client, (a_id, _b) = _setup(small_app_store)
    with app.app_context():
        db = get_session()
        for chunk in db.execute(select(Chunk)).scalars():
            refs = db.execute(select(func.count(FileChunk.id)).where(FileChunk.chunk_id == chunk.id)).scalar_one()
            assert chunk.reference_count == refs


def test_cannot_delete_or_download_another_users_file(small_app_store):
    app, store, _, (a_id, _b) = _setup(small_app_store)
    mallory = app.test_client()
    register_and_login(mallory, "mallory")
    assert mallory.post(f"/files/{a_id}/delete").status_code == 404
    assert mallory.get(f"/files/{a_id}/download").status_code == 404
    with app.app_context():
        assert get_session().get(File, a_id) is not None


def test_crash_after_db_commit_leaves_orphans_not_broken_files(small_app_store):
    """If object removal fails after the DB commit, metadata is already consistent."""
    from app.services.upload import delete_file
    from app.services.storage import StorageError

    app, store, _, (a_id, b_id) = _setup(small_app_store)

    def boom(key):
        raise StorageError("crash")

    store.remove = boom
    with app.app_context():
        db = get_session()
        delete_file(db, store, db.get(File, a_id))
        assert db.get(File, a_id) is None
        live_ids = {c.id for c in db.execute(select(Chunk)).scalars()}
    # orphans: more objects than chunk rows, but every chunk row still has its object
    assert len(store.objects) > len(live_ids)
    assert all(f"/{cid}" in "".join(store.objects) for cid in live_ids)
