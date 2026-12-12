"""SQLite backup and restore (consistent with WAL, via sqlite3's online backup API)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from lgo.core.time import utcnow

KEEP_AUTOMATIC = 20


class BackupError(RuntimeError):
    pass


def _integrity(path: Path) -> str:
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as c:
        return str(c.execute("PRAGMA integrity_check").fetchone()[0])


def revision_of(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as c:
            row = c.execute("SELECT version_num FROM alembic_version").fetchone()
            return str(row[0]) if row else None
    except sqlite3.Error:
        return None


def backup_db(db_path: Path, backup_dir: Path, label: str = "manual") -> Path:
    """Copy the live database to backup_dir and verify the copy. Returns the backup path."""
    if not db_path.exists():
        raise BackupError(f"no database at {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = utcnow().strftime("%Y%m%dT%H%M%S%fZ")
    safe_label = "".join(ch for ch in label if ch.isalnum() or ch in "-_")[:40] or "backup"
    target = backup_dir / f"lgo-{safe_label}-{stamp}.db"
    src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # a backup is one self-contained file
        finally:
            dst.close()
    finally:
        src.close()
    result = _integrity(target)
    if result != "ok":
        target.unlink(missing_ok=True)
        raise BackupError(f"backup failed its integrity check: {result}")
    if label.startswith("auto"):
        _prune(backup_dir, daily=label.startswith("auto-daily"))
    return target


def backup_assets(assets_dir: Path, backup_dir: Path) -> int:
    """Copy uploaded files that are not in the backup yet (names are content hashes, so files
    never change). Returns how many were copied."""
    return _mirror(assets_dir, backup_dir / "assets")


def restore_assets(backup_dir: Path, assets_dir: Path) -> int:
    """Copy back uploaded files that are missing. Existing files are never overwritten."""
    return _mirror(backup_dir / "assets", assets_dir)


def _mirror(src: Path, dst: Path) -> int:
    copied = 0
    for f in sorted(src.glob("*/*")) if src.is_dir() else []:
        target = dst / f.parent.name / f.name
        if f.is_file() and not f.is_symlink() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
            copied += 1
    return copied


def _prune(backup_dir: Path, *, daily: bool) -> None:
    """Daily and pre-migration backups are counted apart, so one never pushes out the other."""
    files = [
        p for p in backup_dir.glob("lgo-auto*.db") if p.name.startswith("lgo-auto-daily") is daily
    ]
    autos = sorted(files, key=lambda p: p.stat().st_mtime)
    for old in autos[:-KEEP_AUTOMATIC]:
        old.unlink(missing_ok=True)


def run_in_progress(db_path: Path) -> bool:
    """A scheduled or manual run holds the lock right now."""
    if not db_path.exists():
        return False
    now = utcnow().replace(tzinfo=None).isoformat(" ")
    try:
        with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as c:
            return (
                c.execute("SELECT 1 FROM app_locks WHERE expires_at > ?", (now,)).fetchone()
                is not None
            )
    except sqlite3.Error:  # damaged or older database: restoring is the way out
        return False


def restore_db(backup_path: Path, db_path: Path, backup_dir: Path) -> Path:
    """Replace the live database with a verified backup. The current database is backed up
    first (label 'pre-restore'), so a restore can itself be undone. Returns that safety copy
    (or the backup path when there was no live database)."""
    if not backup_path.exists():
        raise BackupError(f"backup not found: {backup_path}")
    try:
        check = _integrity(backup_path)
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"backup is damaged or not a database: {backup_path.name}") from exc
    if check != "ok":
        raise BackupError(f"backup is damaged: {check}")
    if revision_of(backup_path) is None:
        raise BackupError("file is not a Lokesh Growth OS database (no migration version)")
    safety = backup_db(db_path, backup_dir, "pre-restore") if db_path.exists() else backup_path
    src = sqlite3.connect(f"file:{backup_path.as_posix()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(db_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    if _integrity(db_path) != "ok":
        raise BackupError(
            "restored database failed its integrity check; the pre-restore copy is at "
            + str(safety)
        )
    return safety
