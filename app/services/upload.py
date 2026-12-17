"""Write path: store file versions as deduplicated, encrypted chunks, and release them again.

Storing runs inside ONE database transaction:

1. take the owner's storage lock (see :func:`lock_owner`);
2. insert the ``files`` / ``file_versions`` rows;
3. for every chunk, atomically upsert the ``chunks`` row
   (``INSERT ... ON CONFLICT DO UPDATE SET reference_count = reference_count + 1 RETURNING``);
4. only if the row was newly created, encrypt the bytes and PUT them to object storage;
5. insert the ``file_chunks`` rows, check the quota, COMMIT at the very end.

If anything fails the transaction rolls back (no counts leak) and objects that this
attempt created are removed on a best-effort basis. A crash between PUT and COMMIT
leaves at worst an orphan object, never a file that points to a missing object.
"""

from __future__ import annotations

import hashlib
import logging
from typing import BinaryIO, Callable, Iterable

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models import Chunk, File, FileChunk, FileVersion, User, utcnow
from app.services import crypto
from app.services.chunking import ChunkerParams, iter_chunks
from app.services.storage import ObjectStore, StorageError, chunk_key, thumb_key

log = logging.getLogger(__name__)
_LOCK_CLASS = 0x43560001  # namespace for pg_advisory_xact_lock


class QuotaExceeded(Exception):
    """The new unique chunks do not fit into the owner's quota."""


def lock_owner(session: Session, owner_id: int) -> None:
    """Serialise chunk reference changes of one owner until the transaction ends.

    Two transactions that touch the same chunks in a different order would otherwise deadlock on the
    ``chunks`` rows. An advisory lock is used instead of a row lock on ``users`` so that unrelated
    writes (activity rows, settings) are never blocked by a long upload.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:c, :o)"), {"c": _LOCK_CLASS, "o": owner_id})


def upsert_chunk(session: Session, owner_id: int, digest: str, size: int, key_version: int = 1) -> tuple[int, bool]:
    """Atomically create the chunk row or bump its reference count.

    Returns ``(chunk_id, created)``. A freshly inserted row has ``reference_count == 1``;
    an existing row is incremented to at least 2, so ``created`` is simply ``count == 1``.
    """
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    table = Chunk.__table__
    stmt = (
        insert(table)
        .values(owner_id=owner_id, hash=digest, size=size, reference_count=1, key_version=key_version,
                created_at=utcnow())
        .on_conflict_do_update(
            index_elements=["owner_id", "hash"],
            set_={"reference_count": table.c.reference_count + 1},
        )
        .returning(table.c.id, table.c.reference_count)
    )
    chunk_id, count = session.execute(stmt).one()
    return chunk_id, count == 1


def stored_bytes(session: Session, owner_id: int) -> int:
    """Physical usage: total size of the owner's unique chunks."""
    return int(session.execute(select(func.coalesce(func.sum(Chunk.size), 0)).where(Chunk.owner_id == owner_id)).scalar_one())


def add_version(session: Session, file: File, size: int, sha256: str, mime: str, kind: str, by: int | None) -> FileVersion:
    """Append a version row and make it current (the caller links the chunks)."""
    number = session.execute(
        select(func.coalesce(func.max(FileVersion.number), 0)).where(FileVersion.file_id == file.id)
    ).scalar_one() + 1
    version = FileVersion(file_id=file.id, number=number, size=size, sha256=sha256, mime=mime, kind=kind, created_by=by)
    session.add(version)
    session.flush()
    file.version_id = version.id
    file.size, file.sha256, file.mime, file.kind = size, sha256, mime, kind
    file.modified_at = utcnow()
    file.has_thumb, file.analysis = False, "pending"
    return version


def store_file(
    session: Session,
    store: ObjectStore,
    keyring: crypto.KeyRing,
    owner: User,
    name: str,
    stream: BinaryIO,
    size: int,
    params: ChunkerParams | None = None,
    *,
    mime: str = "application/octet-stream",
    kind: str = "other",
    folder_id: int | None = None,
    created_by: int | None = None,
    target: File | None = None,
    quota: int | None = None,
    finalize: Callable[[File], None] | None = None,
) -> File:
    """Chunk, deduplicate, encrypt and store ``stream``; return the committed :class:`File`.

    With ``target`` the bytes become a new version of that file instead of a new file.
    ``finalize`` runs just before the commit, so callers can make follow-up rows part of the same transaction.
    """
    new_keys: list[str] = []
    user_key = keyring.user_key(owner.enc_secret)
    owner_id = owner.id
    try:
        lock_owner(session, owner_id)
        file = target
        if file is None:
            file = File(owner_id=owner_id, created_by=created_by, folder_id=folder_id, name=name, size=size)
            session.add(file)
            session.flush()  # assigns file.id
        version = add_version(session, file, size, "", mime, kind, created_by)
        total, added, whole = 0, 0, hashlib.sha256()
        for order, chunk in enumerate(iter_chunks(stream, params)):
            chunk_id, created = upsert_chunk(session, owner_id, chunk.digest, chunk.size, keyring.current)
            if created:
                added += chunk.size
                if quota is not None and stored_bytes(session, owner_id) > quota:
                    raise QuotaExceeded
                blob = crypto.encrypt_chunk(user_key, chunk.data, crypto.chunk_aad(owner_id, chunk.digest))
                key = chunk_key(owner_id, chunk_id, keyring.current)
                new_keys.append(key)  # before the PUT: a timed-out PUT may still have landed
                store.put(key, blob)
            session.add(FileChunk(version_id=version.id, chunk_id=chunk_id, chunk_order=order))
            whole.update(chunk.data)
            total += chunk.size
        if total != size:
            raise ValueError(f"read {total} bytes but expected {size}")
        version.sha256 = file.sha256 = whole.hexdigest()
        if finalize:
            finalize(file)
        session.commit()
        return file
    except BaseException:
        session.rollback()
        remove_objects(store, new_keys)
        raise


