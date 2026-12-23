from __future__ import annotations

import os

import pytest

from app.nl2sql.sql_engine import (
    DBAPIAdapter,
    QueryAdapterError,
    QueryTarget,
    SQLValidationError,
    execute_sql,
)


DSN = os.getenv("ATLAS_TEST_POSTGRES_DSN", "")


@pytest.mark.skipif(not DSN, reason="ATLAS_TEST_POSTGRES_DSN not set")
def test_postgres_read_only_defense_in_depth_with_write_privileged_user():
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(DSN, autocommit=True) as conn:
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

    target = QueryTarget("postgresql", "postgres", dsn=DSN)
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

    with pytest.raises(SQLValidationError):
        execute_sql(
            "WITH d AS (DELETE FROM orders RETURNING order_id) SELECT channel FROM orders",
            target=target,
        )

    adapter = DBAPIAdapter(DSN, "postgres")
    with pytest.raises(QueryAdapterError, match="read-only"):
        adapter.execute(
            "WITH d AS (DELETE FROM orders RETURNING order_id) SELECT channel FROM orders",
            limit=10,
            timeout_seconds=5,
        )
    with pytest.raises(QueryAdapterError, match="read-only"):
        adapter.execute("DELETE FROM orders", limit=10, timeout_seconds=5)

    with psycopg.connect(DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM orders")
            assert cur.fetchone()[0] == 2
