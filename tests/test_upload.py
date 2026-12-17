"""Upload validation."""

from sqlalchemy import select

from app.models import File, get_session
from tests.conftest import SMALL, make_app, random_bytes, register_and_login, upload


def test_empty_file_is_rejected(small_app_store):
    app, store = small_app_store
    client = app.test_client()
    register_and_login(client)
    response = upload(client, b"", "empty.txt")
    assert response.status_code == 302
    assert b"Empty files are not accepted" in client.get("/dashboard").data
    with app.app_context():
        assert get_session().execute(select(File)).first() is None
    assert store.objects == {}


def test_oversized_request_returns_413(tmp_path):
    app, store = make_app(tmp_path, MAX_CONTENT_LENGTH=2000, **SMALL)
    client = app.test_client()
    register_and_login(client)
    assert upload(client, b"x" * 5000).status_code == 413
    assert store.objects == {}


def test_filename_is_sanitised_but_original_kept(small_app_store):
    app, _ = small_app_store
    client = app.test_client()
    register_and_login(client)
    upload(client, b"hello world" * 100, "../../etc/my report?.txt")
    with app.app_context():
        file = get_session().execute(select(File)).scalar_one()
        assert file.stored_name == "etc_my_report.txt"
        assert file.original_name == "../../etc/my report?.txt"
        assert file.size == 1100


def test_failed_upload_leaves_no_rows_or_objects(small_app_store):
    app, store = small_app_store
    client = app.test_client()
    register_and_login(client)
    store.fail_after_puts = 2
    response = upload(client, random_bytes(100_000, seed=9))  # ~100 KB, many small chunks
    assert response.status_code == 302
    assert store.objects == {}  # objects created by the failed attempt were cleaned up
    with app.app_context():
        assert get_session().execute(select(File)).first() is None