def link_chunks(session: Session, source_version: int, target_version: int) -> None:
    """Make ``target_version`` reference the same chunks as ``source_version`` (no bytes are copied)."""
    rows = session.execute(
        select(FileChunk.chunk_id, FileChunk.chunk_order).where(FileChunk.version_id == source_version)
    ).all()
    counts: dict[int, int] = {}
    for chunk_id, order in rows:
        counts[chunk_id] = counts.get(chunk_id, 0) + 1
        session.add(FileChunk(version_id=target_version, chunk_id=chunk_id, chunk_order=order))
    for chunk_id in sorted(counts):
        session.execute(
            update(Chunk).where(Chunk.id == chunk_id).values(reference_count=Chunk.reference_count + counts[chunk_id])
        )


def release_versions(session: Session, owner_id: int, version_ids: Iterable[int]) -> list[str]:
    """Drop versions and their references; return object keys to remove AFTER the caller commits."""
    version_ids = list(version_ids)
    if not version_ids:
        return []
    lock_owner(session, owner_id)
    counts = session.execute(
        select(FileChunk.chunk_id, func.count())
        .where(FileChunk.version_id.in_(version_ids))
        .group_by(FileChunk.chunk_id)
        .order_by(FileChunk.chunk_id)
    ).all()
    for chunk_id, uses in counts:
        session.execute(update(Chunk).where(Chunk.id == chunk_id).values(reference_count=Chunk.reference_count - uses))
    session.execute(delete(FileChunk).where(FileChunk.version_id.in_(version_ids)))
    session.execute(delete(FileVersion).where(FileVersion.id.in_(version_ids)))
    dead = session.execute(
        delete(Chunk)
        .where(Chunk.id.in_([c for c, _ in counts]), Chunk.reference_count <= 0)
        .returning(Chunk.id, Chunk.key_version)
    ).all()
    keys = [chunk_key(owner_id, chunk_id, version) for chunk_id, version in dead]
    return keys + [thumb_key(owner_id, v) for v in version_ids]


def delete_files(session: Session, store: ObjectStore, owner_id: int, file_ids: Iterable[int]) -> int:
    """Permanently delete files of one owner with all their versions; return removed chunk objects.

    Order matters: the database transaction commits first, objects are removed afterwards. A crash
    in between leaves orphan objects (found by the reconciler) instead of files whose chunks are gone.
    """
    file_ids = list(file_ids)
    if not file_ids:
        return 0
    versions = session.execute(
        select(FileVersion.id).join(File, File.id == FileVersion.file_id)
        .where(File.id.in_(file_ids), File.owner_id == owner_id)
    ).scalars().all()
    keys = release_versions(session, owner_id, versions)
    session.execute(delete(File).where(File.id.in_(file_ids), File.owner_id == owner_id))
    session.commit()  # point of no return for the metadata
    return remove_objects(store, keys)


def remove_objects(store: ObjectStore, keys: Iterable[str]) -> int:
    """Best-effort object removal; anything left behind is an orphan the reconciler collects."""
    removed = 0
    for key in keys:
        try:
            store.remove(key)
            removed += "/thumbs/" not in key
        except StorageError:
            log.warning("orphan object left behind: %s", key)
    return removed


def reclaimable_bytes(session: Session, file_ids: Iterable[int]) -> int:
    """Physical bytes that disappear when all ``file_ids`` are permanently deleted.

    A chunk only counts when *every* reference to it comes from these files, so chunks shared with
    kept files are never promised as savings.
    """
    file_ids = list(file_ids)
    if not file_ids:
        return 0
    uses = (
        select(FileChunk.chunk_id.label("chunk_id"), func.count().label("uses"))
        .join(FileVersion, FileVersion.id == FileChunk.version_id)
        .where(FileVersion.file_id.in_(file_ids))
        .group_by(FileChunk.chunk_id)
        .subquery()
    )
    return int(session.execute(
        select(func.coalesce(func.sum(Chunk.size), 0))
        .join(uses, uses.c.chunk_id == Chunk.id)
        .where(Chunk.reference_count <= uses.c.uses)
    ).scalar_one())
