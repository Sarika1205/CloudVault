"""Dashboard numbers, computed in SQL (never in Python loops)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Chunk, File, FileChunk


@dataclass(frozen=True)
class Stats:
    """Per-user storage statistics."""

    file_count: int
    logical_bytes: int  # sum of original file sizes
    stored_bytes: int  # sum of sizes of unique chunks (plaintext length)
    chunk_count: int  # unique chunks stored
    saved_bytes: int
    dedup_percent: float  # 100 * (1 - stored / logical)


@dataclass(frozen=True)
class FileRow:
    """One line of the file table."""

    id: int
    original_name: str
    size: int
    chunk_count: int
    created_at: object


def get_stats(session: Session, owner_id: int) -> Stats:
    """Return dashboard totals for one user using three aggregate queries."""
    file_count, logical = session.execute(
        select(func.count(File.id), func.coalesce(func.sum(File.size), 0)).where(File.owner_id == owner_id)
    ).one()
    chunk_count, stored = session.execute(
        select(func.count(Chunk.id), func.coalesce(func.sum(Chunk.size), 0)).where(Chunk.owner_id == owner_id)
    ).one()
    logical, stored = int(logical), int(stored)
    percent = round(100.0 * (1 - stored / logical), 2) if logical else 0.0
    return Stats(
        file_count=int(file_count),
        logical_bytes=logical,
        stored_bytes=stored,
        chunk_count=int(chunk_count),
        saved_bytes=logical - stored,
        dedup_percent=percent,
    )


def list_files(session: Session, owner_id: int) -> list[FileRow]:
    """List a user's files with the number of chunks each one references."""
    rows = session.execute(
        select(File.id, File.original_name, File.size, func.count(FileChunk.id), File.created_at)
        .outerjoin(FileChunk, FileChunk.file_id == File.id)
        .where(File.owner_id == owner_id)
        .group_by(File.id)
        .order_by(File.created_at.desc(), File.id.desc())
    ).all()
    return [FileRow(r[0], r[1], int(r[2]), int(r[3]), r[4]) for r in rows]
