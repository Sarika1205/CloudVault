"""Write path: store a file as deduplicated, encrypted chunks, and delete files.

Upload runs inside ONE database transaction:

1. insert the ``files`` row;
2. for every chunk, atomically upsert the ``chunks`` row
   (``INSERT ... ON CONFLICT DO UPDATE SET reference_count = reference_count + 1 RETURNING``);
3. only if the row was newly created, encrypt the bytes and PUT them to object storage;
4. insert the ``file_chunks`` row;
5. COMMIT at the very end.

If anything fails the transaction rolls back (no counts leak) and objects that this
attempt created are removed on a best-effort basis. A crash between PUT and COMMIT
leaves at worst an orphan object, never a file that points to a missing object.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import BinaryIO

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models import Chunk, File, FileChunk
from app.services import crypto
from app.services.chunking import ChunkerParams, iter_chunks
from app.services.storage import ObjectStore, StorageError, chunk_key

log = logging.getLogger(__name__)


def upsert_chunk(session: Session, owner_id: int, digest: str, size: int) -> tuple[int, bool]:
    """Atomically create the chunk row or bump its reference count.

    Returns ``(chunk_id, created)``. A freshly inserted row has ``reference_count == 1``;
    an existing row is incremented to at least 2, so ``created`` is simply ``count == 1``.
    """
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    table = Chunk.__table__
    stmt = (
        insert(table)
        .values(owner_id=owner_id, hash=digest, size=size, reference_count=1)
        .on_conflict_do_update(
            index_elements=["owner_id", "hash"],
            set_={"reference_count": table.c.reference_count + 1},
        )
        .returning(table.c.id, table.c.reference_count)
    )
    chunk_id, count = session.execute(stmt).one()
    return chunk_id, count == 1


def store_file(
    session: Session,
    store: ObjectStore,
    owner_id: int,
    user_key: bytes,
    original_name: str,
    stored_name: str,
    stream: BinaryIO,
    size: int,
    params: ChunkerParams | None = None,
) -> File:
    """Chunk, deduplicate, encrypt and store ``stream``; return the committed :class:`File`."""
    new_keys: list[str] = []
    try:
        file = File(owner_id=owner_id, original_name=original_name, stored_name=stored_name, size=size)
        session.add(file)
        session.flush()  # assigns file.id
        total = 0
        for order, chunk in enumerate(iter_chunks(stream, params)):
            chunk_id, created = upsert_chunk(session, owner_id, chunk.digest, chunk.size)
            if created:
                blob = crypto.encrypt_chunk(user_key, chunk.data, crypto.chunk_aad(owner_id, chunk.digest))
                key = chunk_key(owner_id, chunk_id)
                store.put(key, blob)
                new_keys.append(key)
            session.add(FileChunk(file_id=file.id, chunk_id=chunk_id, chunk_order=order))
            total += chunk.size
        if total != size:
            raise ValueError(f"read {total} bytes but expected {size}")
        session.commit()
        return file
    except BaseException:
        session.rollback()
        for key in new_keys:  # best effort; failures only leave orphans
            try:
                store.remove(key)
            except StorageError:
                log.warning("could not remove object %s after failed upload", key)
        raise


def delete_file(session: Session, store: ObjectStore, file: File) -> int:
    """Delete ``file``; return how many chunk objects were removed.

    Order matters: the database transaction commits first, objects are removed
    afterwards. A crash in between leaves orphan objects (harmless, collectable)
    instead of file rows whose chunks are gone.
    """
    owner_id, file_id = file.owner_id, file.id
    occurrences = Counter(
        session.execute(select(FileChunk.chunk_id).where(FileChunk.file_id == file_id)).scalars().all()
    )
    chunk_ids = sorted(occurrences)  # fixed lock order avoids deadlocks between concurrent deletes
    for chunk_id in chunk_ids:
        session.execute(
            update(Chunk).where(Chunk.id == chunk_id).values(reference_count=Chunk.reference_count - occurrences[chunk_id])
        )
    session.execute(delete(FileChunk).where(FileChunk.file_id == file_id))
    session.execute(delete(File).where(File.id == file_id))
    dead_ids = (
        session.execute(
            delete(Chunk).where(Chunk.id.in_(chunk_ids), Chunk.reference_count <= 0).returning(Chunk.id)
        )
        .scalars()
        .all()
    )
    session.commit()  # point of no return for the metadata

    removed = 0
    for chunk_id in dead_ids:
        try:
            store.remove(chunk_key(owner_id, chunk_id))
            removed += 1
        except StorageError:
            log.warning("orphan object left behind for chunk %s", chunk_id)
    return removed


def count_references(session: Session, chunk_id: int) -> int:
    """Return the number of ``file_chunks`` rows pointing at a chunk (used by consistency checks)."""
    return session.execute(select(func.count()).select_from(FileChunk).where(FileChunk.chunk_id == chunk_id)).scalar_one()
