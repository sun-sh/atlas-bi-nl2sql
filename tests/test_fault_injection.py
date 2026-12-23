from __future__ import annotations

import sqlite3
import sys
from types import SimpleNamespace

import pytest

from app.nl2sql import session_store, sql_engine
from app.nl2sql.harness import is_cancelled, register_cancel, release_cancel, request_cancel


def test_fault_injection_dbapi_disconnect_redacts_secret_and_closes_cursor_and_conn(monkeypatch):
    state = {"cursor_closed": False, "conn_closed": False}
    secret = "super-secret-pg-pass"
    dsn = f"postgresql://atlas_app:{secret}@db.internal/atlas"

    class DisconnectingCursor:
        def execute(self, sql, params=None):
            if sql.startswith("SELECT"):
                raise RuntimeError(f"server closed the connection unexpectedly using {dsn}")

        def close(self):
            state["cursor_closed"] = True

    class DisconnectingConn:
        def cursor(self):
            return DisconnectingCursor()

        def close(self):
            state["conn_closed"] = True

    monkeypatch.setitem(
        sys.modules,
        "psycopg",
        SimpleNamespace(connect=lambda d, autocommit: DisconnectingConn()),
    )

    with pytest.raises(sql_engine.QueryAdapterError) as exc_info:
        sql_engine.DBAPIAdapter(dsn, "postgres").execute(
            "SELECT 1 AS n", limit=5, timeout_seconds=3
        )

    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)
    assert state["cursor_closed"] is True
    assert state["conn_closed"] is True


def test_fault_injection_session_store_disk_write_failure_rolls_back(monkeypatch, tmp_path):
    db_file = tmp_path / "sessions.db"
    monkeypatch.setenv("ATLAS_SESSION_DB_PATH", str(db_file))
    created = session_store.create_session("fault-test")

    real_connect = sqlite3.connect

    class FailingConn:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def commit(self):
            raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(session_store.sqlite3, "connect", lambda *a, **k: FailingConn(real_connect(*a, **k)))
    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        session_store.create_session("should-fail")

    # Existing session remains intact when the failing write rolls back.
    monkeypatch.setattr(session_store.sqlite3, "connect", real_connect)
    loaded = session_store.get_session(created["id"])
    assert loaded is not None
    assert loaded["title"] == "fault-test"


def test_fault_injection_mid_flight_cancel_stops_adapter_before_connecting(monkeypatch):
    trace_id = "fault-cancel-trace"
    event = register_cancel(trace_id)
    try:
        assert request_cancel(trace_id) is True
        assert is_cancelled(trace_id) is True
        with pytest.raises(sql_engine.QueryCancelled):
            sql_engine.DBAPIAdapter("postgresql://reader:pw@db/atlas", "postgres").execute(
                "SELECT 1 AS n",
                limit=5,
                timeout_seconds=3,
                cancel_trace_id=trace_id,
            )
    finally:
        release_cancel(trace_id, event)
    assert is_cancelled(trace_id) is False
