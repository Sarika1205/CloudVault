"""Operator jobs: trash retention, orphan reconciliation, key rotation, account purge."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import (
    Chunk, File, FileChunk, FileVersion, Folder, Link, Passage, User, utcnow,
)
from app.services import crypto
from app.services.storage import ObjectStore, StorageError, chunk_key, thumb_key
from app.services.upload import delete_files, lock_owner

log = logging.getLogger(__name__)


def purge_trash(db: Session, store: ObjectStore, older_than: datetime, owner_id: int | None = None) -> int:
    """Permanently delete trashed items older than the cut-off; returns the number of files."""
    files = select(File.owner_id, File.id).where(File.trashed_at < older_than)
    folders = select(Folder.id).where(Folder.trashed_at < older_than)
    if owner_id is not None:
        files, folders = files.where(File.owner_id == owner_id), folders.where(Folder.owner_id == owner_id)
    by_owner: dict[int, list[int]] = {}
    for owner, file_id in db.execute(files).all():
        by_owner.setdefault(owner, []).append(file_id)
    folder_ids = db.execute(folders).scalars().all()
    for owner, ids in by_owner.items():
        delete_files(db, store, owner, ids)
    # A folder row goes only when nothing lives below it any more (ON DELETE CASCADE would skip refcounts).
    remaining = list(folder_ids)
    while remaining:
        busy = set(db.execute(select(File.folder_id).where(File.folder_id.in_(remaining))).scalars())
        busy |= set(db.execute(select(Folder.parent_id).where(Folder.parent_id.in_(remaining))).scalars())
        free = [f for f in remaining if f not in busy]
        if not free:
            break
        db.execute(delete(Folder).where(Folder.id.in_(free)))
        remaining = [f for f in remaining if f in busy]
    db.commit()
    return sum(map(len, by_owner.values()))


def purge_user(db: Session, store: ObjectStore, user_id: int) -> None:
    user = db.get(User, user_id)
    if user is None:
        return
    ids = db.execute(select(File.id).where(File.owner_id == user_id)).scalars().all()
    delete_files(db, store, user_id, ids)
    db.execute(delete(Chunk).where(Chunk.owner_id == user_id, Chunk.reference_count <= 0))
    db.execute(delete(Folder).where(Folder.owner_id == user_id))
    db.execute(delete(User).where(User.id == user_id))
    db.commit()


def reconcile(db: Session, store: ObjectStore, fix: bool = False, grace: timedelta = timedelta(hours=2)) -> dict:
    """Compare metadata with object storage.

    ``orphans`` (objects nobody references, older than ``grace`` so running uploads are safe) can be
    removed with ``fix``. ``missing`` objects and ``bad_refcounts`` mean damage; wrong counts are repaired
    with ``fix``, missing objects need a restore from backup and are only reported.
    """
    expected = {chunk_key(o, c, v): c for o, c, v in db.execute(select(Chunk.owner_id, Chunk.id, Chunk.key_version))}
    expected_thumbs = {thumb_key(o, v) for o, v in db.execute(
        select(File.owner_id, FileVersion.id).join(FileVersion, FileVersion.file_id == File.id))}
    cutoff = utcnow() - grace
    seen, orphans, orphan_bytes = set(), [], 0
    for key, modified, size in store.list_objects():
        seen.add(key)
        if key not in expected and key not in expected_thumbs and (modified is None or modified < cutoff):
            orphans.append(key)
            orphan_bytes += size
    missing = [c for key, c in expected.items() if key not in seen]
    counts = dict(db.execute(select(FileChunk.chunk_id, func.count()).group_by(FileChunk.chunk_id)).all())
    bad = [(c, n, counts.get(c, 0)) for c, n in db.execute(select(Chunk.id, Chunk.reference_count))
           if n != counts.get(c, 0)]
    removed = 0
    if fix:
        for key in orphans:
            try:
                store.remove(key)
                removed += 1
            except StorageError:
                log.warning("could not remove orphan %s", key)
        for chunk_id, _, _ in bad:
            owner = db.execute(select(Chunk.owner_id).where(Chunk.id == chunk_id)).scalar_one_or_none()
            if owner is None:
                continue
            lock_owner(db, owner)  # recount under the lock: an upload may have changed it meanwhile
            actual = db.execute(select(func.count()).select_from(FileChunk).where(FileChunk.chunk_id == chunk_id)).scalar_one()
            chunk = db.get(Chunk, chunk_id, populate_existing=True)
            if chunk is not None and actual:
                chunk.reference_count = actual
            elif chunk is not None:
                key = chunk_key(chunk.owner_id, chunk.id, chunk.key_version)
                db.delete(chunk)
                db.commit()
                store.remove(key)
            db.commit()
    return {"objects": len(seen), "chunks": len(expected), "orphans": len(orphans), "orphan_bytes": orphan_bytes,
            "orphans_removed": removed, "missing": len(missing), "missing_chunk_ids": missing[:50], "bad_refcounts": len(bad)}


def rotate_keys(db: Session, store: ObjectStore, keyring: crypto.KeyRing) -> dict:
    """Re-encrypt everything that still uses an older master key. Safe to interrupt and run again."""
    done = {"chunks": 0, "passages": 0, "thumbs": 0, "links": 0, "totp": 0}
    for user in db.execute(select(User)).scalars().all():
        secret = user.enc_secret
        current = keyring.user_key(secret)
        while True:
            lock_owner(db, user.id)
            chunk = db.execute(
                select(Chunk).where(Chunk.owner_id == user.id, Chunk.key_version != keyring.current).limit(1)
            ).scalar_one_or_none()
            if chunk is None:
                db.rollback()
                break
            old_key = chunk_key(user.id, chunk.id, chunk.key_version)
            aad = crypto.chunk_aad(user.id, chunk.hash)
            plain = crypto.decrypt_chunk(keyring.user_key(secret, chunk.key_version), store.get(old_key), aad)
            store.put(chunk_key(user.id, chunk.id, keyring.current), crypto.encrypt_chunk(current, plain, aad))
            chunk.key_version = keyring.current
            db.commit()  # row now points at the new object; a crash before this leaves only an orphan
            store.remove(old_key)
            done["chunks"] += 1

        def renew(blob: bytes, context: str) -> bytes:
            return keyring.seal(secret, keyring.unseal(secret, blob, context), context)

        for passage in db.execute(select(Passage).where(Passage.owner_id == user.id)).scalars():
            if passage.sealed[0] != keyring.current:
                passage.sealed = renew(passage.sealed, f"passage:{passage.file_id}")
                done["passages"] += 1
        for link in db.execute(select(Link).where(Link.owner_id == user.id)).scalars():
            if link.token_sealed[0] != keyring.current:
                link.token_sealed = renew(link.token_sealed, "link")
                done["links"] += 1
        if user.totp_sealed and user.totp_sealed[0] != keyring.current:
            user.totp_sealed = renew(user.totp_sealed, "totp")
            done["totp"] += 1
        for version_id in db.execute(
            select(File.version_id).where(File.owner_id == user.id, File.has_thumb.is_(True))).scalars():
            key = thumb_key(user.id, version_id)
            blob = store.get(key)
            if blob[0] != keyring.current:
                store.put(key, renew(blob, f"thumb:{version_id}"))
                done["thumbs"] += 1
        db.commit()
    return done
