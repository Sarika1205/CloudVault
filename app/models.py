"""SQLAlchemy 2.x ORM models and database/session helpers."""

from __future__ import annotations

from datetime import datetime

from flask import Flask, current_app
from flask_login import UserMixin
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    create_engine,
    event,
    func,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, scoped_session, sessionmaker


class Base(DeclarativeBase):
    """Declarative base for all tables."""


class User(UserMixin, Base):
    """A registered account."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    #: Random per-user secret; combined with the server master key (HKDF) to derive the user's chunk key.
    enc_secret: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    files: Mapped[list["File"]] = relationship(back_populates="owner")


class File(Base):
    """File metadata. The bytes live only as chunks in object storage."""

    __tablename__ = "files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    original_name: Mapped[str] = mapped_column(String(512), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(255), nullable=False)  # secure_filename() result
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)  # original (logical) size in bytes
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    owner: Mapped[User] = relationship(back_populates="files")

    __table_args__ = (CheckConstraint("size > 0", name="ck_files_size_positive"),)


class Chunk(Base):
    """A unique stored chunk, identified per user by the SHA-256 of its plaintext."""

    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)  # hex SHA-256 of plaintext
    size: Mapped[int] = mapped_column(Integer, nullable=False)  # plaintext length in bytes
    reference_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("owner_id", "hash", name="uq_chunks_owner_hash"),
        CheckConstraint("reference_count >= 0", name="ck_chunks_refcount_nonneg"),
    )


class FileChunk(Base):
    """Ordered link between a file and the chunks that make it up."""

    __tablename__ = "file_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), nullable=False)
    chunk_id: Mapped[int] = mapped_column(ForeignKey("chunks.id"), nullable=False)
    chunk_order: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("file_id", "chunk_order", name="uq_file_chunks_order"),
        Index("ix_file_chunks_chunk_id", "chunk_id"),
    )


def make_session_factory(database_url: str) -> tuple[Engine, scoped_session[Session]]:
    """Create an engine and a scoped session for ``database_url``."""
    engine = create_engine(database_url, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _enable_fk(dbapi_connection, _record):  # pragma: no cover - trivial
            dbapi_connection.execute("PRAGMA foreign_keys=ON")

    return engine, scoped_session(sessionmaker(bind=engine, expire_on_commit=False))


def init_db(app: Flask, create_tables: bool = True) -> None:
    """Attach the engine and scoped session to ``app`` and optionally create tables."""
    engine, session = make_session_factory(app.config["DATABASE_URL"])
    app.extensions["db_engine"] = engine
    app.extensions["db_session"] = session
    if create_tables:
        Base.metadata.create_all(engine)

    @app.teardown_appcontext
    def _remove_session(_exc: BaseException | None) -> None:
        session.remove()


def get_session() -> Session:
    """Return the request-scoped database session."""
    return current_app.extensions["db_session"]()
