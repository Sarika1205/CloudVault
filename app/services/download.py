"""Read path: stream a version back chunk by chunk, decrypting and verifying as we go."""

from __future__ import annotations

import hashlib
from typing import BinaryIO, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Chunk, FileChunk, User
from app.services import crypto
from app.services.storage import ObjectStore, StorageError, chunk_key


class IntegrityError(Exception):
    """Stored bytes do not match the recorded SHA-256."""


def stream_version(
    session: Session,
    store: ObjectStore,
    keyring: crypto.KeyRing,
    owner: User,
    version_id: int,
    start: int = 0,
    end: int | None = None,
) -> Iterator[bytes]:
    """Return a generator over plaintext bytes ``start..end`` (inclusive) of a version.

    The ordered list of chunk references is loaded up front, so the database session is not needed
    while streaming. Only one chunk (at most ~10 MB) is held in memory at a time, and only chunks
    that overlap the range are fetched (this is what makes video seeking cheap).
    """
    rows = session.execute(
        select(Chunk.id, Chunk.owner_id, Chunk.hash, Chunk.size, Chunk.key_version)
        .join(FileChunk, FileChunk.chunk_id == Chunk.id)
        .where(FileChunk.version_id == version_id)
        .order_by(FileChunk.chunk_order)
    ).all()
    secret = owner.enc_secret
    keys: dict[int, bytes] = {}

    def generate() -> Iterator[bytes]:
        position = 0
        for chunk_id, owner_id, digest, size, key_version in rows:
            chunk_start, position = position, position + size
            if position <= start:
                continue
            if end is not None and chunk_start > end:
                return
            if key_version not in keys:
                keys[key_version] = keyring.user_key(secret, key_version)
            blob = store.get(chunk_key(owner_id, chunk_id, key_version))
            data = crypto.decrypt_chunk(keys[key_version], blob, crypto.chunk_aad(owner_id, digest))
            lo = max(start - chunk_start, 0)
            hi = size if end is None else min(end - chunk_start + 1, size)
            yield data if lo == 0 and hi == size else data[lo:hi]

    return generate()


def copy_version_to(session: Session, store: ObjectStore, keyring: crypto.KeyRing, owner: User, version_id: int,
                    target: BinaryIO) -> None:
    """Write the decrypted version to an open binary file (used by the analysis worker)."""
    for block in stream_version(session, store, keyring, owner, version_id):
        target.write(block)
    target.flush()


def verify_version(session: Session, store: ObjectStore, keyring: crypto.KeyRing, owner: User, version_id: int,
                   expected_sha256: str) -> dict:
    """Re-read every chunk from object storage, authenticate it and compare the whole-file SHA-256."""
    digest, total = hashlib.sha256(), 0
    try:
        for block in stream_version(session, store, keyring, owner, version_id):
            digest.update(block)
            total += len(block)
    except (StorageError, crypto.CryptoError) as exc:
        return {"ok": False, "reason": type(exc).__name__, "bytes": total}
    actual = digest.hexdigest()
    ok = not expected_sha256 or actual == expected_sha256
    return {"ok": ok, "sha256": actual, "bytes": total, "reason": None if ok else "sha256-mismatch"}
