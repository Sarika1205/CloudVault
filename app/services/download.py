"""Read path: stream a file back chunk by chunk, decrypting as we go."""

from __future__ import annotations

from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Chunk, File, FileChunk
from app.services import crypto
from app.services.storage import ObjectStore, chunk_key


def stream_file(session: Session, store: ObjectStore, file: File, user_key: bytes) -> Iterator[bytes]:
    """Return a generator yielding the plaintext of ``file`` in ``chunk_order``.

    The (small) ordered list of chunk references is loaded up front, so the
    database session is not needed while streaming. Only one chunk (at most
    ~10 MB) is held in memory at a time, so memory stays flat for any file size.
    """
    rows = session.execute(
        select(Chunk.id, Chunk.owner_id, Chunk.hash)
        .join(FileChunk, FileChunk.chunk_id == Chunk.id)
        .where(FileChunk.file_id == file.id)
        .order_by(FileChunk.chunk_order)
    ).all()

    def generate() -> Iterator[bytes]:
        for chunk_id, owner_id, digest in rows:
            blob = store.get(chunk_key(owner_id, chunk_id))
            yield crypto.decrypt_chunk(user_key, blob, crypto.chunk_aad(owner_id, digest))

    return generate()
