"""Alembic environment: uses DATABASE_URL and the app's models."""
import os
import sys
from pathlib import Path

from alembic import context
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.models import Base, make_session_factory  # noqa: E402

load_dotenv()
url = context.config.get_main_option("sqlalchemy.url") or os.environ["DATABASE_URL"]
engine, _ = make_session_factory(url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        # Two instances starting together must not migrate at the same time.
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql("SELECT pg_advisory_xact_lock(1129726977)")
        context.run_migrations()
