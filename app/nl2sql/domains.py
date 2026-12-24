from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.nl2sql.rls import TenantContext
from app.nl2sql.semantic import SEMANTIC_PATH
from app.nl2sql.sql_engine import QueryTarget, execute_sql


DOMAINS_DIR = Path(__file__).resolve().parents[1] / "domains"


@dataclass(frozen=True)
class SemanticDomain:
    domain_id: str
    name: str
    description: str
    version: str
    path: Path
    tables: frozenset[str]
    table_columns: dict[str, set[str]]
    sensitive_columns: frozenset[str]
    metrics: tuple[dict[str, Any], ...]
    tenant_column: str | None = None
    restricted_tables: frozenset[str] | None = None

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.domain_id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "tables": sorted(self.tables),
            "metric_count": len(self.metrics),
            "rls_enabled": bool(self.tenant_column),
            "tenant_column": self.tenant_column,
        }


def load_domain_from_path(path: Path, *, default_id: str = "custom") -> SemanticDomain:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"语义定义文件格式无效：{path}")
    domain_meta = data.get("domain") or {}
    domain_id = str(domain_meta.get("id") or default_id)
    name = str(domain_meta.get("name") or domain_id)
    description = str(domain_meta.get("description") or "")
    version = str(data.get("version") or "unknown")

    table_columns: dict[str, set[str]] = {}
    sensitive: set[str] = {str(c).lower() for c in (data.get("sensitive_columns") or ())}
    for table in data.get("tables") or ():
        tname = str(table["name"]).lower()
        cols: set[str] = set()
        for col in table.get("columns") or ():
            cname = str(col["name"]).lower()
            cols.add(cname)
            if str(col.get("sensitivity") or "public").lower() != "public":
                sensitive.add(cname)
        table_columns[tname] = cols

    rls_cfg = data.get("rls") or {}
    tenant_col = str(rls_cfg["tenant_column"]) if rls_cfg.get("tenant_column") else None
    restricted = (
        frozenset(str(t).lower() for t in rls_cfg["restricted_tables"])
        if rls_cfg.get("restricted_tables")
        else None
    )
    metrics = tuple(dict(m) for m in (data.get("metrics") or ()))

    return SemanticDomain(
        domain_id=domain_id,
        name=name,
        description=description,
        version=version,
        path=path,
        tables=frozenset(table_columns.keys()),
        table_columns=table_columns,
        sensitive_columns=frozenset(sensitive),
        metrics=metrics,
        tenant_column=tenant_col,
        restricted_tables=restricted,
    )


@lru_cache(maxsize=16)
def get_domain(domain_id: str = "ecommerce") -> SemanticDomain:
    key = (domain_id or "ecommerce").strip().lower()
    if key == "ecommerce":
        domain = load_domain_from_path(SEMANTIC_PATH, default_id="ecommerce")
        return SemanticDomain(
            domain_id="ecommerce",
            name="电商经营分析（默认）",
            description="五表电商订单、明细、商品、客户与退款分析业务域",
            version=domain.version,
            path=domain.path,
            tables=domain.tables,
            table_columns=domain.table_columns,
            sensitive_columns=domain.sensitive_columns,
            metrics=domain.metrics,
            tenant_column=domain.tenant_column,
            restricted_tables=domain.restricted_tables,
        )
    candidate = DOMAINS_DIR / f"{key}_semantic.yaml"
    if not candidate.exists():
        raise ValueError(f"未知业务域：{domain_id}")
    return load_domain_from_path(candidate, default_id=key)


def list_domains() -> list[dict[str, Any]]:
    domains = [get_domain("ecommerce").summary()]
    if DOMAINS_DIR.exists():
        for path in sorted(DOMAINS_DIR.glob("*_semantic.yaml")):
            key = path.name.removesuffix("_semantic.yaml")
            domains.append(get_domain(key).summary())
    return domains


