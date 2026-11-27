"""Authenticated encryption for integration credentials.

Keys live outside the database (env / Docker secret file). ``MultiFernet`` lets a new key
be prepended for rotation; ``reencrypt`` re-wraps stored ciphertext under the newest key.
"""
from __future__ import annotations

import json

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings


class CredentialError(RuntimeError):
    pass


def _fernet() -> MultiFernet:
    keys = [k.strip() for k in get_settings().credential_keys.split(",") if k.strip()]
    if not keys:
        raise CredentialError("No credential encryption key configured (OPSIQ_CREDENTIAL_KEYS)")
    try:
        return MultiFernet([Fernet(k.encode()) for k in keys])
    except ValueError as e:
        raise CredentialError("OPSIQ_CREDENTIAL_KEYS contains an invalid key") from e


def encrypt_secrets(secrets: dict[str, str]) -> bytes:
    return _fernet().encrypt(json.dumps(secrets, separators=(",", ":")).encode())


def decrypt_secrets(blob: bytes | None) -> dict[str, str]:
    if not blob:
        return {}
    try:
        return json.loads(_fernet().decrypt(bytes(blob)))
    except InvalidToken as e:
        raise CredentialError(
            "Stored credentials cannot be decrypted with the configured keys"
        ) from e


def reencrypt(blob: bytes) -> bytes:
    return _fernet().rotate(bytes(blob))


def generate_key() -> str:
    return Fernet.generate_key().decode()
