"""Migration 0002 against Phase 1 data: upgrade, downgrade, FKs, indexes, FTS, dedupe.

`test_real_phase1_database_copy` runs on a disposable copy of the actual data/lgo.db
when it exists and is still at 0001; the original file is never opened for writing.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lgo.core.config import REPO_ROOT
from lgo.core.ids import new_id
from lgo.db.migrate import downgrade_to, upgrade_to
from lgo.db.models import FTS_TABLES, PHASE1_TABLES, PHASE2_TABLES

NOW = "2026-12-01 08:00:00.000000"


def sql(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def tables(path: Path) -> set[str]:
    with sql(path) as c:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def counts(path: Path, names: frozenset[str]) -> dict[str, int]:
    with sql(path) as c:
        return {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in sorted(names)}


def seed_phase1(path: Path) -> dict[str, str]:
    """A Phase 1 database with rows in every table that has foreign keys."""
    upgrade_to(path, "0001")
    ids = {
        k: new_id()
        for k in ("acc", "src", "item", "idea", "draft", "ver", "claim", "job", "run", "call")
    }
    with sql(path) as c:
        c.execute(
            "INSERT INTO accounts (id, created_at, handle, role) VALUES (?,?,?,?)",
            (ids["acc"], NOW, "your_handle", "own"),
        )
        c.execute(
            "INSERT INTO sources (id, created_at, kind, name, enabled, trust) VALUES (?,?,?,?,?,?)",
            (ids["src"], NOW, "manual_note", "notes", 0, "untrusted"),
        )
        c.execute(
            "INSERT INTO source_items (id, created_at, source_id, account_id, external_id, text, fetched_at, untrusted, content_hash)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                ids["item"],
                NOW,
                ids["src"],
                ids["acc"],
                "e1",
                "SQLite full text search works offline",
                NOW,
                1,
                "h1",
            ),
        )
        c.execute(
            "INSERT INTO ideas (id, created_at, origin, text, needs_evidence, status) VALUES (?,?,?,?,?,?)",
            (ids["idea"], NOW, "manual", "idea text here", 0, "drafted"),
        )
        c.execute(
            "INSERT INTO jobs (id, created_at, kind, payload, status, attempts, max_attempts, run_after) VALUES (?,?,?,?,?,?,?,?)",
            (ids["job"], NOW, "demo_pipeline", "{}", "succeeded", 1, 3, NOW),
        )
        c.execute(
            "INSERT INTO runs (id, created_at, job_id, pipeline, attempt, status, started_at) VALUES (?,?,?,?,?,?,?)",
            (ids["run"], NOW, ids["job"], "demo_pipeline", 1, "succeeded", NOW),
        )
        c.execute(
            "INSERT INTO llm_calls (id, created_at, run_id, provider, provider_kind, model, task, status, attempts, cost_minor, currency, prompt_fingerprint, prompt_chars, transmitted)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ids["call"],
                NOW,
                ids["run"],
                "ollama",
                "local",
                "qwen3:4b",
                "demo_brief",
                "ok",
                1,
                0,
                "INR",
                "abcd",
                10,
                1,
            ),
        )
        c.execute(
            "INSERT INTO drafts (id, created_at, idea_id, writer, status) VALUES (?,?,?,?,?)",
            (ids["draft"], NOW, ids["idea"], "demo_brief", "demo"),
        )
        c.execute(
            "INSERT INTO draft_versions (id, created_at, draft_id, seq, author, text, char_count, llm_call_id) VALUES (?,?,?,?,?,?,?,?)",
            (ids["ver"], NOW, ids["draft"], 1, "provider:ollama", "brief", 5, ids["call"]),
        )
        c.execute(
            "INSERT INTO claims (id, created_at, version_id, text, kind) VALUES (?,?,?,?,?)",
            (ids["claim"], NOW, ids["ver"], "a claim", "fact"),
        )
        c.execute(
            "INSERT INTO claim_checks (id, created_at, claim_id, verdict, evidence_ids, method) VALUES (?,?,?,?,?,?)",
            (new_id(), NOW, ids["claim"], "unverifiable", "[]", "manual"),
        )
    return ids


def assert_upgrade_preserves_and_checks(path: Path) -> None:
    before = counts(path, PHASE1_TABLES)
    upgrade_to(path, "0002")  # env.py raises if foreign_key_check finds violations
    after = counts(path, PHASE1_TABLES)
    assert after == before, "Phase 1 row counts changed during upgrade"
    names = tables(path)
    assert names >= PHASE2_TABLES and set(FTS_TABLES) <= names
    with sql(path) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # FTS rebuilt from rows that existed before the migration
        fts_rows = c.execute("SELECT COUNT(*) FROM source_items_fts").fetchone()[0]
        assert fts_rows == before["source_items"]


def test_upgrade_on_seeded_phase1_db_then_destructive_downgrade(tmp_path: Path) -> None:
    path = tmp_path / "p1.db"
    ids = seed_phase1(path)
    assert_upgrade_preserves_and_checks(path)

    with sql(path) as c:
        hits = c.execute(
            "SELECT rowid FROM source_items_fts WHERE source_items_fts MATCH 'offline'"
        ).fetchall()
        assert len(hits) == 1
        # new defaults applied to existing rows
        assert (
            c.execute("SELECT candidate_no FROM drafts WHERE id=?", (ids["draft"],)).fetchone()[0]
            == 1
        )
        assert (
            c.execute("SELECT origin FROM source_items WHERE id=?", (ids["item"],)).fetchone()[0]
            == "fetched"
        )
        assert c.execute("SELECT tier FROM sources WHERE id=?", (ids["src"],)).fetchone()[0] == 3
        # Phase 2 data that a downgrade will destroy
        c.execute(
            "INSERT INTO profile_facts (id, created_at, kind, text, public_ok, verified) VALUES (?,?,?,?,?,?)",
            (new_id(), NOW, "project", "a verified fact", 1, 1),
        )

    phase1_before = counts(path, PHASE1_TABLES)
    downgrade_to(path, "0001")
    names = tables(path)
    assert not (PHASE2_TABLES & names), "Phase 2 tables must be gone after downgrade"
    assert not any(n.startswith("source_items_fts") for n in names)
    assert counts(path, PHASE1_TABLES) == phase1_before, "Phase 1 rows must survive downgrade"
    with sql(path) as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
        assert "idempotency_key" not in cols
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []

    # and forward again
    upgrade_to(path, "0002")
    with sql(path) as c:
        assert (
            c.execute("SELECT COUNT(*) FROM profile_facts").fetchone()[0] == 0
        )  # lost, as documented


def test_real_phase1_database_copy(tmp_path: Path) -> None:
    real = REPO_ROOT / "data" / "lgo.db"
    if not real.exists():
        pytest.skip("no local data/lgo.db")
    src = sqlite3.connect(f"file:{real.as_posix()}?mode=ro", uri=True)
    try:
        version = src.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        copy = tmp_path / "real-copy.db"
        dst = sqlite3.connect(copy)
        src.backup(dst)  # consistent snapshot incl. WAL contents
        dst.close()
    finally:
        src.close()
    if version != "0001":
        pytest.skip(f"local database already at {version}")
    assert_upgrade_preserves_and_checks(copy)
    downgrade_to(copy, "0001")
    upgrade_to(copy, "0002")


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "head.db"
    upgrade_to(path, "0002")
    return path


def test_imports_dedupe_per_kind(db: Path) -> None:
    with sql(db) as c:
        c.execute(
            "INSERT INTO imports (id, created_at, kind, content_hash, row_count, actor) VALUES (?,?,?,?,?,?)",
            (new_id(), NOW, "x_archive", "H", 5, "human"),
        )
        # same file again as the same kind: rejected (caller treats as already imported)
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO imports (id, created_at, kind, content_hash, row_count, actor) VALUES (?,?,?,?,?,?)",
                (new_id(), NOW, "x_archive", "H", 5, "human"),
            )
        # same content as a different kind: kept
        c.execute(
            "INSERT INTO imports (id, created_at, kind, content_hash, row_count, actor) VALUES (?,?,?,?,?,?)",
            (new_id(), NOW, "reference", "H", 5, "human"),
        )
        assert c.execute("SELECT COUNT(*) FROM imports WHERE content_hash='H'").fetchone()[0] == 2


def test_job_idempotency_key_unique(db: Path) -> None:
    with sql(db) as c:
        row = (NOW, "demo_pipeline", "{}", "queued", 0, 3, NOW, "sched:2026-12-01")
        c.execute(
            "INSERT INTO jobs (id, created_at, kind, payload, status, attempts, max_attempts, run_after, idempotency_key) VALUES (?,?,?,?,?,?,?,?,?)",
            (new_id(), *row),
        )
        cur = c.execute(
            "INSERT OR IGNORE INTO jobs (id, created_at, kind, payload, status, attempts, max_attempts, run_after, idempotency_key) VALUES (?,?,?,?,?,?,?,?,?)",
            (new_id(), *row),
        )
        assert cur.rowcount == 0
        # NULL keys (manual jobs) are not constrained
        for _ in range(2):
            c.execute(
                "INSERT INTO jobs (id, created_at, kind, payload, status, attempts, max_attempts, run_after) VALUES (?,?,?,?,?,?,?,?)",
                (new_id(), *row[:-1]),
            )


def test_run_step_done_at_most_once_per_job(db: Path) -> None:
    job, run = new_id(), new_id()
    with sql(db) as c:
        c.execute(
            "INSERT INTO jobs (id, created_at, kind, payload, status, attempts, max_attempts, run_after) VALUES (?,?,?,?,?,?,?,?)",
            (job, NOW, "demo_pipeline", "{}", "running", 1, 3, NOW),
        )
        c.execute(
            "INSERT INTO runs (id, created_at, job_id, pipeline, attempt, status, started_at) VALUES (?,?,?,?,?,?,?)",
            (run, NOW, job, "p", 1, "running", NOW),
        )
        ins = "INSERT INTO run_steps (id, created_at, job_id, run_id, step, status, started_at) VALUES (?,?,?,?,?,?,?)"
        c.execute(ins, (new_id(), NOW, job, run, "fetch", "failed", NOW))
        c.execute(
            ins, (new_id(), NOW, job, run, "fetch", "failed", NOW)
        )  # retries may fail repeatedly
        c.execute(ins, (new_id(), NOW, job, run, "fetch", "done", NOW))
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(ins, (new_id(), NOW, job, run, "fetch", "done", NOW))


def test_fts_triggers_stay_in_sync(db: Path) -> None:
    src, item = new_id(), new_id()
    with sql(db) as c:
        c.execute(
            "INSERT INTO sources (id, created_at, kind, name, enabled, trust) VALUES (?,?,?,?,?,?)",
            (src, NOW, "rss", "feed", 1, "untrusted"),
        )
        c.execute(
            "INSERT INTO source_items (id, created_at, source_id, external_id, text, fetched_at, untrusted, content_hash) VALUES (?,?,?,?,?,?,?,?)",
            (item, NOW, src, "x1", "transformers need attention", NOW, 1, "h"),
        )
        match = "SELECT COUNT(*) FROM source_items_fts WHERE source_items_fts MATCH ?"
        assert c.execute(match, ("attention",)).fetchone()[0] == 1
        c.execute("UPDATE source_items SET text='diffusion models' WHERE id=?", (item,))
        assert c.execute(match, ("attention",)).fetchone()[0] == 0
        assert c.execute(match, ("diffusion",)).fetchone()[0] == 1
        c.execute("DELETE FROM source_items WHERE id=?", (item,))
        assert c.execute(match, ("diffusion",)).fetchone()[0] == 0


def test_claim_evidence_requires_exactly_one_reference(db: Path) -> None:
    with sql(db) as c, pytest.raises(sqlite3.IntegrityError):
        c.execute(
            "INSERT INTO claim_evidence (id, created_at, claim_id, quote) VALUES (?,?,?,?)",
            (new_id(), NOW, new_id(), "q"),
        )


def test_schedule_constraints(db: Path) -> None:
    ins = "INSERT INTO schedules (id, created_at, name, job_kind, interval_minutes, daily_at_ist, enabled, daily_cap) VALUES (?,?,?,?,?,?,?,?)"
    with sql(db) as c:
        c.execute(ins, (new_id(), NOW, "ok", "research", 60, None, 0, 4))
        for bad in [
            ("too-fast", 5, None, 1),
            ("both", 60, "09:00", 1),
            ("neither", None, None, 1),
            ("cap", 60, None, 500),
        ]:
            with pytest.raises(sqlite3.IntegrityError):
                c.execute(ins, (new_id(), NOW, bad[0], "research", bad[1], bad[2], 0, bad[3]))


def test_expected_indexes_exist(db: Path) -> None:
    with sql(db) as c:
        idx = {
            r[1]: r
            for r in c.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE type='index'"
            )
        }
    for name in (
        "uq_run_steps_done_per_job",
        "ix_source_fetches_source_id",
        "ix_evidence_snippets_source_item_id",
        "ix_claim_evidence_claim_id",
        "ix_eval_examples_dataset_id",
        "ix_eval_results_run_id",
    ):
        assert name in idx, f"missing index {name}"
    # unique constraints show up as autoindexes
    autos = [
        n
        for n in idx
        if n.startswith("sqlite_autoindex_jobs") or n.startswith("sqlite_autoindex_imports")
    ]
    assert autos
