"""Download streaming."""

import tracemalloc

from sqlalchemy import select

from app.models import File, get_session
from app.services.chunking import split_bytes, ChunkerParams
from app.services.download import stream_file
from app.services import crypto
from tests.conftest import random_bytes, register_and_login, upload


def test_chunks_come_back_in_order_and_match_original(small_app_store):
    app, store = small_app_store
    client = app.test_client()
    register_and_login(client)
    data = random_bytes(300_000, seed=30)
    upload(client, data, "orig name.bin")
    with app.app_context():
        file = get_session().execute(select(File)).scalar_one()
        fid = file.id
    response = client.get(f"/files/{fid}/download")
    assert response.status_code == 200
    assert response.data == data
    assert response.headers["Content-Length"] == str(len(data))
    assert "orig%20name.bin" in response.headers["Content-Disposition"]

    # Service level: yielded pieces are exactly the chunker's chunks, in order.
    params = ChunkerParams(1024, 16 * 1024, 12)
    with app.app_context():
        from app.models import User

        db = get_session()
        user = db.execute(select(User)).scalar_one()
        key = crypto.derive_user_key(app.config["MASTER_KEY_BYTES"], user.enc_secret)
        pieces = list(stream_file(db, store, db.get(File, fid), key))
    assert pieces == split_bytes(data, params)


def test_stored_objects_are_ciphertext(small_app_store):
    app, store = small_app_store
    client = app.test_client()
    register_and_login(client)
    data = random_bytes(50_000, seed=31)
    upload(client, data)
    blob = b"".join(store.objects.values())
    assert data[:64] not in blob


def test_download_memory_stays_flat(small_app_store):
    """Streaming 3 MB of chunks must not hold the whole file in memory at once."""
    app, store = small_app_store
    client = app.test_client()
    register_and_login(client)
    upload(client, random_bytes(3 * 1024 * 1024, seed=32))
    with app.app_context():
        db = get_session()
        from app.models import User

        user = db.execute(select(User)).scalar_one()
        key = crypto.derive_user_key(app.config["MASTER_KEY_BYTES"], user.enc_secret)
        file = db.execute(select(File)).scalar_one()
        tracemalloc.start()
        total = 0
        for piece in stream_file(db, store, file, key):
            total += len(piece)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert total == 3 * 1024 * 1024
    assert peak < 1024 * 1024  # far below the 3 MB file (one ~5 KB chunk at a time)
