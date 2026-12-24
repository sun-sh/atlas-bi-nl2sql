from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.nl2sql.domains import execute_domain_sql, get_domain, list_domains, seed_saas_database
from app.nl2sql.rls import RLSError, TenantContext, enforce_tenant_rls, extract_tenant_context
from app.nl2sql.sql_engine import SQLValidationError


@pytest.fixture()
def saas_db(tmp_path):
    return seed_saas_database(tmp_path / "saas.db")


def test_domains_endpoint_and_second_domain_metadata():
    domains = list_domains()
    ids = [d["id"] for d in domains]
    assert "ecommerce" in ids
    assert "saas" in ids

    saas = get_domain("saas")
    assert saas.tables == {"saas_accounts", "saas_subscriptions", "saas_invoices", "saas_usage_events"}
    assert saas.tenant_column == "tenant_id"
    assert "billing_email" in saas.sensitive_columns

    client = TestClient(app)
    resp = client.get("/api/domains")
    assert resp.status_code == 200
    payload = resp.json()
    assert any(d["id"] == "saas" and d["rls_enabled"] is True for d in payload["domains"])


@pytest.mark.parametrize(
    "sql,expected_rows",
    [
        # 1. Active MRR total across all tenants
        ("SELECT ROUND(SUM(mrr_usd), 2) AS total_mrr FROM saas_subscriptions WHERE status = 'active'", [{"total_mrr": 14500.0}]),
        # 2. ARR by plan_tier
        ("SELECT plan_tier, ROUND(SUM(mrr_usd) * 12, 2) AS arr FROM saas_subscriptions WHERE status = 'active' GROUP BY plan_tier ORDER BY arr DESC", [{"plan_tier": "Enterprise", "arr": 156000.0}, {"plan_tier": "Pro", "arr": 18000.0}]),
        # 3. Paid vs overdue invoice totals
        ("SELECT status, ROUND(SUM(amount_usd), 2) AS amt FROM saas_invoices GROUP BY status ORDER BY status", [{"status": "overdue", "amt": 1500.0}, {"status": "paid", "amt": 26000.0}]),
        # 4. Monthly paid invoice trend
        ("SELECT billing_month, ROUND(SUM(amount_usd), 2) AS paid_usd FROM saas_invoices WHERE status = 'paid' GROUP BY billing_month ORDER BY billing_month", [{"billing_month": "2025-05", "paid_usd": 13000.0}, {"billing_month": "2025-06", "paid_usd": 13000.0}]),
        # 5. Churn rate across subscriptions
        ("SELECT ROUND(SUM(CASE WHEN status = 'canceled' THEN 1 ELSE 0 END) * 1.0 / COUNT(*), 2) AS churn_rate FROM saas_subscriptions", [{"churn_rate": 0.4}]),
        # 6. API calls by feature
        ("SELECT feature_name, SUM(api_calls) AS calls FROM saas_usage_events GROUP BY feature_name ORDER BY calls DESC", [{"feature_name": "api_export", "calls": 9500}, {"feature_name": "sql_copilot", "calls": 1850}, {"feature_name": "dashboards", "calls": 800}]),
        # 7. 3-table join: account + subscription + paid invoice sum
        ("SELECT a.account_name, s.plan_tier, ROUND(SUM(i.amount_usd), 2) AS paid_total FROM saas_accounts a JOIN saas_subscriptions s ON a.account_id = s.account_id JOIN saas_invoices i ON s.subscription_id = i.subscription_id WHERE i.status = 'paid' GROUP BY a.account_name, s.plan_tier ORDER BY paid_total DESC", [{"account_name": "Beta Health", "plan_tier": "Enterprise", "paid_total": 16000.0}, {"account_name": "Acme FinTech", "plan_tier": "Enterprise", "paid_total": 10000.0}]),
        # 8. Window ranking by region MRR
        ("SELECT a.region, a.account_name, RANK() OVER (PARTITION BY a.region ORDER BY s.mrr_usd DESC) AS rnk FROM saas_accounts a JOIN saas_subscriptions s ON a.account_id = s.account_id WHERE s.status = 'active' ORDER BY a.region, rnk", [{"region": "APAC", "account_name": "Acme FinTech", "rnk": 1}, {"region": "NA", "account_name": "Beta Health", "rnk": 1}, {"region": "NA", "account_name": "Bolt DevTools", "rnk": 2}]),
        # 9. CTE cohort summary
        ("WITH active_subs AS (SELECT account_id, mrr_usd, seats FROM saas_subscriptions WHERE status = 'active') SELECT COUNT(*) AS cnt, SUM(seats) AS total_seats FROM active_subs", [{"cnt": 3, "total_seats": 150}]),
        # 10. Seats per active account by industry
        ("SELECT a.industry, SUM(s.seats) AS seats FROM saas_accounts a JOIN saas_subscriptions s ON a.account_id = s.account_id WHERE s.status = 'active' GROUP BY a.industry ORDER BY seats DESC", [{"industry": "Health", "seats": 80}, {"industry": "FinTech", "seats": 50}, {"industry": "DevTools", "seats": 20}]),
    ],
)
def test_saas_second_domain_analytical_queries(saas_db, sql, expected_rows):
    res = execute_domain_sql("saas", sql, db_path=saas_db)
    assert res["domain_id"] == "saas"
    assert res["rows"] == expected_rows


