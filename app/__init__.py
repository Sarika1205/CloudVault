"""Application factory for smart-cloud-storage."""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import tempfile
from typing import Any, IO

from dotenv import load_dotenv
from flask import Flask, Request, abort, render_template, request, session
from flask_login import LoginManager
from werkzeug.exceptions import RequestEntityTooLarge

from app import models
from app.services import crypto
from app.services.chunking import ChunkerParams
from app.services.storage import MinioStore, ObjectStore

GIB = 1024**3
_REQUIRED = ("SECRET_KEY", "MASTER_KEY", "DATABASE_URL")


class UploadRequest(Request):
    """Request that spools uploaded files into UPLOAD_TEMP_DIR (a real on-disk temp file)."""

    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None) -> IO[bytes]:
        from flask import current_app

        directory = current_app.config["UPLOAD_TEMP_DIR"]
        os.makedirs(directory, exist_ok=True)
        return tempfile.TemporaryFile(dir=directory)  # deleted automatically when closed


def load_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read settings from the environment (``.env`` is loaded first); ``overrides`` win."""
    load_dotenv()
    env = os.environ
    settings: dict[str, Any] = {
        "SECRET_KEY": env.get("SECRET_KEY"),
        "MASTER_KEY": env.get("MASTER_KEY"),
        "DATABASE_URL": env.get("DATABASE_URL"),
        "MINIO_ENDPOINT": env.get("MINIO_ENDPOINT", "localhost:9000"),
        "MINIO_ACCESS_KEY": env.get("MINIO_ACCESS_KEY", ""),
        "MINIO_SECRET_KEY": env.get("MINIO_SECRET_KEY", ""),
        "MINIO_BUCKET": env.get("MINIO_BUCKET", "storage-chunks"),
        "MINIO_SECURE": env.get("MINIO_SECURE", "false").lower() == "true",
        "MAX_CONTENT_LENGTH": int(env.get("MAX_UPLOAD_BYTES", GIB)),
        "UPLOAD_TEMP_DIR": env.get("UPLOAD_TEMP_DIR", os.path.join(tempfile.gettempdir(), "scs-upload")),
        "CHUNK_MIN_SIZE": int(env.get("CHUNK_MIN_SIZE", 256 * 1024)),
        "CHUNK_MAX_SIZE": int(env.get("CHUNK_MAX_SIZE", 10 * 1024 * 1024)),
        "CHUNK_BOUNDARY_BITS": int(env.get("CHUNK_BOUNDARY_BITS", 20)),
        "AUTO_CREATE_TABLES": env.get("AUTO_CREATE_TABLES", "true").lower() == "true",
        "CSRF_ENABLED": True,
    }
    settings.update(overrides or {})
    missing = [name for name in _REQUIRED if not settings.get(name)]
    if missing:
        raise RuntimeError(f"Missing required settings: {', '.join(missing)}. Copy .env.example to .env and fill it in.")
    return settings


def create_app(overrides: dict[str, Any] | None = None, store: ObjectStore | None = None) -> Flask:
    """Build the Flask app. ``store`` lets tests inject a fake object store."""
    app = Flask(__name__)
    app.request_class = UploadRequest
    app.config.update(load_settings(overrides))
    app.config["MASTER_KEY_BYTES"] = crypto.load_master_key(app.config["MASTER_KEY"])
    app.config["CHUNKER_PARAMS"] = ChunkerParams(
        min_size=app.config["CHUNK_MIN_SIZE"],
        max_size=app.config["CHUNK_MAX_SIZE"],
        boundary_bits=app.config["CHUNK_BOUNDARY_BITS"],
    )
    logging.basicConfig(level=logging.INFO)

    models.init_db(app, create_tables=app.config["AUTO_CREATE_TABLES"])
    app.extensions["object_store"] = store or MinioStore(
        app.config["MINIO_ENDPOINT"],
        app.config["MINIO_ACCESS_KEY"],
        app.config["MINIO_SECRET_KEY"],
        app.config["MINIO_BUCKET"],
        app.config["MINIO_SECURE"],
    )

    login_manager = LoginManager()
    login_manager.login_view = "auth.login"
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str):
        return models.get_session().get(models.User, int(user_id))

    # --- minimal CSRF protection (token in the session, checked on every POST) ---
    def csrf_token() -> str:
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_urlsafe(32)
        return session["_csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def check_csrf() -> None:
        if request.method == "POST" and app.config["CSRF_ENABLED"]:
            sent = request.form.get("csrf_token", "")
            expected = session.get("_csrf", "")
            if not expected or not hmac.compare_digest(sent, expected):
                abort(400, "Invalid or missing CSRF token")

    @app.template_filter("filesize")
    def filesize(num: int) -> str:
        value = float(num)
        for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
            if value < 1024 or unit == "TiB":
                return f"{int(value)} {unit}" if unit == "B" else f"{value:.2f} {unit}"
            value /= 1024
        return f"{num} B"

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_exc):
        limit = app.config["MAX_CONTENT_LENGTH"]
        return render_template("error.html", code=413, message=f"Upload too large (limit {limit} bytes)."), 413

    from app import auth, routes

    app.register_blueprint(auth.bp)
    app.register_blueprint(routes.bp)
    return app
