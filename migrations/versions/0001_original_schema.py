"""Schema of the original smart-cloud-storage project (created by create_all() there)."""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("users"):
        return  # an existing installation: adopt its tables as they are
    now = sa.func.now()
    stamp = sa.DateTime(timezone=True)
    op.create_table(
        "users", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("username", sa.String(32), nullable=False, unique=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("enc_secret", sa.LargeBinary(32), nullable=False),
        sa.Column("created_at", stamp, server_default=now, nullable=False))
    op.create_table(
        "files", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("owner_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("original_name", sa.String(512), nullable=False), sa.Column("stored_name", sa.String(255), nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False), sa.Column("created_at", stamp, server_default=now, nullable=False),
        sa.CheckConstraint("size > 0", name="ck_files_size_positive"))
    op.create_index("ix_files_owner_id", "files", ["owner_id"])
    op.create_table(
        "chunks", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("owner_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False), sa.Column("size", sa.Integer, nullable=False),
        sa.Column("reference_count", sa.Integer, nullable=False),
        sa.Column("created_at", stamp, server_default=now, nullable=False),
        sa.UniqueConstraint("owner_id", "hash", name="uq_chunks_owner_hash"),
        sa.CheckConstraint("reference_count >= 0", name="ck_chunks_refcount_nonneg"))
    op.create_table(
        "file_chunks", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("file_id", sa.Integer, sa.ForeignKey("files.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chunk_id", sa.Integer, sa.ForeignKey("chunks.id"), nullable=False),
        sa.Column("chunk_order", sa.Integer, nullable=False),
        sa.UniqueConstraint("file_id", "chunk_order", name="uq_file_chunks_order"))
    op.create_index("ix_file_chunks_chunk_id", "file_chunks", ["chunk_id"])


def downgrade() -> None:
    for table in ("file_chunks", "chunks", "files", "users"):
        op.drop_table(table)