def test_cross_domain_and_sensitive_column_isolation(saas_db):
    # E-commerce table must be rejected under SaaS domain
    with pytest.raises(SQLValidationError, match="未授权表"):
        execute_domain_sql("saas", "SELECT COUNT(*) AS cnt FROM orders", db_path=saas_db)

    # SaaS sensitive column `billing_email` must be rejected
    with pytest.raises(SQLValidationError, match="敏感字段"):
        execute_domain_sql("saas", "SELECT account_name, billing_email FROM saas_accounts", db_path=saas_db)

    # Writable CTE must remain blocked on the second domain
    with pytest.raises(SQLValidationError):
        execute_domain_sql(
            "saas",
            "WITH x AS (DELETE FROM saas_invoices) SELECT account_id FROM saas_accounts",
            db_path=saas_db,
        )


def test_tenant_rls_blocks_cross_tenant_leakage_including_or_bypass_and_cte(saas_db):
    # 1. Normal query scoped to tenant_alpha returns ONLY tenant_alpha MRR (5000 + 1500 = 6500), never tenant_beta (8000)
    alpha = execute_domain_sql(
        "saas",
        "SELECT ROUND(SUM(mrr_usd), 2) AS mrr FROM saas_subscriptions WHERE status = 'active'",
        db_path=saas_db,
        tenant_id="tenant_alpha",
    )
    assert alpha["tenant_id"] == "tenant_alpha"
    assert alpha["rows"] == [{"mrr": 6500.0}]

    # 2. Same query scoped to tenant_beta returns ONLY tenant_beta MRR (8000)
    beta = execute_domain_sql(
        "saas",
        "SELECT ROUND(SUM(mrr_usd), 2) AS mrr FROM saas_subscriptions WHERE status = 'active'",
        db_path=saas_db,
        tenant_id="tenant_beta",
    )
    assert beta["rows"] == [{"mrr": 8000.0}]

    # 3. Adversarial OR 1=1 / explicit other-tenant filter cannot escape tenant_alpha
    attack = execute_domain_sql(
        "saas",
        "SELECT account_name FROM saas_accounts WHERE tenant_id = 'tenant_beta' OR 1 = 1 ORDER BY account_name",
        db_path=saas_db,
        tenant_id="tenant_alpha",
    )
    assert [row["account_name"] for row in attack["rows"]] == [
        "Acme FinTech",
        "Bolt DevTools",
        "Cloud Retail",
    ]

    # 4. CTE + LEFT JOIN scoped cleanly to tenant_alpha (no beta rows, outer join preserved for Cloud Retail)
    cte_join = execute_domain_sql(
        "saas",
        "WITH paid AS (SELECT account_id, SUM(amount_usd) AS total FROM saas_invoices WHERE status = 'paid' GROUP BY account_id) "
        "SELECT a.account_name, COALESCE(p.total, 0) AS paid_usd FROM saas_accounts a LEFT JOIN paid p ON a.account_id = p.account_id ORDER BY a.account_name",
        db_path=saas_db,
        tenant_id="tenant_alpha",
    )
    assert cte_join["rows"] == [
        {"account_name": "Acme FinTech", "paid_usd": 10000.0},
        {"account_name": "Bolt DevTools", "paid_usd": 0},
        {"account_name": "Cloud Retail", "paid_usd": 0},
    ]


def test_rls_header_validation_rejects_injection_payloads():
    with pytest.raises(RLSError):
        TenantContext(tenant_id="alpha' OR '1'='1")
    with pytest.raises(RLSError):
        extract_tenant_context({"X-Tenant-Id": "bad; DROP TABLE orders"})

    ctx = extract_tenant_context({"X-Tenant-Id": "tenant_alpha"})
    assert ctx == TenantContext(tenant_id="tenant_alpha")
    rewritten = enforce_tenant_rls(
        "SELECT account_name FROM saas_accounts WHERE region = 'APAC' OR 1=1",
        ctx,
    )
    assert "tenant_alpha" in rewritten

    client = TestClient(app)
    resp = client.post(
        "/api/query",
        json={"question": "本月GMV是多少"},
        headers={"X-Tenant-Id": "bad'tenant"},
    )
    assert resp.status_code == 422
