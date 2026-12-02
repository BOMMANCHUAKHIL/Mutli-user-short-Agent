
"""Fernet encryption utilities.

The same MASTER_ENCRYPTION_KEY must be used by the app
and GitHub Actions workers.

Never regenerate this key after credentials have been encrypted.
"""

import os
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken


def _find_key():
    """Find the existing master encryption key."""
    for name in ("MASTER_ENCRYPTION_KEY", "ENCRYPTION_KEY"):
        value = os.environ.get(name)
        if value and value.strip():
            return value.strip()

    try:
        import streamlit as st

        for name in ("MASTER_ENCRYPTION_KEY", "ENCRYPTION_KEY"):
            value = st.secrets.get(name)
            if value and str(value).strip():
                return str(value).strip()
    except Exception:
        pass

    return None


@lru_cache(maxsize=1)
def _fernet():
    """Create and cache the Fernet instance."""
    key = _find_key()

    if not key:
        raise RuntimeError(
            "Encryption key missing. Set MASTER_ENCRYPTION_KEY "
            "in GitHub Actions secrets or Streamlit secrets."
        )

    try:
        return Fernet(key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "Invalid MASTER_ENCRYPTION_KEY. The configured key "
            "must be the original valid Fernet key."
        ) from exc


def encrypt_key(plain):
    """Encrypt a plain-text API key."""
    if not plain:
        return None

    return _fernet().encrypt(
        str(plain).encode("utf-8")
    ).decode("utf-8")


def decrypt_key(token):
    """Decrypt an encrypted API key.

    Preserve the existing behavior: invalid encrypted tokens
    return None rather than crashing the entire user cycle.
    """
    if not token:
        return None

    try:
        return _fernet().decrypt(
            token.encode("utf-8")
        ).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None
