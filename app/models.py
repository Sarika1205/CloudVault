"""SQLAlchemy 2.x ORM models and database/session helpers."""

from __future__ import annotations

from datetime import date, datetime, timezone

from flask import Flask, current_app
from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, LargeBinary,
    String, TypeDecorator, UniqueConstraint, create_engine, event, func,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, scoped_session, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Timezone-aware datetimes on every backend (SQLite drops the offset)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class Base(DeclarativeBase):
    """Declarative base for all tables."""

    type_annotation_map = {datetime: UTCDateTime()}


def _created():
    return mapped_column(UTCDateTime(), default=utcnow, server_default=func.now(), nullable=False)


def _fk(target: str, ondelete: str = "CASCADE") -> ForeignKey:
    return ForeignKey(target, ondelete=ondelete)


class User(Base):
    """A registered account."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    #: Random per-user secret; combined with the server master key (HKDF) to derive the user's chunk key.
    enc_secret: Mapped[bytes] = mapped_column(LargeBinary(32))
    display_name: Mapped[str] = mapped_column(String(80), default="", server_default="")
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    suspended: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    plan: Mapped[str] = mapped_column(String(16), default="free", server_default="free")
    plan_until: Mapped[datetime | None]
    quota_override: Mapped[int | None] = mapped_column(BigInteger)
    totp_sealed: Mapped[bytes | None] = mapped_column(LargeBinary)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    totp_last_step: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    recovery_hashes: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    #: Privacy switches: scan_media, index_text, ai_external
    settings: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()

    @property
    def label(self) -> str:
        return self.display_name or self.username


class AuthSession(Base):
    """A signed-in device. Only the SHA-256 of the cookie token is stored."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = _created()
    last_seen_at: Mapped[datetime] = _created()
    expires_at: Mapped[datetime]


class AuthToken(Base):
    """Single-use e-mail tokens (verify address, reset password)."""

    __tablename__ = "auth_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(_fk("folders.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    created_by: Mapped[int | None] = mapped_column(_fk("users.id", "SET NULL"))
    scan_excluded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _created()
    modified_at: Mapped[datetime] = _created()
    trashed_at: Mapped[datetime | None]
    #: Set on everything trashed *because* a parent folder was trashed: the id of that folder.
    trash_root_id: Mapped[int | None] = mapped_column(Integer)


class File(Base):
    """File metadata. The bytes live only as chunks in object storage, linked through versions."""

    __tablename__ = "files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    created_by: Mapped[int | None] = mapped_column(_fk("users.id", "SET NULL"))
    folder_id: Mapped[int | None] = mapped_column(_fk("folders.id"), index=True)
    name: Mapped[str] = mapped_column("original_name", String(512))
    size: Mapped[int] = mapped_column(BigInteger)  # logical size of the current version
    mime: Mapped[str] = mapped_column(String(127), default="application/octet-stream",
                                      server_default="application/octet-stream")
    kind: Mapped[str] = mapped_column(String(16), default="other", server_default="other")
    sha256: Mapped[str] = mapped_column(String(64), default="", server_default="")
    version_id: Mapped[int | None] = mapped_column(Integer)  # current FileVersion.id
    category: Mapped[str | None] = mapped_column(String(40))
    has_thumb: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    #: pending -> ready | failed; thumbnail, fingerprint and text index belong to the current version
    analysis: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    created_at: Mapped[datetime] = _created()
    modified_at: Mapped[datetime] = _created()
    opened_at: Mapped[datetime | None]
    trashed_at: Mapped[datetime | None]
    trash_root_id: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint("size >= 0", name="ck_files_size_nonneg"),
        Index("ix_files_owner_sha", "owner_id", "sha256"),
    )


class FileVersion(Base):
    __tablename__ = "file_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(_fk("files.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    mime: Mapped[str] = mapped_column(String(127), default="application/octet-stream")
    kind: Mapped[str] = mapped_column(String(16), default="other")
    created_by: Mapped[int | None] = mapped_column(_fk("users.id", "SET NULL"))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("file_id", "number", name="uq_file_versions_number"),)


class Chunk(Base):
    """A unique stored chunk, identified per user by the SHA-256 of its plaintext."""

    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    hash: Mapped[str] = mapped_column(String(64))  # hex SHA-256 of plaintext
    size: Mapped[int] = mapped_column(Integer)  # plaintext length in bytes
    reference_count: Mapped[int] = mapped_column(Integer, default=1)
    key_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        UniqueConstraint("owner_id", "hash", name="uq_chunks_owner_hash"),
        CheckConstraint("reference_count >= 0", name="ck_chunks_refcount_nonneg"),
        {"sqlite_autoincrement": True},  # ids are object keys: never reuse one
    )


