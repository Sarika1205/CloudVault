"""Deduplication and dashboard statistics (uses the real 256 KB / 10 MB chunker settings)."""

import pytest
from sqlalchemy import func, select

from app.models import Chunk, File, FileChunk, User, get_session
from app.services.chunking import ChunkerParams, sha256_hex, split_bytes
from app.services.stats import get_stats
from tests.conftest import make_app, random_bytes, register_and_login, upload

MIB = 1024 * 1024


@pytest.fixture(scope="module")
def shared_prefix_files():
    prefix = random_bytes(8 * MIB, seed=10)
    return prefix + random_bytes(2 * MIB, seed=11), prefix + random_bytes(2 * MIB, seed=12)


@pytest.fixture(scope="module")
def uploaded(tmp_path_factory, shared_prefix_files):
    app, store = make_app(tmp_path_factory.mktemp("dedup"))
    client = app.test_client()
    register_and_login(client)
    for index, data in enumerate(shared_prefix_files):
        assert upload(client, data, f"f{index}.bin").status_code == 302
    return app, store, client


def test_shared_prefix_chunks_are_stored_once(uploaded, shared_prefix_files):
    app, store, _ = uploaded
    chunks_a = [sha256_hex(c) for c in split_bytes(shared_prefix_files[0])]
    chunks_b = [sha256_hex(c) for c in split_bytes(shared_prefix_files[1])]
    shared = set(chunks_a) & set(chunks_b)
    assert shared, "the 8 MB prefix must contain at least one complete shared chunk"
    with app.app_context():
        db = get_session()
        for digest in shared:
            row = db.execute(select(Chunk).where(Chunk.hash == digest)).scalar_one()  # exactly ONE row
            assert row.reference_count == 2
        total = db.execute(select(func.count(Chunk.id))).scalar_one()
        assert total == len(set(chunks_a) | set(chunks_b))
        assert total < len(chunks_a) + len(chunks_b)
    assert len(store.objects) == total  # one object per unique chunk
    assert store.put_calls == total  # shared bytes were uploaded only once


def test_dashboard_stats_report_the_right_numbers(uploaded, shared_prefix_files):
    app, _, client = uploaded
    chunks = {}
    for data in shared_prefix_files:
        for c in split_bytes(data):
            chunks[sha256_hex(c)] = len(c)
    logical = sum(len(d) for d in shared_prefix_files)
    stored = sum(chunks.values())
    with app.app_context():
        db = get_session()
        user_id = db.execute(select(User.id)).scalar_one()
        stats = get_stats(db, user_id)
    assert (stats.logical_bytes, stats.stored_bytes, stats.chunk_count) == (logical, stored, len(chunks))
    assert stats.dedup_percent == round(100 * (1 - stored / logical), 2) and stats.dedup_percent > 30
    page = client.get("/dashboard").data.decode()
    assert f"{stats.dedup_percent:.2f}%" in page and f"{logical} B" in page


def test_dedup_is_limited_to_a_single_user(tmp_path):
    app, store = make_app(tmp_path, CHUNK_MIN_SIZE=1024, CHUNK_MAX_SIZE=16384, CHUNK_BOUNDARY_BITS=12)
    data = random_bytes(60_000, seed=13)
    for name in ("alice", "bob"):
        client = app.test_client()
        register_and_login(client, name)
        upload(client, data)
    with app.app_context():
        db = get_session()
        assert db.execute(select(func.max(Chunk.reference_count))).scalar_one() == 1  # nothing shared across users
        owners = db.execute(select(func.count(func.distinct(Chunk.owner_id)))).scalar_one()
        assert owners == 2
    assert len(store.objects) == 2 * len(split_bytes(data, ChunkerParams(1024, 16384, 12)))


def test_repeated_content_inside_one_file_counts_each_reference(small_app_store):
    app, store = small_app_store
    client = app.test_client()
    register_and_login(client)
    block = random_bytes(40_000, seed=14)
    upload(client, block + block + block)  # identical content three times
    with app.app_context():
        db = get_session()
        refs = db.execute(select(func.count(FileChunk.id))).scalar_one()
        total_count = db.execute(select(func.sum(Chunk.reference_count))).scalar_one()
        assert refs == total_count  # every occurrence has exactly one reference
        assert db.execute(select(func.count(Chunk.id))).scalar_one() < refs  # something was deduplicated
