"""Stable, sortable identifiers (ULIDs as 26-character strings)."""

from __future__ import annotations

from ulid import ULID


def new_id() -> str:
    return str(ULID())
