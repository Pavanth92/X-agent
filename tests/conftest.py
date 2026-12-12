from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from lgo.db.migrate import upgrade_to_head
from lgo.db.session import make_engine, make_session_factory


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "lgo-test.db"
    upgrade_to_head(path)
    return path


@pytest.fixture
def engine(db_path: Path) -> Iterator[Engine]:
    eng = make_engine(db_path)
    yield eng
    eng.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return make_session_factory(engine)
