"""Migration 0003: niches, experiments, post metrics; seeded niches; destructive downgrade."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lgo.core.config import REPO_ROOT
from lgo.core.ids import new_id
from lgo.db.migrate import downgrade_to, upgrade_to
from lgo.db.models import PHASE22_TABLES

NOW = "2026-12-01 08:00:00.000000"
SEEDED = {
    "AI & Technology",
    "Building in Public & Entrepreneurship",
    "Business × Technology",
    "Personal Brand, Opinions & Ideas",
}


def sql(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys=ON")
    return c


def test_upgrade_from_0002_with_data_seeds_niches_and_keeps_rows(tmp_path: Path) -> None:
    path = tmp_path / "p.db"
    upgrade_to(path, "0002")
    idea, draft = new_id(), new_id()
    with sql(path) as c:
        c.execute(
            "INSERT INTO ideas (id, created_at, origin, text, needs_evidence, status) VALUES (?,?,?,?,?,?)",
            (idea, NOW, "agent", "x idea", 0, "drafted"),
        )
        c.execute(
            "INSERT INTO drafts (id, created_at, idea_id, writer, status, candidate_no) VALUES (?,?,?,?,?,?)",
            (draft, NOW, idea, "content_pipeline", "in_review", 1),
        )

    upgrade_to(path, "0003")
    with sql(path) as c:
        names = {r[0] for r in c.execute("SELECT name FROM niches WHERE status='active'")}
        assert names == SEEDED
        assert c.execute(
            "SELECT niche_id, experiment_id FROM drafts WHERE id=?", (draft,)
        ).fetchone() == (None, None)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # destructive downgrade: niches/experiments/metrics gone, drafts kept
    downgrade_to(path, "0002")
    with sql(path) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (PHASE22_TABLES & tables)
        assert c.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 1
        assert "niche_id" not in {r[1] for r in c.execute("PRAGMA table_info(drafts)")}
    upgrade_to(path, "0003")


def test_constraints(tmp_path: Path) -> None:
    path = tmp_path / "c.db"
    upgrade_to(path, "0003")
    with sql(path) as c:
        ins = "INSERT INTO experiments (id, created_at, name, drafts_per_niche, start_date, end_date, status) VALUES (?,?,?,?,?,?,?)"
        c.execute(ins, (new_id(), NOW, "ok", 5, "2026-12-01", "2026-12-14", "active"))
        for bad in [
            ("zero", 0, "2026-12-01", "2026-12-02", "active"),
            ("backwards", 5, "2026-12-10", "2026-12-01", "active"),
            ("st", 5, "2026-12-01", "2026-12-02", "won"),
        ]:
            with pytest.raises(sqlite3.IntegrityError):
                c.execute(ins, (new_id(), NOW, *bad))
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO post_metrics (id, created_at, publication_id, captured_at, impressions, entered_by) VALUES (?,?,?,?,?,?)",
                (new_id(), NOW, new_id(), NOW, -1, "human"),
            )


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
    if version != "0002":
        pytest.skip(f"local database at {version}")
    with sql(copy) as c:
        drafts_before = c.execute("SELECT COUNT(*) FROM drafts").fetchone()[0]
    upgrade_to(copy, "0003")
    with sql(copy) as c:
        assert c.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == drafts_before
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    downgrade_to(copy, "0002")
    upgrade_to(copy, "0003")
