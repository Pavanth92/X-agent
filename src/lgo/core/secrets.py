"""Secrets come only from the OS keyring (Windows Credential Manager on this laptop).

There is no .env loading and no way to pass a key on the command line.
Phase 1 needs no secrets at all; this exists so future cloud adapters have
exactly one place to read keys from.
"""

from __future__ import annotations

import keyring
from keyring.errors import KeyringError

SERVICE = "lgo"
KEYRING_PREFIX = "keyring:"


class SecretUnavailableError(RuntimeError):
    pass


def parse_ref(ref: str) -> tuple[str, str]:
    """`keyring:lgo/gemini` -> ("lgo", "gemini")."""
    if not ref.startswith(KEYRING_PREFIX):
        raise ValueError("secret references must use the form 'keyring:<service>/<name>'")
    body = ref[len(KEYRING_PREFIX) :]
    service, sep, name = body.partition("/")
    if not sep or not service or not name:
        raise ValueError("secret references must use the form 'keyring:<service>/<name>'")
    return service, name


def get_secret(ref: str) -> str:
    service, name = parse_ref(ref)
    try:
        value = keyring.get_password(service, name)
    except KeyringError as exc:  # pragma: no cover - backend specific
        raise SecretUnavailableError(f"keyring backend error for {service}/{name}") from exc
    if not value:
        raise SecretUnavailableError(f"no secret stored for {service}/{name}")
    return value


def has_secret(ref: str) -> bool:
    try:
        get_secret(ref)
    except (SecretUnavailableError, ValueError):
        return False
    return True
