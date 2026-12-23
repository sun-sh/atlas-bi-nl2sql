from __future__ import annotations

import os
from urllib.parse import unquote, urlparse

import pytest

from app.nl2sql.sql_engine import (
    DBAPIAdapter,
    QueryAdapterError,
    QueryTarget,
    SQLValidationError,
    execute_sql,
)


APP_DSN = os.getenv("ATLAS_TEST_MYSQL_DSN", "")


def _connect_mysql(dsn: str):
    pymysql = pytest.importorskip("pymysql")
    parsed = urlparse(dsn)
    return pymysql.connect(
        host=parsed.hostname or "127.0.0.1",
        port=parsed.port or 3306,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        database=(parsed.path or "/").lstrip("/"),
        autocommit=True,
    )


@pytest.mark.skipif(not APP_DSN, reason="ATLAS_TEST_MYSQL_DSN not set")
def test_mysql_nonroot_read_only_and_timeout_defense_in_depth():
    admin_dsn = os.getenv("ATLAS_TEST_MYSQL_ADMIN_DSN") or APP_DSN
    with _connect_mysql(admin_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute(
                """
                CREATE TABLE orders (
                    order_id VARCHAR(64) PRIMARY KEY,
                    channel VARCHAR(64) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    paid_amount DECIMAL(12, 2) NOT NULL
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

    target = QueryTarget("mysql", "mysql", dsn=APP_DSN)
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

    adapter = DBAPIAdapter(APP_DSN, "mysql")
    for unsafe_sql in (
        "DELETE FROM orders",
        "SET SESSION TRANSACTION READ WRITE",
        "BEGIN",
        "SELECT 1; DELETE FROM orders",
    ):
        with pytest.raises(SQLValidationError):
            adapter.execute(unsafe_sql, limit=10, timeout_seconds=5)

    # Defense-in-depth: even bypassing AST validation, the MySQL session blocks writes.
    with pytest.raises(QueryAdapterError, match="READ ONLY|read-only|1792"):
        adapter._execute_unchecked("DELETE FROM orders", limit=10, timeout_seconds=5)

    # Real server-side timeout verification via SLEEP() on a table scan + MAX_EXECUTION_TIME.
    # MySQL 8 only enforces MAX_EXECUTION_TIME on SELECT queries that read a table.
    with pytest.raises(TimeoutError, match="查询超过"):
        adapter._execute_unchecked(
            "SELECT SLEEP(2) AS slept FROM orders",
            limit=1,
            timeout_seconds=0.3,
        )

    with _connect_mysql(admin_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM orders")
            assert cur.fetchone()[0] == 2
