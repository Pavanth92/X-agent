"""Run Alembic migrations programmatically (used by `lgo init-db` and tests)."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from lgo.core.config import REPO_ROOT


def alembic_config(db_path: Path) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.attributes["db_path"] = str(db_path)
    return cfg


def head_revision() -> str:
    script = ScriptDirectory.from_config(alembic_config(Path("unused.db")))
    head = script.get_current_head()
    assert head is not None
    return head


def upgrade_to_head(db_path: Path, backup_dir: Path | None = None) -> Path | None:
    """Upgrade to the latest schema. If an existing database is behind, it is backed up
    first (when backup_dir is given). Returns the backup path, if one was made."""
    from lgo.ops.backup import backup_db, revision_of

    backup = None
    current = revision_of(db_path)
    if backup_dir is not None and current is not None and current != head_revision():
        backup = backup_db(db_path, backup_dir, f"auto-pre-migration-{current}")
    command.upgrade(alembic_config(db_path), "head")
    return backup


def upgrade_to(db_path: Path, revision: str) -> None:
    command.upgrade(alembic_config(db_path), revision)


def downgrade_to(db_path: Path, revision: str) -> None:
    """Destructive for anything newer than `revision` (see each migration's docstring)."""
    command.downgrade(alembic_config(db_path), revision)


def downgrade_to_base(db_path: Path) -> None:
    command.downgrade(alembic_config(db_path), "base")
