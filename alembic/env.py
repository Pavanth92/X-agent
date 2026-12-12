from __future__ import annotations

from pathlib import Path

from alembic import context
from sqlalchemy import text

from lgo.core.config import get_settings
from lgo.db.models import Base, is_fts_object
from lgo.db.session import make_engine

config = context.config
target_metadata = Base.metadata


def _db_path() -> Path:
    override = config.attributes.get("db_path")
    return Path(override) if override else get_settings().db_path


def include_object(obj, name, type_, reflected, compare_to):
    """FTS5 virtual tables and their shadow tables are managed by raw SQL, not models."""
    return not (type_ == "table" and is_fts_object(name))


def run_migrations_offline() -> None:
    context.configure(
        url=f"sqlite:///{_db_path().as_posix()}",
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


class ForeignKeyViolationError(RuntimeError):
    pass


def run_migrations_online() -> None:
    engine = make_engine(_db_path())
    with engine.connect() as connection:
        # Batch mode rebuilds tables (create copy, drop original, rename). With foreign
        # keys on, dropping a referenced table would cascade or fail, so they are turned
        # off for the migration (must happen outside a transaction) and verified after.
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()
        violations = connection.execute(text("PRAGMA foreign_key_check")).fetchall()
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.commit()
    engine.dispose()
    if violations:
        raise ForeignKeyViolationError(f"foreign key violations after migration: {violations[:10]}")


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
