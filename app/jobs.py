"""Background work: a PostgreSQL-backed queue and the worker thread that drains it.

A database queue needs no Redis (nothing extra to pay for), survives restarts and is transactional:
a job exists exactly when the change that caused it was committed. ``SKIP LOCKED`` lets several
workers share it. The worker sleeps on an event, so an idle server does not poll the database.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import threading
import time
from datetime import timedelta

from flask import Flask, current_app
from sqlalchemy import delete, func, or_, select, update

from app.access import audience
from app.models import (
    Activity, AuthSession, AuthToken, File, FileVersion, Job, MediaPrint, Passage, Upload, UsageDay, User, get_session,
    utcnow,
)
from app.services import drive, duplicates, external, maintenance, media, textindex
from app.services.download import copy_version_to, stream_version
from app.services.similarity import ALGO_VERSION
from app.services.storage import StorageError, thumb_key
from app.services.upload import QuotaExceeded, stored_bytes

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 4
_wake = threading.Event()


def enqueue(kind: str, user_id: int | None = None, delay: int = 0, unique: bool = False, **payload) -> None:
    """Add a job to the current transaction. Call :func:`wake` after the commit."""
    db = get_session()
    if unique:
        same = select(Job.id).where(Job.kind == kind, Job.user_id == user_id, Job.status == "queued")
        if db.execute(same).first():
            return
    db.add(Job(kind=kind, user_id=user_id, payload=payload, run_after=utcnow() + timedelta(seconds=delay)))


def wake() -> None:
    _wake.set()


# --- handlers ---------------------------------------------------------------------------------

def _events():
    return current_app.extensions["events"]


def ingest(payload: dict) -> None:
    """Seal an uploaded file: malware check, chunk, encrypt, store, then queue its analysis."""
    db, config = get_session(), current_app.config
    upload = db.get(Upload, payload["upload"])
    if upload is None or upload.status != "sealing":
        return  # finished earlier: jobs may run twice
    listeners = audience(db, upload.owner_id, upload.folder_id) | {upload.user_id or 0}
    stream = None
    try:
        stream = drive.PartsStream(drive.upload_dir(upload.id), upload.size, upload.part_size)
        threat = external.scan_malware(config, stream)
        if threat:
            raise drive.Rejected(f"Blocked: malware detected ({threat}).")
        file = drive.seal_upload(db, upload, stream)
    except (QuotaExceeded, drive.Rejected) as exc:
        message = str(exc) or "Not enough storage left for this file."
        db.execute(update(Upload).where(Upload.id == payload["upload"]).values(status="failed", error=message[:300]))
        db.commit()
        drive.discard_parts(payload["upload"])
        _events().publish(listeners, "upload", id=payload["upload"], status="failed", error=message)
        return
    finally:
        if stream:
            stream.close()
    drive.discard_parts(upload.id)
    twin = db.execute(select(File).where(
        File.owner_id == file.owner_id, File.sha256 == file.sha256, File.id != file.id, File.trashed_at.is_(None),
        File.size > 0).limit(1)).scalar_one_or_none()
    _events().publish([upload.user_id], "upload", id=upload.id, status="done", file_id=file.id,
                      twin=twin.name if twin and upload.user_id == file.owner_id else None)
    _events().publish(listeners, "drive", folder_id=file.folder_id)


def analyse(payload: dict) -> None:
    """Thumbnail, fingerprint and text index for the current version of one file."""
    db, config = get_session(), current_app.config
    store, keyring = current_app.extensions["object_store"], current_app.extensions["keyring"]
    file = db.get(File, payload["file"])
    if file is None or file.version_id != payload["version"]:
        return
    owner = db.get(User, file.owner_id)
    version_id = file.version_id
    db.execute(delete(MediaPrint).where(MediaPrint.file_id == file.id))
    db.execute(delete(Passage).where(Passage.file_id == file.id))
    status, thumb = "ready", False
    wants_media = file.kind in ("image", "video") and file.mime != "image/svg+xml"
    wants_text = owner.settings.get("index_text", True) and file.kind in ("document", "code")
    if (wants_media or wants_text) and 0 < file.size <= config["MEDIA_MAX_BYTES"]:
        with tempfile.NamedTemporaryFile(dir=config["UPLOAD_TEMP_DIR"], delete=False) as temp:
            copy_version_to(db, store, keyring, owner, version_id, temp)
        try:
            if wants_media:
                print_ = MediaPrint(file_id=file.id, owner_id=owner.id, version_id=version_id, media=file.kind,
                                    algo=ALGO_VERSION)
                try:
                    if file.kind == "image":
                        info = media.analyse_image(temp.name, config["MEDIA_MAX_PIXELS"])
                    else:
                        info = media.analyse_video(temp.name, config["VIDEO_MAX_SECONDS"], config["VIDEO_FRAMES"],
                                                   config["MEDIA_MAX_PIXELS"])
                    for name in ("width", "height", "duration", "sharpness", "taken_at", "camera"):
                        setattr(print_, name, getattr(info, name))
                    if owner.settings.get("scan_media", True):
                        print_.data = info.signature
                    if info.thumb:
                        store.put(thumb_key(owner.id, version_id),
                                  keyring.seal(owner.enc_secret, info.thumb, f"thumb:{version_id}"))
                        thumb = True
                except media.MediaRejected as exc:
                    print_.status, print_.error, status = "failed", str(exc)[:300], "failed"
                db.add(print_)
            else:
                try:
                    sections = textindex.extract(temp.name, file.mime)
                except Exception as exc:  # parsers raise many types for malformed documents
                    log.info("text extraction failed for file %s: %s", file.id, type(exc).__name__)
                    sections, status = [], "failed"
                if sections:
                    textindex.index_file(db, keyring, owner, file, sections)
                    file.category = textindex.categorise(" ".join(s.text for s in sections[:20]), file.name)
        finally:
            os.unlink(temp.name)
    # Only touch the row if the same version is still current (a newer upload may have won meanwhile).
    db.flush()
    db.execute(update(File).where(File.id == file.id, File.version_id == version_id)
               .values(analysis=status, has_thumb=thumb))
    enqueue("scan", owner.id, delay=2, unique=True)
    db.commit()
    _events().publish(audience(db, owner.id, file.folder_id, file.id), "drive", folder_id=file.folder_id, file_id=file.id)


def adopt(payload: dict) -> None:
    """Files from the original app have no recorded hash or type: compute both from the stored bytes."""
    db, ext = get_session(), current_app.extensions
    file = db.get(File, payload["file"])
    if file is None or file.sha256:
        return
    owner, version = db.get(User, file.owner_id), db.get(FileVersion, file.version_id)
    digest, head = hashlib.sha256(), b""
    for block in stream_version(db, ext["object_store"], ext["keyring"], owner, version.id):
        head = head or block[:8192]
        digest.update(block)
    file.mime, file.kind = version.mime, version.kind = media.sniff(head, file.name)
    file.sha256 = version.sha256 = digest.hexdigest()
    enqueue("analyse", owner.id, file=file.id, version=version.id)
    db.commit()


def scan(payload: dict) -> None:
    db = get_session()
    owner = db.get(User, payload["user"])
    if owner is None:
        return
    for file, in db.execute(  # fingerprints from an older algorithm version are recomputed
        select(File).join(MediaPrint, MediaPrint.file_id == File.id)
        .where(File.owner_id == owner.id, File.trashed_at.is_(None), MediaPrint.algo != ALGO_VERSION)
    ).all():
        enqueue("analyse", owner.id, file=file.id, version=file.version_id)
    count = duplicates.rescan(db, owner)
    snapshot_usage(owner.id)
    db.commit()
    _events().publish([owner.id], "duplicates", groups=count)


def mail(payload: dict) -> None:
    external.send_mail(current_app.config, payload["to"], payload["subject"], payload["text"])


def purge_user(payload: dict) -> None:
    """Finish an account deletion: release all chunks and objects, then the account itself."""
    maintenance.purge_user(get_session(), current_app.extensions["object_store"], payload["user"])


def snapshot_usage(user_id: int) -> None:
    db = get_session()
    logical = int(db.execute(select(func.coalesce(func.sum(FileVersion.size), 0))
                             .join(File, File.id == FileVersion.file_id).where(File.owner_id == user_id)).scalar_one())
    today = utcnow().date()
    row = db.execute(select(UsageDay).where(UsageDay.user_id == user_id, UsageDay.day == today)).scalar_one_or_none()
    if row is None:
        row = UsageDay(user_id=user_id, day=today)
        db.add(row)
    row.logical, row.stored = logical, stored_bytes(db, user_id)


def housekeeping(_payload: dict) -> None:
    """Hourly: empty old trash, drop stale uploads/tokens/jobs, queue periodic duplicate scans."""
    db, config = get_session(), current_app.config
    store, now = current_app.extensions["object_store"], utcnow()
    maintenance.purge_trash(db, store, now - timedelta(days=config["TRASH_DAYS"]))
    stale = db.execute(select(Upload.id).where(Upload.created_at < now - timedelta(days=1))).scalars().all()
    for upload_id in stale:
        drive.discard_parts(upload_id)
    db.execute(delete(Upload).where(Upload.id.in_(stale)))
    db.execute(delete(AuthSession).where(AuthSession.expires_at < now))
    db.execute(delete(AuthToken).where(AuthToken.expires_at < now))
    db.execute(delete(Job).where(Job.status == "done", Job.finished_at < now - timedelta(days=2)))
    db.execute(delete(Activity).where(Activity.created_at < now - timedelta(days=365)))
    waiting = {p["file"] for p in db.execute(select(Job.payload).where(Job.kind == "adopt", Job.status == "queued")).scalars()}
    for file_id, owner_id in db.execute(select(File.id, File.owner_id).where(File.sha256 == "", File.size > 0)).all():
        if file_id not in waiting:
            enqueue("adopt", owner_id, file=file_id)
    fresh = now - timedelta(hours=config["SCAN_INTERVAL_HOURS"])
    recent = select(Job.user_id).where(Job.kind == "scan", Job.created_at > fresh, Job.user_id.is_not(None))
    for user_id in db.execute(select(File.owner_id).where(File.owner_id.not_in(recent)).distinct()).scalars():
        enqueue("scan", user_id, unique=True, user=user_id)
    db.commit()


HANDLERS = {"ingest": ingest, "analyse": analyse, "adopt": adopt, "scan": scan, "mail": mail, "purge_user": purge_user,
            "housekeeping": housekeeping}


# --- worker -----------------------------------------------------------------------------------

def run_one() -> bool:
    """Claim and run the next due job. Returns ``False`` when nothing is due."""
    db = get_session()
    job = db.execute(
        select(Job).where(Job.status == "queued", Job.run_after <= utcnow()).order_by(Job.run_after, Job.id).limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if job is None:
        db.rollback()
        return False
    job.status, job.attempts = "running", job.attempts + 1
    job_id, kind, payload, attempts = job.id, job.kind, dict(job.payload), job.attempts
    if kind == "scan":
        payload.setdefault("user", job.user_id)
    db.commit()
    started = time.monotonic()
    values: dict = {"status": "done", "error": None, "finished_at": utcnow()}
    try:
        HANDLERS[kind](payload)
    except Exception as exc:
        db.rollback()
        # OS and database messages can contain paths or row data: keep the type, log the details.
        values = {"error": f"{type(exc).__name__}: {exc}"[:500] if isinstance(exc, (external.ExternalError, StorageError))
                  else type(exc).__name__}
        if attempts >= MAX_ATTEMPTS:
            values.update(status="failed", finished_at=utcnow())
            _give_up(kind, payload)
        else:
            values.update(status="queued", run_after=utcnow() + timedelta(seconds=5 * 4 ** (attempts - 1)))
        log.exception("job %s (%s) failed, attempt %s", job_id, kind, attempts)
    db.execute(update(Job).where(Job.id == job_id).values(**values))
    db.commit()
    log.info("job kind=%s id=%s status=%s seconds=%.2f", kind, job_id, values["status"], time.monotonic() - started)
    return True


def _give_up(kind: str, payload: dict) -> None:
    db = get_session()
    if kind == "ingest":
        upload = db.get(Upload, payload["upload"])
        if upload and upload.status == "sealing":
            upload.status, upload.error = "failed", "Storage is unavailable right now. Please upload again."
            db.commit()
            drive.discard_parts(upload.id)
            _events().publish([upload.user_id], "upload", id=upload.id, status="failed", error=upload.error)
    elif kind == "analyse":
        db.execute(update(File).where(File.id == payload["file"]).values(analysis="failed"))
        db.commit()


def run_due(limit: int = 1000) -> int:
    """Run everything that is due now (used by tests and ``flask work --once``)."""
    count = 0
    while count < limit and run_one():
        count += 1
    return count


def recover() -> None:
    """After a restart: requeue jobs that died mid-way, fail uploads whose parts are gone."""
    db = get_session()
    db.execute(update(Job).where(Job.status == "running").values(status="queued", run_after=utcnow()))
    for upload in db.execute(select(Upload).where(or_(Upload.status == "open", Upload.status == "sealing"))).scalars():
        if not os.path.isdir(drive.upload_dir(upload.id)):
            upload.status, upload.error = "failed", "The server restarted before this upload finished. Please retry."
    if not db.execute(select(Job.id).where(Job.kind == "housekeeping", Job.status == "queued")).first():
        db.add(Job(kind="housekeeping", payload={}))
    db.commit()


def worker_loop(app: Flask, stop: threading.Event) -> None:
    next_housekeeping = time.monotonic() + 3600
    while not stop.is_set():
        wait = 300.0
        try:
            with app.app_context():
                _wake.clear()
                if time.monotonic() > next_housekeeping:
                    next_housekeeping = time.monotonic() + 3600
                    enqueue("housekeeping", unique=True)
                    get_session().commit()
                while not stop.is_set() and run_one():
                    pass
                due = get_session().execute(
                    select(func.min(Job.run_after)).where(Job.status == "queued")).scalar_one_or_none()
                if due is not None:
                    wait = min(max((due - utcnow()).total_seconds(), 0.05), 300)
        except Exception:
            log.exception("worker loop error")
            wait = 5
        _wake.wait(wait)


def start_worker(app: Flask) -> None:
    stop = threading.Event()
    with app.app_context():
        recover()
    thread = threading.Thread(target=worker_loop, args=(app, stop), name="cloudvault-worker", daemon=True)
    thread.start()
    app.extensions["worker"] = (thread, stop)


def clean_temp(app: Flask) -> None:
    """Remove temp files of a previous process (parts of live uploads stay)."""
    root = app.config["UPLOAD_TEMP_DIR"]
    os.makedirs(root, exist_ok=True)
    for entry in os.scandir(root):
        if entry.is_file() and entry.name.startswith("tmp"):
            os.unlink(entry.path)
        elif entry.is_dir() and time.time() - entry.stat().st_mtime > 86400:
            shutil.rmtree(entry.path, ignore_errors=True)
