from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.nl2sql.settings import get_settings


DSN_CIPHERTEXT_PREFIX = "enc:v1:"
_PBKDF2_SALT = b"atlas-bi-dsn-master-key-v1"
_PBKDF2_ITERATIONS = 200_000


class SecretDecryptionError(RuntimeError):
    """Raised when an encrypted DSN cannot be decrypted or authenticated."""


def is_encrypted_dsn(value: str | None) -> bool:
    return bool(value) and str(value).startswith(DSN_CIPHERTEXT_PREFIX)


def _derive_fernet_key(raw: str) -> bytes:
    candidate = raw.strip().encode("utf-8")
    try:
        decoded = base64.urlsafe_b64decode(candidate)
        if len(decoded) == 32:
            return candidate
    except Exception:
        pass
    derived = hashlib.pbkdf2_hmac("sha256", candidate, _PBKDF2_SALT, _PBKDF2_ITERATIONS, dklen=32)
    return base64.urlsafe_b64encode(derived)


def _key_file_path() -> Path:
    override = os.getenv("ATLAS_DSN_KEY_FILE")
    if override:
        return Path(override)
    return get_settings().data_dir / ".dsn_master.key"


def _load_or_create_key() -> bytes:
    env_key = os.getenv("ATLAS_DSN_MASTER_KEY", "").strip()
    if env_key:
        return _derive_fernet_key(env_key)
    path = _key_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        stored = path.read_text(encoding="utf-8").strip()
        if stored:
            return _derive_fernet_key(stored)
    generated = Fernet.generate_key()
    path.write_text(generated.decode("ascii") + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return generated


def encrypt_dsn(plaintext: str) -> str:
    """Encrypt a database DSN with authenticated encryption (Fernet AES+HMAC)."""
    text = str(plaintext or "").strip()
    if not text:
        return ""
    if is_encrypted_dsn(text):
        return text
    token = Fernet(_load_or_create_key()).encrypt(text.encode("utf-8")).decode("ascii")
    return DSN_CIPHERTEXT_PREFIX + token


def decrypt_dsn(stored: str | None) -> str:
    """Decrypt a stored DSN. Fails closed on tampered ciphertext or wrong master key.

    Legacy unencrypted rows (without ``enc:v1:`` prefix) remain readable so
    existing installations can seamlessly migrate to encrypted storage.
    """
    text = str(stored or "").strip()
    if not text:
        return ""
    if not is_encrypted_dsn(text):
        return text
    token = text[len(DSN_CIPHERTEXT_PREFIX):].encode("ascii")
    try:
        return Fernet(_load_or_create_key()).decrypt(token).decode("utf-8")
    except InvalidToken as exc:
        raise SecretDecryptionError(
            "无法解密数据源 DSN：主密钥不匹配或密文已损坏"
        ) from exc
