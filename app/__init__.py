"""Application factory for CloudVault (evolved from smart-cloud-storage)."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from typing import Any

import click
from flask import Flask, g, jsonify, request, send_from_directory
from sqlalchemy import select
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash

from app import models, security
from app.config import load_settings
from app.events import Broker
from app.services import crypto
from app.services.chunking import ChunkerParams
from app.services.storage import MinioStore, ObjectStore


class JsonFormatter(logging.Formatter):
    """One JSON object per line: easy to search in any hosting log viewer."""

    def format(self, record: logging.LogRecord) -> str:
        out = {"time": self.formatTime(record), "level": record.levelname, "logger": record.name, "message": record.getMessage()}
        if record.exc_info:
            out["error"] = self.formatException(record.exc_info)
        return json.dumps(out)


def create_app(overrides: dict[str, Any] | None = None, store: ObjectStore | None = None) -> Flask:
    """Build the Flask app. ``store`` lets tests inject a fake object store."""
    app = Flask(__name__, static_folder=None)
    app.config.update(load_settings(overrides))
    config = app.config
    config.update(SESSION_COOKIE_NAME="cv_links", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=config["COOKIE_SECURE"],
                  # JSON bodies are small; upload parts are the largest legitimate request.
                  MAX_CONTENT_LENGTH=config["UPLOAD_PART_BYTES"] + 1024)
    config["CHUNKER_PARAMS"] = ChunkerParams(
        min_size=config["CHUNK_MIN_SIZE"], max_size=config["CHUNK_MAX_SIZE"], boundary_bits=config["CHUNK_BOUNDARY_BITS"])
    if not app.testing:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    if config["SENTRY_DSN"]:
        import sentry_sdk  # optional dependency, installed only when wanted

        sentry_sdk.init(dsn=config["SENTRY_DSN"], send_default_pii=False)

    models.init_db(app, create_tables=config["AUTO_CREATE_TABLES"])
    app.extensions.update(
        object_store=store or MinioStore(config["MINIO_ENDPOINT"], config["MINIO_ACCESS_KEY"], config["MINIO_SECRET_KEY"],
                                         config["MINIO_BUCKET"], config["MINIO_SECURE"], config["MINIO_REGION"]),
        keyring=crypto.KeyRing.from_settings(config["MASTER_KEY"], config["MASTER_KEY_VERSION"], config["MASTER_KEY_PREVIOUS"]),
        events=Broker(), limiter=security.RateLimiter(),
    )
    os.makedirs(config["UPLOAD_TEMP_DIR"], exist_ok=True)

    from app.api import admin, auth, drive, intelligence, sharing

    for module in (auth, drive, sharing, intelligence, admin):
        app.register_blueprint(module.bp)
    _register_hooks(app)
    _register_frontend(app)
    _register_commands(app)
    return app


def _register_hooks(app: Flask) -> None:
    @app.before_request
    def before():
        g.started, g.request_id = time.perf_counter(), uuid.uuid4().hex[:12]
        g.user = g.session = None
        if request.path.startswith("/api/"):
            security.check_origin()
            security.load_user()

    @app.after_request
    def after(response):
        headers = response.headers
        headers["X-Request-Id"] = getattr(g, "request_id", "-")
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("Referrer-Policy", "same-origin")
        headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        # Razorpay's checkout is the only third party, and only where payments are configured.
        pay = " https://checkout.razorpay.com https://api.razorpay.com" if app.config["RAZORPAY_KEY_ID"] else ""
        headers.setdefault("Content-Security-Policy", (
            f"default-src 'self'; script-src 'self'{pay}; frame-src 'self'{pay}; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; object-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'self'"))
        if app.config["COOKIE_SECURE"]:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.path.startswith("/api/"):
            headers.setdefault("Cache-Control", "no-store")
            if not app.testing:
                # Log the route pattern, not the URL: link tokens and search words must not reach the logs.
                app.logger.info("request %s %s %s %sms id=%s", request.method, request.url_rule, response.status_code,
                                round((time.perf_counter() - g.started) * 1000), g.request_id)
        return response

    @app.errorhandler(security.ApiError)
    def api_error(exc: security.ApiError):
        models.get_session().rollback()
        return exc.response()

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        message = {404: "Not found.", 405: "Method not allowed.", 413: "That request is too large."}.get(exc.code or 500, exc.name)
        return jsonify(error={"code": f"http_{exc.code}", "message": message}), exc.code or 500

    @app.errorhandler(Exception)
    def crash(exc: Exception):
        models.get_session().rollback()
        app.logger.exception("unhandled error id=%s", getattr(g, "request_id", "-"))
        if app.testing:
            raise exc
        return jsonify(error={"code": "internal", "message": f"Something went wrong on our side. Reference: {g.request_id}"}), 500


def _register_frontend(app: Flask) -> None:
    """Serve the built web app too, so the backend works on its own (Docker, or the plain Render URL)."""
    dist = app.config["WEB_DIST"]

    @app.get("/")
    @app.get("/<path:path>")
    def web(path: str = ""):
        if path.startswith("api/"):
            return jsonify(error={"code": "http_404", "message": "Not found."}), 404
        if path and os.path.isfile(os.path.join(dist, path)):
            response = send_from_directory(dist, path)
            if path.startswith("assets/"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response
        if not os.path.isfile(os.path.join(dist, "index.html")):
            return jsonify(name=app.config["BRAND_NAME"], api="/api", web="not built"), 200 if not path else 404
        return send_from_directory(dist, "index.html", max_age=0)


def ensure_admin(app: Flask) -> None:
    """Create the administrator from ADMIN_EMAIL / ADMIN_PASSWORD on first start."""
    email, password = app.config["ADMIN_EMAIL"], app.config["ADMIN_PASSWORD"]
    if not email or not password:
        return
    with app.app_context():
        db = models.get_session()
        if db.execute(select(models.User.id).where(models.User.is_admin.is_(True))).first():
            return
        user = db.execute(select(models.User).where(models.User.email == email)).scalar_one_or_none()
        if user is None:
            user = models.User(username="admin", email=email, display_name="Administrator", enc_secret=crypto.generate_user_secret())
            db.add(user)
        # Whoever holds the server settings is the administrator: take over a squatted address.
        user.password_hash, user.is_admin, user.email_verified = generate_password_hash(password), True, True
        db.commit()
        app.logger.info("administrator account is ready")


def _register_commands(app: Flask) -> None:
    from app import jobs
    from app.services import maintenance

    @app.cli.command("work")
    @click.option("--once", is_flag=True, help="Run everything that is due, then exit.")
    def work(once: bool):
        """Run background jobs in this process."""
        if once:
            click.echo(f"{jobs.run_due()} jobs")
        else:
            import threading

            jobs.recover()
            jobs.worker_loop(app, threading.Event())

    @app.cli.command("reconcile")
    @click.option("--fix", is_flag=True)
    def reconcile(fix: bool):
        """Compare metadata with object storage."""
        click.echo(json.dumps(maintenance.reconcile(models.get_session(), app.extensions["object_store"], fix), indent=2))

    @app.cli.command("rotate-keys")
    def rotate_keys():
        """Re-encrypt everything with the current MASTER_KEY version."""
        click.echo(json.dumps(maintenance.rotate_keys(models.get_session(), app.extensions["object_store"], app.extensions["keyring"])))

    @app.cli.command("make-admin")
    @click.argument("username")
    def make_admin(username: str):
        """Give an existing account administrator rights."""
        db = models.get_session()
        user = db.execute(select(models.User).where(models.User.username == username)).scalar_one_or_none()
        if user is None:
            raise click.ClickException("no such user")
        user.is_admin = True
        db.commit()
        click.echo("ok")


def create_server() -> Flask:
    """Entry point for gunicorn: the app plus its background worker."""
    from app import jobs

    app = create_app()
    jobs.clean_temp(app)
    ensure_admin(app)
    if app.config["RUN_WORKER"]:
        jobs.start_worker(app)
    return app
