from __future__ import annotations

from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import ensure_utc, utcnow
from lgo.db.migrate import downgrade_to_base, upgrade_to_head
from lgo.db.models import (
    FTS_TABLES,
    PHASE1_TABLES,
    PHASE2_TABLES,
    PHASE22_TABLES,
    PHASE23_TABLES,
    PHASE24_TABLES,
    PHASE25_TABLES,
    PHASE27_TABLES,
    Account,
    Base,
    Draft,
    DraftVersion,
    Idea,
    Job,
    is_fts_object,
)
from lgo.db.session import journal_mode, make_engine


def test_head_has_phase1_and_phase2_tables(engine: Engine) -> None:
    names = set(inspect(engine).get_table_names()) - {"alembic_version"}
    tables = {n for n in names if not is_fts_object(n)}
    assert (
        tables
        == PHASE1_TABLES
        | PHASE2_TABLES
        | PHASE22_TABLES
        | PHASE23_TABLES
        | PHASE24_TABLES
        | PHASE25_TABLES
        | PHASE27_TABLES
    )
    assert set(FTS_TABLES) <= names


def test_wal_mode_enabled(engine: Engine) -> None:
    assert journal_mode(engine).lower() == "wal"


def test_models_match_migrations(engine: Engine) -> None:
    def include(obj, name, type_, reflected, compare_to):
        return not (type_ == "table" and is_fts_object(name))

    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"include_object": include})
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == []


def test_downgrade_and_upgrade_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "rt.db"
    upgrade_to_head(path)
    downgrade_to_base(path)
    eng = make_engine(path)
    assert set(inspect(eng).get_table_names()) <= {"alembic_version"}
    eng.dispose()
    upgrade_to_head(path)


def test_round_trip_and_utc_timestamps(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as s:
        idea = Idea(text="Why my first FastAPI app needed a job queue")
        s.add(idea)
        s.flush()
        draft = Draft(idea_id=idea.id, writer="demo", status="demo")
        s.add(draft)
        s.flush()
        s.add(DraftVersion(draft_id=draft.id, seq=1, author="human", text="x", char_count=1))
        s.commit()
        idea_id = idea.id

    with session_factory() as s:
        loaded = s.get(Idea, idea_id)
        assert loaded is not None
        assert len(loaded.id) == 26
        assert abs((ensure_utc(loaded.created_at) - utcnow()).total_seconds()) < 60


def test_check_constraints_enforced(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as s:
        s.add(Account(handle="someone", role="admin"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_foreign_keys_enforced(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as s:
        s.add(Draft(idea_id="01NOTANIDEA0000000000000000"[:26], writer="x", status="demo"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_job_defaults(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as s:
        job = Job(kind="demo_pipeline", payload={"idea_id": "x"})
        s.add(job)
        s.commit()
        assert job.status == "queued"
        assert job.attempts == 0
        assert job.max_attempts == 3
