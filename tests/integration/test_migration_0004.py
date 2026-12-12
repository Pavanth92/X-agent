"""Migration 0004: content studio, strategy versions, monetisation; destructive downgrade."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lgo.core.config import REPO_ROOT
from lgo.core.ids import new_id
from lgo.db.migrate import downgrade_to, upgrade_to
from lgo.db.models import PHASE23_TABLES

NOW = "2026-12-01 08:00:00.000000"


def sql(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys=ON")
    return c


def test_upgrade_seeds_one_active_strategy_and_downgrade_is_destructive(tmp_path: Path) -> None:
    path = tmp_path / "p.db"
    upgrade_to(path, "0003")
    upgrade_to(path, "0004")
    with sql(path) as c:
        rows = c.execute("SELECT version, status, origin FROM strategy_versions").fetchall()
        assert rows == [(1, "active", "seed")]
        # only one active strategy may exist
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO strategy_versions (id, created_at, version, status, origin, params, rationale, evaluation) VALUES (?,?,?,?,?,?,?,?)",
                (new_id(), NOW, 2, "active", "optimiser", "{}", "[]", "{}"),
            )
        c.execute(
            "INSERT INTO monetisation_opportunities (id, created_at, kind, title, status) VALUES (?,?,?,?,?)",
            (new_id(), NOW, "affiliate", "x", "idea"),
        )
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    downgrade_to(path, "0003")
    with sql(path) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (PHASE23_TABLES & tables)
        assert "link_clicks" not in {r[1] for r in c.execute("PRAGMA table_info(post_metrics)")}
    upgrade_to(path, "0004")


def test_real_database_copy_upgrades(tmp_path: Path) -> None:
    real = REPO_ROOT / "data" / "lgo.db"
    if not real.exists():
        pytest.skip("no local data/lgo.db")
    src = sqlite3.connect(f"file:{real.as_posix()}?mode=ro", uri=True)
    try:
        version = src.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        copy = tmp_path / "real-copy.db"
        dst = sqlite3.connect(copy)
        src.backup(dst)
        dst.close()
    finally:
        src.close()
    if version != "0003":
        pytest.skip(f"local database at {version}")
    with sql(copy) as c:
        before = {
            t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            for t in ("drafts", "niches", "approvals", "llm_calls")
        }
    upgrade_to(copy, "0004")
    with sql(copy) as c:
        after = {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in before}
        assert after == before
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    downgrade_to(copy, "0003")
    upgrade_to(copy, "0004")