def execute_domain_sql(
    domain_id: str,
    sql: str,
    *,
    db_path: str | Path | None = None,
    target: QueryTarget | None = None,
    tenant_id: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Validate and execute SQL strictly against a chosen semantic domain + optional tenant RLS."""
    domain = get_domain(domain_id)
    tenant = (
        TenantContext(
            tenant_id=tenant_id,
            tenant_column=domain.tenant_column or "tenant_id",
            restricted_tables=domain.restricted_tables,
        )
        if tenant_id
        else None
    )
    result = execute_sql(
        sql,
        limit=limit,
        db_path=db_path,
        target=target,
        tenant=tenant,
        allowed_tables_override=set(domain.tables),
        sensitive_columns_override=set(domain.sensitive_columns),
        table_columns_override=domain.table_columns,
    )
    result["domain_id"] = domain.domain_id
    return result


def seed_saas_database(db_path: str | Path) -> Path:
    """Create a deterministic multi-tenant B2B SaaS analytics SQLite database."""
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    conn = sqlite3.connect(target)
    try:
        conn.executescript(
            """
            CREATE TABLE saas_accounts (
                account_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                account_name TEXT NOT NULL,
                billing_email TEXT NOT NULL,
                plan_tier TEXT NOT NULL,
                industry TEXT NOT NULL,
                region TEXT NOT NULL,
                created_date TEXT NOT NULL
            );
            CREATE TABLE saas_subscriptions (
                subscription_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                plan_tier TEXT NOT NULL,
                status TEXT NOT NULL,
                mrr_usd REAL NOT NULL,
                seats INTEGER NOT NULL,
                started_date TEXT NOT NULL,
                canceled_date TEXT
            );
            CREATE TABLE saas_invoices (
                invoice_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                subscription_id TEXT NOT NULL,
                billing_month TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                status TEXT NOT NULL,
                paid_date TEXT
            );
            CREATE TABLE saas_usage_events (
                event_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                feature_name TEXT NOT NULL,
                event_date TEXT NOT NULL,
                api_calls INTEGER NOT NULL,
                active_users INTEGER NOT NULL
            );
            """
        )
        conn.executemany(
            "INSERT INTO saas_accounts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("acc_a1", "tenant_alpha", "Acme FinTech", "billing@acme.example", "Enterprise", "FinTech", "APAC", "2025-01-10"),
                ("acc_a2", "tenant_alpha", "Bolt DevTools", "ap@bolt.example", "Pro", "DevTools", "NA", "2025-02-15"),
                ("acc_a3", "tenant_alpha", "Cloud Retail", "finance@cloud.example", "Starter", "Retail", "EMEA", "2025-03-01"),
                ("acc_b1", "tenant_beta", "Beta Health", "pay@beta.example", "Enterprise", "Health", "NA", "2025-01-20"),
                ("acc_b2", "tenant_beta", "Beta Retail", "ops@betaretail.example", "Pro", "Retail", "APAC", "2025-02-05"),
            ],
        )
        conn.executemany(
            "INSERT INTO saas_subscriptions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("sub_a1", "tenant_alpha", "acc_a1", "Enterprise", "active", 5000.0, 50, "2025-01-10", None),
                ("sub_a2", "tenant_alpha", "acc_a2", "Pro", "active", 1500.0, 20, "2025-02-15", None),
                ("sub_a3", "tenant_alpha", "acc_a3", "Starter", "canceled", 400.0, 5, "2025-03-01", "2025-05-01"),
                ("sub_b1", "tenant_beta", "acc_b1", "Enterprise", "active", 8000.0, 80, "2025-01-20", None),
                ("sub_b2", "tenant_beta", "acc_b2", "Pro", "canceled", 1200.0, 15, "2025-02-05", "2025-04-05"),
            ],
        )
        conn.executemany(
            "INSERT INTO saas_invoices VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("inv_a1", "tenant_alpha", "acc_a1", "sub_a1", "2025-05", 5000.0, "paid", "2025-05-03"),
                ("inv_a2", "tenant_alpha", "acc_a2", "sub_a2", "2025-05", 1500.0, "overdue", None),
                ("inv_a3", "tenant_alpha", "acc_a1", "sub_a1", "2025-06", 5000.0, "paid", "2025-06-02"),
                ("inv_b1", "tenant_beta", "acc_b1", "sub_b1", "2025-05", 8000.0, "paid", "2025-05-01"),
                ("inv_b2", "tenant_beta", "acc_b1", "sub_b1", "2025-06", 8000.0, "paid", "2025-06-01"),
            ],
        )
        conn.executemany(
            "INSERT INTO saas_usage_events VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("ev_a1", "tenant_alpha", "acc_a1", "sql_copilot", "2025-06-01", 1200, 42),
                ("ev_a2", "tenant_alpha", "acc_a1", "dashboards", "2025-06-02", 800, 35),
                ("ev_a3", "tenant_alpha", "acc_a2", "sql_copilot", "2025-06-01", 650, 14),
                ("ev_b1", "tenant_beta", "acc_b1", "api_export", "2025-06-01", 9500, 68),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return target