class FileChunk(Base):
    """Ordered link between a file version and the chunks that make it up."""

    __tablename__ = "file_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(_fk("file_versions.id"))
    chunk_id: Mapped[int] = mapped_column(ForeignKey("chunks.id"))
    chunk_order: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        UniqueConstraint("version_id", "chunk_order", name="uq_file_chunks_version_order"),
        Index("ix_file_chunks_chunk_id", "chunk_id"),
    )


class Upload(Base):
    """A resumable upload. Parts wait in UPLOAD_TEMP_DIR until the ingest job stores them."""

    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(_fk("users.id"), index=True)  # who sends (None: via link)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)  # whose space receives it
    link_id: Mapped[int | None] = mapped_column(_fk("links.id"))
    folder_id: Mapped[int | None] = mapped_column(_fk("folders.id"))
    target_file_id: Mapped[int | None] = mapped_column(_fk("files.id"))  # new version of this file
    client_key: Mapped[str] = mapped_column(String(200), default="")
    name: Mapped[str] = mapped_column(String(512))
    size: Mapped[int] = mapped_column(BigInteger)
    part_size: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|sealing|done|failed
    error: Mapped[str | None] = mapped_column(String(300))
    file_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created()


class Star(Base):
    __tablename__ = "stars"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(_fk("users.id"))
    file_id: Mapped[int | None] = mapped_column(_fk("files.id"))
    folder_id: Mapped[int | None] = mapped_column(_fk("folders.id"))

    __table_args__ = (
        UniqueConstraint("user_id", "file_id", name="uq_stars_file"),
        UniqueConstraint("user_id", "folder_id", name="uq_stars_folder"),
    )


class Team(Base):
    """A team is a set of people plus one shared root folder owned (and paid for) by its creator."""

    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    owner_id: Mapped[int] = mapped_column(_fk("users.id"))
    folder_id: Mapped[int | None] = mapped_column(_fk("folders.id", "SET NULL"))
    created_at: Mapped[datetime] = _created()


class TeamMember(Base):
    __tablename__ = "team_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[int] = mapped_column(_fk("teams.id"), index=True)
    user_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(12), default="viewer")  # viewer|downloader|editor

    __table_args__ = (UniqueConstraint("team_id", "user_id", name="uq_team_members"),)


