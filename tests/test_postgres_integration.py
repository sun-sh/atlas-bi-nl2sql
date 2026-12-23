from __future__ import annotations

import os
from urllib.parse import urlparse, urlunparse

import pytest

from app.nl2sql.sql_engine import (
    DBAPIAdapter,
    QueryAdapterError,
    QueryTarget,
    SQLValidationError,
    execute_sql,
)


ADMIN_DSN = os.getenv("ATLAS_TEST_POSTGRES_ADMIN_DSN") or os.getenv("ATLAS_TEST_POSTGRES_DSN", "")
APP_ROLE = "atlas_app_rw"
APP_PASS = "atlas_app_rw_pw"


def _role_dsn(admin_dsn: str, user: str, password: str) -> str:
    parsed = urlparse(admin_dsn)
    netloc = f"{user}:{password}@{parsed.hostname}:{parsed.port or 5432}"
    return urlunparse(parsed._replace(netloc=netloc))


@pytest.mark.skipif(not ADMIN_DSN, reason="ATLAS_TEST_POSTGRES_ADMIN_DSN not set")
def test_postgres_nonsuperuser_read_only_and_timeout_defense_in_depth():
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute(
                """
                CREATE TABLE orders (
                    order_id TEXT PRIMARY KEY,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    paid_amount NUMERIC(12, 2) NOT NULL
                )
                """
            )
            cur.execute(
                """
                INSERT INTO orders (order_id, channel, status, paid_amount)
                VALUES ('o1', 'App', 'paid', 120.50),
                       ('o2', 'Web', 'paid', 80.00)
                """
            )
            cur.execute(
                f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                        CREATE ROLE {APP_ROLE} LOGIN PASSWORD '{APP_PASS}'
                            NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
                    END IF;
                END $$;
                """
            )
            cur.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
            cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE orders TO {APP_ROLE}")

    app_dsn = _role_dsn(ADMIN_DSN, APP_ROLE, APP_PASS)

    # Confirm the business account is genuinely non-superuser with write privileges.
    with psycopg.connect(app_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            assert cur.fetchone()[0] is False

    target = QueryTarget("postgresql", "postgres", dsn=app_dsn)
    result = execute_sql(
        "SELECT o.channel, ROUND(SUM(o.paid_amount), 2) AS sales "
        "FROM orders o WHERE o.status = 'paid' "
        "GROUP BY o.channel ORDER BY sales DESC",
        target=target,
    )
    assert [(row["channel"], float(row["sales"])) for row in result["rows"]] == [
        ("App", 120.5),
        ("Web", 80.0),
    ]

    # Public entrypoint & standalone DBAPIAdapter both reject unsafe SQL before connecting.
    adapter = DBAPIAdapter(app_dsn, "postgres")
    for unsafe_sql in (
        "WITH d AS (DELETE FROM orders RETURNING order_id) SELECT channel FROM orders",
        "DELETE FROM orders",
        "SET default_transaction_read_only = off",
        "BEGIN",
        "SELECT 1; DELETE FROM orders",
    ):
        with pytest.raises(SQLValidationError):
            adapter.execute(unsafe_sql, limit=10, timeout_seconds=5)

    # Defense-in-depth: even bypassing AST validation, the DB session itself blocks writes.
    with pytest.raises(QueryAdapterError, match="read-only"):
        adapter._execute_unchecked(
            "WITH d AS (DELETE FROM orders RETURNING order_id) SELECT channel FROM orders",
            limit=10,
            timeout_seconds=5,
        )
    with pytest.raises(QueryAdapterError, match="read-only"):
        adapter._execute_unchecked("DELETE FROM orders", limit=10, timeout_seconds=5)

    # Real server-side timeout verification via pg_sleep().
    with pytest.raises(TimeoutError, match="查询超过"):
        adapter._execute_unchecked("SELECT pg_sleep(2) AS slept", limit=1, timeout_seconds=0.3)

    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM orders")
            assert cur.fetchone()[0] == 2
