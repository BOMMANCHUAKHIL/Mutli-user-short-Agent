
"""Symmetric encryption for user API keys (Fernet)."""

import os

from cryptography.fernet import Fernet, InvalidToken


def _find_key() -> str | bytes | None:
    for name in ("MASTER_ENCRYPTION_KEY", "ENCRYPTION_KEY"):
        value = os.environ.get(name)
        if value and value.strip():
            return value.strip()

    try:
        import streamlit as st

        for name in ("MASTER_ENCRYPTION_KEY", "ENCRYPTION_KEY"):
            if name in st.secrets:
                value = st.secrets[name]
                if value:
                    return value.strip() if isinstance(value, str) else value
    except Exception:
        pass

    return None


def _fernet() -> Fernet:
    key = _find_key()

    if not key:
        raise RuntimeError(
            "Encryption key missing. Configure MASTER_ENCRYPTION_KEY "
            "or ENCRYPTION_KEY."
        )

    try:
        key_bytes = key.encode("utf-8") if isinstance(key, str) else key
        return Fernet(key_bytes)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "Invalid Fernet encryption key. Check MASTER_ENCRYPTION_KEY "
            "and ENCRYPTION_KEY in GitHub Actions and Streamlit secrets."
        ) from exc


def encrypt_key(plain: str | None) -> str | None:
    if not plain:
        return None

    return _fernet().encrypt(plain.encode()).decode()


def decrypt_key(token: str | None) -> str | None:
    if not token:
        return None

    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError(
            "Unable to decrypt stored credential. The encryption key "
            "does not match the key used when this credential was saved."
        ) from exc