class Share(Base):
    """Access for one person. ``email`` invitations activate once that address is verified."""

    __tablename__ = "shares"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    file_id: Mapped[int | None] = mapped_column(_fk("files.id"), index=True)
    folder_id: Mapped[int | None] = mapped_column(_fk("folders.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(_fk("users.id"), index=True)
    email: Mapped[str | None] = mapped_column(String(255), index=True)
    role: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (CheckConstraint("(file_id IS NULL) <> (folder_id IS NULL)", name="ck_shares_target"),)


class Link(Base):
    """A public link. Lookup is by token hash; the sealed token lets the owner copy it again."""

    __tablename__ = "links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    file_id: Mapped[int | None] = mapped_column(_fk("files.id"), index=True)
    folder_id: Mapped[int | None] = mapped_column(_fk("folders.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_sealed: Mapped[bytes] = mapped_column(LargeBinary)
    permission: Mapped[str] = mapped_column(String(12))  # view|download|edit|drop (drop = file request)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    visits: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (CheckConstraint("(file_id IS NULL) <> (folder_id IS NULL)", name="ck_links_target"),)


class Comment(Base):
    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(_fk("files.id"), index=True)
    user_id: Mapped[int] = mapped_column(_fk("users.id"))
    body: Mapped[str] = mapped_column(String(2000))
    created_at: Mapped[datetime] = _created()


class Activity(Base):
    """History and audit log. Names are copied so entries survive deletion of their target."""

    __tablename__ = "activity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(_fk("users.id"), index=True)  # whose space it concerns
    actor_id: Mapped[int | None] = mapped_column(_fk("users.id", "SET NULL"))
    scope: Mapped[str] = mapped_column(String(10), default="drive")  # drive|security|admin
    action: Mapped[str] = mapped_column(String(40))
    target: Mapped[str] = mapped_column(String(512), default="")
    file_id: Mapped[int | None] = mapped_column(Integer)
    folder_id: Mapped[int | None] = mapped_column(Integer)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    user_id: Mapped[int | None] = mapped_column(_fk("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(10), default="queued")  # queued|running|done|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(500))
    run_after: Mapped[datetime] = _created()
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_jobs_status_run_after", "status", "run_after"),)


class MediaPrint(Base):
    """Derived fingerprint of one image/video version; deleted together with its file."""

    __tablename__ = "media_prints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(_fk("files.id"), unique=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    version_id: Mapped[int] = mapped_column(Integer)
    media: Mapped[str] = mapped_column(String(8))  # image|video
    algo: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="ready")  # ready|failed
    error: Mapped[str | None] = mapped_column(String(300))
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    duration: Mapped[float | None] = mapped_column(Float)
    sharpness: Mapped[float | None] = mapped_column(Float)
    taken_at: Mapped[str | None] = mapped_column(String(32))
    camera: Mapped[str | None] = mapped_column(String(120))
    data: Mapped[bytes | None] = mapped_column(LargeBinary)  # packed signature, see services/similarity.py
    compared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # against all others


class DupPair(Base):
    """Verified relation between two media files, so a scan only compares files it has not seen yet."""

    __tablename__ = "dup_pairs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    file_a: Mapped[int] = mapped_column(_fk("files.id"), index=True)  # the smaller id
    file_b: Mapped[int] = mapped_column(_fk("files.id"), index=True)
    category: Mapped[str] = mapped_column(String(10))
    score: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(120))


class DupGroup(Base):
    __tablename__ = "dup_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    media: Mapped[str] = mapped_column(String(8))  # image|video|file
    category: Mapped[str] = mapped_column(String(10))  # exact|identical|near|similar
    score: Mapped[float] = mapped_column(Float)  # weakest link to the suggested keeper, 0..1
    algo: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created()


class DupMember(Base):
    __tablename__ = "dup_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(_fk("dup_groups.id"), index=True)
    file_id: Mapped[int] = mapped_column(_fk("files.id"), index=True)
    suggested: Mapped[bool] = mapped_column(Boolean, default=False)
    relation: Mapped[str] = mapped_column(String(10))  # to the suggested keeper
    score: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(120))


class DupDismissal(Base):
    """"These are not duplicates": the pair is never grouped again."""

    __tablename__ = "dup_dismissals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    file_a: Mapped[int] = mapped_column(_fk("files.id"))
    file_b: Mapped[int] = mapped_column(_fk("files.id"))

    __table_args__ = (UniqueConstraint("file_a", "file_b", name="uq_dup_dismissals"),)


class Passage(Base):
    """One searchable piece of a document. The text is sealed with the owner's key."""

    __tablename__ = "passages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(_fk("files.id"), index=True)
    owner_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    locator: Mapped[str] = mapped_column(String(80))  # "page 3", "sheet Budget", "section 2"
    sealed: Mapped[bytes] = mapped_column(LargeBinary)


class UsageDay(Base):
    __tablename__ = "usage_days"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(_fk("users.id"))
    day: Mapped[date] = mapped_column(Date)
    logical: Mapped[int] = mapped_column(BigInteger)
    stored: Mapped[int] = mapped_column(BigInteger)

    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_usage_days"),)


class AbuseReport(Base):
    __tablename__ = "abuse_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int | None] = mapped_column(_fk("links.id", "SET NULL"))
    owner_id: Mapped[int | None] = mapped_column(_fk("users.id"))
    reason: Mapped[str] = mapped_column(String(40))
    details: Mapped[str] = mapped_column(String(1000), default="")
    status: Mapped[str] = mapped_column(String(10), default="open")  # open|closed
    created_at: Mapped[datetime] = _created()


class Payment(Base):
    """A plan order. It only becomes ``paid`` through a verified provider signature."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(_fk("users.id"), index=True)
    plan: Mapped[str] = mapped_column(String(16))
    amount: Mapped[int] = mapped_column(Integer)  # paise
    provider_order: Mapped[str] = mapped_column(String(64), unique=True)
    provider_payment: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10), default="created")
    created_at: Mapped[datetime] = _created()


def normalize_url(url: str) -> str:
    """Accept the plain ``postgres://`` URLs that hosting providers hand out."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_session_factory(database_url: str) -> tuple[Engine, scoped_session[Session]]:
    """Create an engine and a scoped session for ``database_url``."""
    url = normalize_url(database_url)
    options: dict = {"pool_pre_ping": True}
    if url.startswith("postgresql"):
        # prepare_threshold=None keeps transaction-mode poolers (Neon, Supabase, PgBouncer) happy.
        options.update(pool_size=10, max_overflow=10, pool_recycle=280, connect_args={"prepare_threshold": None})
    engine = create_engine(url, **options)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_connection, _record):  # pragma: no cover - trivial
            dbapi_connection.execute("PRAGMA foreign_keys=ON")
            dbapi_connection.execute("PRAGMA busy_timeout=15000")

    return engine, scoped_session(sessionmaker(bind=engine, expire_on_commit=False))


def init_db(app: Flask, create_tables: bool = False) -> None:
    """Attach the engine and scoped session to ``app``. Production uses Alembic, tests create_all()."""
    engine, session = make_session_factory(app.config["DATABASE_URL"])
    app.extensions["db_engine"] = engine
    app.extensions["db_session"] = session
    if create_tables:
        Base.metadata.create_all(engine)

    @app.teardown_appcontext
    def _remove_session(_exc: BaseException | None) -> None:
        session.remove()


def get_session() -> Session:
    """Return the thread-scoped database session."""
    return current_app.extensions["db_session"]()
