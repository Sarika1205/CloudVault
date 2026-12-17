"""File pages: dashboard, upload, download, delete. All of them require login."""

from __future__ import annotations

from urllib.parse import quote

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, stream_with_context, url_for
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from app.models import File, get_session
from app.services import crypto, stats
from app.services.download import stream_file
from app.services.storage import StorageError
from app.services.upload import delete_file, store_file

bp = Blueprint("main", __name__)


def _user_key() -> bytes:
    return crypto.derive_user_key(current_app.config["MASTER_KEY_BYTES"], current_user.enc_secret)


def _owned_file_or_404(file_id: int) -> File:
    """Return the file if it belongs to the current user; otherwise 404 (do not leak existence)."""
    file = get_session().get(File, file_id)
    if file is None or file.owner_id != current_user.id:
        abort(404)
    return file


@bp.route("/")
def index():
    """Send visitors to the dashboard (which redirects to login when needed)."""
    return redirect(url_for("main.dashboard"))


@bp.route("/dashboard")
@login_required
def dashboard():
    """List the user's files and storage/deduplication statistics."""
    db = get_session()
    return render_template(
        "dashboard.html",
        files=stats.list_files(db, current_user.id),
        stats=stats.get_stats(db, current_user.id),
        max_bytes=current_app.config["MAX_CONTENT_LENGTH"],
    )


@bp.route("/upload", methods=["POST"])
@login_required
def upload():
    """Receive a file (already spooled to a temp file by the request), chunk and store it."""
    uploaded = request.files.get("file")  # raises 413 first when the body exceeds MAX_CONTENT_LENGTH
    if uploaded is None or not uploaded.filename:
        flash("Choose a file to upload.", "danger")
        return redirect(url_for("main.dashboard"))
    stream = uploaded.stream
    size = stream.seek(0, 2)
    stream.seek(0)
    if size == 0:
        flash("Empty files are not accepted.", "danger")
        return redirect(url_for("main.dashboard"))
    original = uploaded.filename
    stored = secure_filename(original) or "file"
    try:
        store_file(
            get_session(),
            current_app.extensions["object_store"],
            current_user.id,
            _user_key(),
            original,
            stored,
            stream,
            size,
            current_app.config["CHUNKER_PARAMS"],
        )
    except StorageError:
        current_app.logger.exception("object storage failure during upload")
        flash("Storage backend error; nothing was saved. Please retry.", "danger")
        return redirect(url_for("main.dashboard"))
    flash(f"Uploaded {stored}.", "success")
    return redirect(url_for("main.dashboard"))


@bp.route("/files/<int:file_id>/download")
@login_required
def download(file_id: int):
    """Stream the file back, decrypting one chunk at a time."""
    file = _owned_file_or_404(file_id)
    chunks = stream_file(get_session(), current_app.extensions["object_store"], file, _user_key())
    headers = {
        "Content-Length": str(file.size),
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.original_name)}",
    }
    return Response(stream_with_context(chunks), mimetype="application/octet-stream", headers=headers)


@bp.route("/files/<int:file_id>/delete", methods=["POST"])
@login_required
def delete(file_id: int):
    """Delete a file the user owns and garbage-collect chunks nobody references."""
    file = _owned_file_or_404(file_id)
    name = file.original_name
    delete_file(get_session(), current_app.extensions["object_store"], file)
    flash(f"Deleted {name}.", "info")
    return redirect(url_for("main.dashboard"))
