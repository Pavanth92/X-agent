from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend
from pydantic import ValidationError

from lgo.core.config import ProvidersFile, Settings, load_providers
from lgo.core.ids import new_id
from lgo.core.redact import REDACTED, RedactingFilter, fingerprint, redact
from lgo.core.secrets import SecretUnavailableError, get_secret, has_secret, parse_ref
from lgo.core.time import ensure_utc, format_ist

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_ids_are_unique_and_sortable() -> None:
    ids = [new_id() for _ in range(100)]
    assert len(set(ids)) == 100
    assert all(len(i) == 26 for i in ids)


def test_ist_formatting_from_naive_utc() -> None:
    naive = datetime(2026, 12, 1, 8, 0, 0)  # what SQLite returns
    assert ensure_utc(naive).tzinfo is UTC
    assert format_ist(naive) == "2026-12-01 13:30:00 IST"
    assert format_ist(None) == "—"


@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-abcdefghijklmnopqrstuvwxyz",
        "gsk_abcdefghijklmnopqrstuv",
        "AIzaSyA1234567890abcdefghijklmnopqrstu",
        "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "Bearer abcdefghijklmnop.qrstu",
        "api_key=supersecretvalue",
    ],
)
def test_redact_removes_secrets(secret: str) -> None:
    out = redact(f"calling provider with {secret} now")
    assert secret not in out
    assert REDACTED in out


def test_logging_filter_redacts_args() -> None:
    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1, "key %s", ("gsk_abcdefghijklmnopqrstuv",), None
    )
    RedactingFilter().filter(record)
    assert "gsk_" not in record.getMessage()


def test_fingerprint_is_stable_and_short() -> None:
    assert fingerprint("hello") == fingerprint("hello")
    assert len(fingerprint("hello")) == 16


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


def test_secrets_come_from_keyring_only() -> None:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    try:
        assert not has_secret("keyring:lgo/gemini")
        with pytest.raises(SecretUnavailableError):
            get_secret("keyring:lgo/gemini")
        backend.set_password("lgo", "gemini", "value-123")
        assert get_secret("keyring:lgo/gemini") == "value-123"
    finally:
        keyring.set_keyring(previous)


@pytest.mark.parametrize("ref", ["lgo/gemini", "env:GEMINI", "keyring:lgo", "keyring:/x"])
def test_secret_refs_must_be_keyring(ref: str) -> None:
    with pytest.raises(ValueError):
        parse_ref(ref)


def test_repo_providers_yaml_is_valid_and_cloud_is_off() -> None:
    cfg = load_providers(REPO_ROOT / "config" / "providers.yaml")
    assert cfg.budget.cloud_month_limit_minor == 0
    assert cfg.budget.cloud_day_limit_minor == 0
    for name, provider in cfg.providers.items():
        if provider.kind == "cloud":
            assert not provider.enabled, f"{name} must be disabled in Phase 1"
            assert provider.api_key_ref is None or provider.api_key_ref.startswith("keyring:")


def test_local_provider_must_be_loopback() -> None:
    with pytest.raises(ValidationError):
        ProvidersFile.model_validate(
            {"providers": {"o": {"kind": "local", "base_url": "http://10.0.0.5:11434"}}}
        )


def test_routes_must_reference_known_models() -> None:
    with pytest.raises(ValidationError):
        ProvidersFile.model_validate(
            {"providers": {"fake": {"kind": "fake", "models": {}}}, "routes": {"demo": ["fake:x"]}}
        )


def test_settings_host_is_loopback_only() -> None:
    with pytest.raises(ValidationError):
        Settings(host="0.0.0.0")  # type: ignore[arg-type]
