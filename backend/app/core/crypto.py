"""Encryption for credentials that workspaces save (their PayPal app secret).

Fernet (AES-128-CBC + HMAC-SHA256) with keys from CREDENTIALS_ENCRYPTION_KEYS.
Keys never live in the database, so a database leak alone does not reveal secrets.
"""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings
from app.core.exceptions import EncryptionNotConfiguredError


class DecryptionError(Exception):
    """The stored value cannot be decrypted with the configured keys."""


def _cipher() -> MultiFernet:
    raw = get_settings().credentials_encryption_keys.get_secret_value()
    keys = [key.strip() for key in raw.split(",") if key.strip()]
    if not keys:
        raise EncryptionNotConfiguredError("Saving credentials is not configured on the server.")
    try:
        return MultiFernet([Fernet(key) for key in keys])
    except ValueError as exc:
        # Never include the key in the message.
        raise EncryptionNotConfiguredError("The server's encryption key is not valid.") from exc


def encrypt_secret(value: str) -> str:
    return _cipher().encrypt(value.encode()).decode()


def decrypt_secret(token: str) -> str:
    try:
        return _cipher().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise DecryptionError("Stored credentials cannot be decrypted with the configured keys.") from exc
