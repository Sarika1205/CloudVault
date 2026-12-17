"""Streaming content-defined chunker built on :mod:`app.services.rabin`."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import BinaryIO, Iterator

from app.services import rabin


@dataclass(frozen=True)
class ChunkerParams:
    """Tunable chunking parameters (defaults match the project specification)."""

    min_size: int = rabin.MIN_CHUNK_SIZE
    max_size: int = rabin.MAX_CHUNK_SIZE
    boundary_bits: int = rabin.BOUNDARY_BITS

    @property
    def expected_size(self) -> int:
        """Expected average chunk length for random data (min size plus mean scan distance)."""
        return self.min_size + (1 << self.boundary_bits)


@dataclass(frozen=True)
class Chunk:
    """One content-defined chunk: its bytes plus its SHA-256 identity."""

    data: bytes
    digest: str  # lowercase hex SHA-256 of ``data``

    @property
    def size(self) -> int:
        return len(self.data)


def sha256_hex(data: bytes) -> str:
    """Return the lowercase hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def split_bytes(data: bytes, params: ChunkerParams | None = None) -> list[bytes]:
    """Split an in-memory buffer into chunks (handy for tests and tooling)."""
    params = params or ChunkerParams()
    chunks: list[bytes] = []
    buf = bytearray(data)
    while buf:
        cut = rabin.find_boundary(buf, params.min_size, params.max_size, params.boundary_bits)
        chunks.append(bytes(buf[:cut]))
        del buf[:cut]
    return chunks


def iter_chunks(
    stream: BinaryIO,
    params: ChunkerParams | None = None,
    read_size: int = 4 * 1024 * 1024,
) -> Iterator[Chunk]:
    """Yield :class:`Chunk` objects from a binary stream.

    Memory use is bounded by ``max_size + read_size`` regardless of file size:
    the buffer is topped up to ``max_size`` bytes (so a boundary can always be
    found), one chunk is cut off the front, and the loop repeats.
    """
    params = params or ChunkerParams()
    buf = bytearray()
    eof = False
    while True:
        while not eof and len(buf) < params.max_size:
            block = stream.read(read_size)
            if not block:
                eof = True
            else:
                buf += block
        if not buf:
            return
        cut = rabin.find_boundary(buf, params.min_size, params.max_size, params.boundary_bits)
        data = bytes(buf[:cut])
        del buf[:cut]
        yield Chunk(data=data, digest=sha256_hex(data))
