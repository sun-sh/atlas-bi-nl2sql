from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping

import sqlglot
from sqlglot import exp


_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


class RLSError(ValueError):
    """Raised when tenant context is invalid or row-level security cannot be applied."""


@dataclass(frozen=True)
class TenantContext:
    """Propagated tenant identity for AST-enforced Row-Level Security (RLS)."""

    tenant_id: str
    tenant_column: str = "tenant_id"
    restricted_tables: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not _TENANT_ID_RE.fullmatch(self.tenant_id or ""):
            raise RLSError("非法租户标识（仅允许字母、数字、点、下划线、短横线，最长 64 字符）")
        if not _IDENTIFIER_RE.fullmatch(self.tenant_column or ""):
            raise RLSError(f"非法租户列名：{self.tenant_column}")


def extract_tenant_context(
    headers: Mapping[str, str] | None,
    *,
    default_column: str = "tenant_id",
    restricted_tables: frozenset[str] | None = None,
) -> TenantContext | None:
    """Extract and validate tenant identity from request headers (`X-Tenant-Id`)."""
    if not headers:
        return None
    normalized = {k.lower(): v for k, v in headers.items()}
    tenant_id = str(normalized.get("x-tenant-id") or "").strip()
    if not tenant_id:
        return None
    tenant_col = str(normalized.get("x-tenant-column") or default_column).strip() or default_column
    return TenantContext(
        tenant_id=tenant_id,
        tenant_column=tenant_col,
        restricted_tables=restricted_tables,
    )


def _should_scope_table(
    table_name: str,
    tenant: TenantContext,
    table_columns: dict[str, set[str]] | None,
) -> bool:
    name = table_name.lower()
    if tenant.restricted_tables is not None:
        return name in {t.lower() for t in tenant.restricted_tables}
    if table_columns is not None:
        cols = table_columns.get(name)
        return cols is not None and tenant.tenant_column.lower() in {c.lower() for c in cols}
    return True


def _tenant_predicate(table_ref: str, tenant: TenantContext) -> exp.EQ:
    return exp.EQ(
        this=exp.column(tenant.tenant_column, table=table_ref),
        expression=exp.Literal.string(tenant.tenant_id),
    )


def enforce_tenant_rls(
    sql: str,
    tenant: TenantContext,
    *,
    dialect: str = "sqlite",
    table_columns: dict[str, set[str]] | None = None,
) -> str:
    """Inject immutable AST-level tenant filters into every SELECT scope.

    Guarantees:
    - Applies to top-level SELECT, CTEs, derived subqueries, and UNION branches.
    - Existing WHERE predicates are parenthesized before ANDing the tenant
      filter so adversarial `OR 1=1` or `WHERE tenant_id = 'other'` clauses
      cannot bypass isolation.
    - For LEFT/FULL OUTER JOINed tenant tables, attaches the tenant filter onto
      the JOIN ON condition so outer-join semantics stay intact without leaking
      other tenants' rows.
    """
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except Exception as exc:
        raise RLSError(f"RLS 解析 SQL 失败：{exc}") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise RLSError("RLS 仅支持单条只读查询")

    root = statements[0]
    cte_names = {cte.alias_or_name.lower() for cte in root.find_all(exp.CTE)}

    for select in root.find_all(exp.Select):
        where_predicates: list[exp.Expression] = []

        from_clause = select.args.get("from_")
        if isinstance(from_clause, exp.From) and isinstance(from_clause.this, exp.Table):
            tbl = from_clause.this
            if tbl.name and tbl.name.lower() not in cte_names:
                if _should_scope_table(tbl.name, tenant, table_columns):
                    ref = tbl.alias or tbl.name
                    where_predicates.append(_tenant_predicate(ref, tenant))

        for join in select.args.get("joins") or ():
            if not isinstance(join, exp.Join) or not isinstance(join.this, exp.Table):
                continue
            tbl = join.this
            if not tbl.name or tbl.name.lower() in cte_names:
                continue
            if not _should_scope_table(tbl.name, tenant, table_columns):
                continue
            ref = tbl.alias or tbl.name
            pred = _tenant_predicate(ref, tenant)
            side = (join.side or "").upper()
            if side in {"LEFT", "FULL"}:
                existing_on = join.args.get("on")
                if existing_on is not None:
                    join.set("on", exp.and_(exp.Paren(this=existing_on), pred))
                else:
                    join.set("on", pred)
            else:
                where_predicates.append(pred)

        if where_predicates:
            combined = where_predicates[0]
            for pred in where_predicates[1:]:
                combined = exp.and_(combined, pred)
            existing_where = select.args.get("where")
            if isinstance(existing_where, exp.Where) and existing_where.this is not None:
                existing_where.set("this", exp.and_(exp.Paren(this=existing_where.this), combined))
            else:
                select.set("where", exp.Where(this=combined))

    return root.sql(dialect=dialect)
