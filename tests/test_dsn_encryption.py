from __future__ import annotations

import sqlite3

import pytest

from app.nl2sql import data_platform
from app.nl2sql.secrets import (
    DSN_CIPHERTEXT_PREFIX,
    SecretDecryptionError,
    decrypt_dsn,
    encrypt_dsn,
    is_encrypted_dsn,
)


def test_dsn_is_encrypted_at_rest_and_never_stored_in_plaintext(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_DATA_PLATFORM_DB_PATH", str(tmp_path / "platform.db"))
    monkeypatch.setenv("ATLAS_DSN_MASTER_KEY", "atlas-unit-test-master-key-2026")
    data_platform.init_data_platform()

    secret_dsn = "postgresql://atlas_app_rw:Sup3rS3cretPass!@127.0.0.1:5432/atlas_test"
    registered = data_platform.register_data_source(
        workspace_id="default",
        name="PG Prod Readonly",
        kind="postgresql",
        location="pg-prod",
        dsn=secret_dsn,
        role="admin",
    )
    assert registered["dsn_configured"] is True
    assert registered["dsn_encrypted"] is True
    assert "Sup3rS3cretPass!" not in str(registered)

    # Raw SQLite storage must contain authenticated ciphertext, never plaintext.
    conn = sqlite3.connect(tmp_path / "platform.db")
    try:
        raw_dsn = conn.execute(
            "SELECT dsn FROM data_sources WHERE id = ?", (registered["id"],)
        ).fetchone()[0]
    finally:
        conn.close()
    assert raw_dsn.startswith(DSN_CIPHERTEXT_PREFIX)
    assert "Sup3rS3cretPass!" not in raw_dsn
    assert "postgresql://" not in raw_dsn

    # Internal secret loader decrypts transparently with the active master key.
    loaded = data_platform._source_with_secret(registered["id"])
    assert loaded["_dsn"] == secret_dsn

    # Wrong master key must fail closed rather than returning garbage.
    monkeypatch.setenv("ATLAS_DSN_MASTER_KEY", "wrong-key-must-fail")
    with pytest.raises(SecretDecryptionError):
        data_platform._source_with_secret(registered["id"])


def test_tampered_ciphertext_fails_closed_and_legacy_plaintext_migrates(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_DATA_PLATFORM_DB_PATH", str(tmp_path / "platform.db"))
    monkeypatch.setenv("ATLAS_DSN_KEY_FILE", str(tmp_path / ".dsn_master.key"))
    monkeypatch.delenv("ATLAS_DSN_MASTER_KEY", raising=False)

    token = encrypt_dsn("mysql://atlas_rw:mysecret@127.0.0.1:3306/shop")
    assert is_encrypted_dsn(token)
    assert decrypt_dsn(token) == "mysql://atlas_rw:mysecret@127.0.0.1:3306/shop"

    tampered = token[:-4] + "AAAA"
    with pytest.raises(SecretDecryptionError):
        decrypt_dsn(tampered)

    # Simulate a legacy plaintext row in data_sources and verify init_data_platform migrates it.
    data_platform.init_data_platform()
    conn = sqlite3.connect(tmp_path / "platform.db")
    try:
        conn.execute(
            "INSERT INTO data_sources(id, workspace_id, name, kind, location, dsn, created_at, updated_at) "
            "VALUES ('ds_legacy', 'default', 'Legacy PG', 'postgresql', 'legacy', 'postgresql://u:legacy_pw@127.0.0.1/db', '2025-01-01', '2025-01-01')"
        )
        conn.commit()
    finally:
        conn.close()

    data_platform.init_data_platform()
    conn = sqlite3.connect(tmp_path / "platform.db")
    try:
        migrated = conn.execute("SELECT dsn FROM data_sources WHERE id = 'ds_legacy'").fetchone()[0]
    finally:
        conn.close()
    assert migrated.startswith(DSN_CIPHERTEXT_PREFIX)
    assert "legacy_pw" not in migrated
    assert data_platform._source_with_secret("ds_legacy")["dsn_encrypted"] is True
    assert data_platform._source_with_secret("ds_legacy")["_dsn"] == "postgresql://u:legacy_pw@127.0.0.1/db"
