from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any, Iterator, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, StateGraph

from app.nl2sql import generator
from app.nl2sql.harness import create_run_context, is_cancelled
from app.nl2sql.intent_guard import OUTCOME_ANSWERED, OUTCOME_CLARIFICATION, OUTCOME_UNSUPPORTED, assess_question
from app.nl2sql.model_config import get_model_config
from app.nl2sql.generator import derived_columns_for_plan, generate_llm_repair_sql_result, generate_llm_sql_result, generate_rule_sql
from app.nl2sql.models import QueryPlan, QueryResult, SchemaHit
from app.nl2sql.planner import make_plan
from app.nl2sql.structured_planner import plan_with_llm
from app.nl2sql.result_insight import (
    NarrativeResult,
    build_result_digest,
    narrative_warnings,
    narrate_result,
    rule_narrative,
    validate_narrative,
)
from app.nl2sql.retrieval import HybridSchemaRetriever
from app.nl2sql.rls import TenantContext
from app.nl2sql.settings import get_settings
from app.nl2sql.sql_engine import QueryCancelled, QueryTarget, execute_sql, explain_error, validate_sql


class GraphState(TypedDict, total=False):
    question: str
    retrieval_question: str
    hits: list[SchemaHit]
    plan: QueryPlan
    sql: str
    result: dict[str, Any]
    attempts: list[dict[str, Any]]
    warnings: list[str]
    started: float
    trace_id: str
    run_context: dict[str, Any]
    mode: str
    context: dict[str, Any]
    narrate: bool
    allow_rule_fallback: bool
    force_rule: bool
    narrative: NarrativeResult
    generation_retries: int
    decision: dict[str, Any]
    db_path: str
    query_target: QueryTarget
    tenant: TenantContext | None
    final: QueryResult


_retriever: HybridSchemaRetriever | None = None


def _emit_stage(stage: str) -> None:
    try:
        get_stream_writer()({"stage": stage})
    except RuntimeError:
        pass


def get_retriever() -> HybridSchemaRetriever:
    global _retriever
    if _retriever is None:
        _retriever = HybridSchemaRetriever()
    return _retriever


def _context_retrieval_question(question: str, context: dict[str, Any] | None) -> str:
    if not context:
        return question
    previous = str(context.get("question") or "").strip()
    if not previous:
        return question
    compact_question = question.strip()
    if compact_question == previous or compact_question in previous:
        return previous
    return f"{previous} {compact_question}"


def retrieve_node(state: GraphState) -> GraphState:
    _emit_stage("retrieve")
    retrieval_question = _context_retrieval_question(
        state["question"], state.get("context")
    )
    hits = get_retriever().search(retrieval_question, limit=4)
    return {
        "retrieval_question": retrieval_question,
        "hits": hits,
        "attempts": [],
        "warnings": [],
    }


def _query_reference_date(query_target: QueryTarget | None, db_path: str | None) -> str | None:
    """Read the relative-date anchor from the active database, not the host clock."""
    try:
        target = query_target or QueryTarget(
            "sqlite", "sqlite", Path(db_path) if db_path else get_settings().db_path
        )
        result = execute_sql(
            "SELECT MAX(order_date) AS reference_date FROM orders",
            limit=1,
            target=target,
        )
        rows = result.get("rows") or []
        value = rows[0].get("reference_date") if rows else None
        return str(value)[:10] if value else None
    except Exception:
        return None


def _llm_planning_enabled() -> bool:
    config = get_model_config()
    return bool(config.enabled and config.active)


def plan_node(state: GraphState) -> GraphState:
    # Safety checks always run. In rule mode they also own semantic ambiguity;
    # in LLM mode the validated structured plan owns that decision.
    semantic_checks = state.get("force_rule", False) or not _llm_planning_enabled()
    decision = assess_question(
        state["question"],
        state.get("context"),
        semantic_checks=semantic_checks,
    )
    if not decision.answerable:
        # A clarification/refusal is not an executable query plan. Keep the
        # outcome visible without inventing a default metric or table intent.
        plan = QueryPlan(
            intent="",
            tables=[],
            metrics=[],
            dimensions=[],
            filters=[],
            time_range="",
            chart_type="table",
            notes=["问题在可答性判定阶段停止，未进入 SQL 规划。"],
            outcome=decision.outcome,
            reason_code=decision.reason_code,
            decision=decision.as_dict(),
        )
        return {"plan": plan, "decision": decision.as_dict()}
    _emit_stage("plan")
    reference_date = _query_reference_date(state.get("query_target"), state.get("db_path"))
    warnings = list(state.get("warnings", []))
    plan = None
    if not state.get("force_rule", False):
        plan, planner_error = plan_with_llm(
            state["question"],
            state["hits"],
            state.get("context"),
            reference_date=reference_date,
        )
        if plan is None and planner_error and planner_error != "模型未启用":
            warnings.append("LLM 结构化规划不可用，已回退规则 Planner：" + planner_error)
    if plan is None:
        # The first safety pass intentionally skipped lexical semantic checks
        # to let the validated LLM plan arbitrate ambiguity. If planning falls
        # back, run the complete rule guard before accepting a rule plan.
        if semantic_checks is False:
            decision = assess_question(state["question"], state.get("context"))
            if not decision.answerable:
                plan = QueryPlan(
                    intent="",
                    tables=[],
                    metrics=[],
                    dimensions=[],
                    filters=[],
                    time_range="",
                    chart_type="table",
                    notes=["结构化规划失败，规则语义守卫已停止执行。"],
                    outcome=decision.outcome,
                    reason_code=decision.reason_code,
                    decision=decision.as_dict(),
                )
                plan.context = {"reference_date": reference_date or "", "planner_mode": "rule"}
                return {"plan": plan, "decision": decision.as_dict(), "warnings": warnings}
        plan = make_plan(
            state["question"],
            state["hits"],
            state.get("context"),
            reference_date=reference_date,
        )
        plan.context = {**plan.context, "planner_mode": "rule"}
    # The rule guard is a safety fast path, not an authority over a validated
    # structured plan. A structured clarification/unsupported decision must
    # stop generation even when the lexical guard would have allowed the text.
    if plan.outcome not in (None, OUTCOME_ANSWERED):
        effective_decision = {
            "outcome": plan.outcome,
            "reason_code": plan.reason_code or "structured_planner",
            "message": (plan.notes[0] if plan.notes else "需要补充业务问题。"),
            "suggestions": [],
        }
    elif decision.outcome not in (None, OUTCOME_ANSWERED):
        effective_decision = decision.as_dict()
    else:
        effective_decision = {
            "outcome": OUTCOME_ANSWERED,
            "reason_code": "",
            "message": "",
            "suggestions": [],
        }
    plan.outcome = effective_decision["outcome"]
    plan.reason_code = effective_decision["reason_code"]
    plan.decision = effective_decision
    return {"plan": plan, "decision": effective_decision, "warnings": warnings}


def _unsupported_filter_state(plan: QueryPlan, message: str, warnings: list[str]) -> GraphState:
    decision = {
        "outcome": OUTCOME_UNSUPPORTED,
        "reason_code": "unsupported_filter",
        "message": message,
        "suggestions": [
            "可以按渠道或时间范围查看投放效果，例如：上个月各渠道 ROI",
            "如果要按地区查看销售表现，可以问：华东地区销售额是多少？",
        ],
    }
    plan.outcome = OUTCOME_UNSUPPORTED
    plan.reason_code = "unsupported_filter"
    plan.decision = decision
    return {
        "sql": "",
        "mode": "unsupported",
        "plan": plan,
        "decision": decision,
        "warnings": warnings,
        "generation_retries": 0,
    }


def generate_node(state: GraphState) -> GraphState:
    if state.get("decision", {}).get("outcome") not in (None, OUTCOME_ANSWERED):
        return {"sql": "", "mode": "unsupported", "warnings": [], "generation_retries": 0}
    _emit_stage("generate")
    plan = state["plan"]
    if state.get("force_rule", False):
        warnings = list(state.get("warnings", []))
        try:
            sql = generate_rule_sql(state["question"], plan)
        except ValueError as exc:
            return _unsupported_filter_state(plan, str(exc), warnings)
        warnings.append("评测使用强制规则路径，未调用模型。")
        return {"sql": sql, "mode": "rule", "warnings": warnings, "generation_retries": 0}
    target = state.get("query_target")
    dialect = target.dialect if target else "sqlite"
    sql, llm_error = generate_llm_sql_result(state["question"], plan, dialect=dialect)
    mode = "llm"
    warnings = list(state.get("warnings", []))
    if not sql:
        reason = llm_error or "模型返回空内容"
        retry_count = 0
        if get_settings().max_repair_attempts > 0 and (get_model_config().enabled or not state.get("allow_rule_fallback", True)):
            _emit_stage("repair")
            retry_count = 1
            sql, repair_error = generate_llm_repair_sql_result(
                state["question"], plan, "",
                f"首次SQL未产出：{reason}。重新生成完整SELECT，保留原查询口径。",
                dialect=dialect,
            )
            warnings.append("首次 SQL 为空，已触发模型重试")
            if sql:
                return {
                    "sql": sql, "mode": "llm-repair", "generation_retries": retry_count,
                    "warnings": warnings + ["修复来源：llm-repair"],
                }
        if state.get("allow_rule_fallback", True):
            try:
                sql = generate_rule_sql(state["question"], plan)
            except ValueError as exc:
                return _unsupported_filter_state(plan, str(exc), warnings)
            mode = "rule"
            # A deliberately disabled model is an offline mode, not a runtime
            # failure. Do not present a normal rule-path demo as an error.
            if llm_error and llm_error != "模型未启用":
                warnings.append("模型调用失败，已回退规则 SQL：" + llm_error)
        else:
            warnings.append("模型未生成 SQL，严格模型评测不回退规则：" + reason)
            return {"sql": "", "mode": "model-failed", "warnings": warnings, "generation_retries": retry_count}
        return {"sql": sql, "mode": mode, "warnings": warnings, "generation_retries": retry_count}
    return {"sql": sql, "mode": mode, "warnings": warnings, "generation_retries": 0}


def execute_node(state: GraphState) -> GraphState:
    if state.get("decision", {}).get("outcome") not in (None, OUTCOME_ANSWERED):
        return {"attempts": [], "warnings": []}
    _emit_stage("execute")
    started = time.perf_counter()
    sql = state["sql"]
    attempts = list(state.get("attempts", []))
    warnings = list(state.get("warnings", []))
    try:
        target = state.get("query_target")
        # execute_sql performs the AST validation for this exact target; do not
        # parse the same SQL twice in the workflow.
        result = execute_sql(
            sql,
            cancel_trace_id=state.get("trace_id"),
            db_path=state.get("db_path"),
            target=target,
            tenant=state.get("tenant"),
        )
        safe_sql = result["sql"]
        if result["rows"] and all(
            value is None
            for row in result["rows"]
            for value in row.values()
        ):
            raise ValueError("查询返回全为空的聚合结果；请检查时间、筛选条件和聚合字段")
        attempts.append(
            {
                "attempt": len(attempts) + 1,
                "status": "success",
                "sql": safe_sql,
                "error": None,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
        )
        return {"sql": safe_sql, "result": result, "attempts": attempts, "warnings": warnings}
    except QueryCancelled:
        raise
    except Exception as exc:
        message = explain_error(exc, sql)
        attempts.append(
            {
                "attempt": len(attempts) + 1,
                "status": "failed",
                "sql": sql,
                "error": message,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
        )
        warnings.append(message)
        return {"attempts": attempts, "warnings": warnings}


def repair_node(state: GraphState) -> GraphState:
    _emit_stage("repair")
    plan = state["plan"]
    question = state["question"]
    attempts = state.get("attempts", [])
    last_error = attempts[-1]["error"] if attempts else ""
    if state.get("force_rule", False):
        return {
            "sql": generate_rule_sql(question, plan),
            "mode": "rule-repair",
            "warnings": state.get("warnings", [])
            + [f"第 {len(attempts)} 次执行失败：{last_error}", "修复来源：rule-repair"],
        }
    repaired, repair_error = generate_llm_repair_sql_result(
        question,
        plan,
        state.get("sql", ""),
        last_error,
        dialect=(state.get("query_target").dialect if state.get("query_target") else "sqlite"),
    )
    warning = f"第 {len(attempts)} 次执行失败：{last_error}"
    if repaired:
        sql = repaired
        mode = "llm-repair"
        extra = ["修复来源：" + mode]
    elif state.get("allow_rule_fallback", True):
        sql = generate_rule_sql(question, plan)
        mode = "rule-repair"
        extra = ["修复来源：" + mode]
        if repair_error:
            extra.append("模型修复失败：" + repair_error)
    else:
        sql = ""
        mode = "model-repair-failed"
        extra = ["严格模型评测不回退规则"]
        if repair_error:
            extra.append("模型修复失败：" + repair_error)
    return {
        "sql": sql,
        "mode": mode,
        "warnings": state.get("warnings", []) + [warning, *extra],
    }


def should_repair(state: GraphState) -> str:
    if state.get("decision", {}).get("outcome") not in (None, OUTCOME_ANSWERED):
        return "finalize"
    if state.get("mode") in {"model-failed", "model-repair-failed"}:
        return "finalize"
    result = state.get("result")
    if result is not None:
        return "finish"
    attempts = state.get("attempts", [])
    if len(attempts) + state.get("generation_retries", 0) <= get_settings().max_repair_attempts:
        return "repair"
    return "finalize"


def finalize_node(state: GraphState) -> GraphState:
    _emit_stage("finalize")
    plan = state["plan"]
    decision = state.get("decision") or {}
    if decision.get("outcome") not in (None, OUTCOME_ANSWERED):
        answer = str(decision.get("message") or "当前问题不在可回答范围内。")
        suggestions = list(decision.get("suggestions") or [])
        if suggestions:
            answer += "\n建议：\n" + "\n".join(f"- {item}" for item in suggestions)
        final = QueryResult(
            question=state["question"],
            sql="",
            rows=[],
            columns=[],
            chart_type="table",
            answer=answer,
            plan=plan,
            retrieval=state.get("hits", []),
            attempts=[],
            elapsed_ms=(time.perf_counter() - state["started"]) * 1000,
            mode=("clarification" if decision.get("outcome") == OUTCOME_CLARIFICATION else "unsupported"),
            narrative_model="",
            warnings=[],
            trace_id=state["trace_id"],
            narrative_mode="guard",
            run_context=state.get("run_context", {}),
            outcome=str(decision.get("outcome") or "unsupported"),
            narrative_validation={"passed": True, "errors": [], "warnings": [], "contract": "intent-guard-v1"},
        )
        return {"final": final}
    result = state.get("result") or {"rows": [], "columns": [], "row_count": 0, "truncated": False, "elapsed_ms": 0}
    rows = result.get("rows", [])
    columns = result.get("columns", [])
    execution_succeeded = bool(
        state.get("result")
        and state.get("attempts")
        and state["attempts"][-1].get("status") == "success"
    )
    digest = build_result_digest(
        state["question"],
        plan,
        rows,
        columns,
        int(result.get("row_count", len(rows))),
        bool(result.get("truncated", False)),
    )
    if state.get("narrate", True):
        narrative = narrate_result(state["question"], plan, digest)
    else:
        narrative = NarrativeResult(text=rule_narrative(digest), mode="digest")
    narrative_check = validate_narrative(narrative.text, digest, mode=narrative.mode)
    if narrative.mode == "model" and not narrative_check["passed"]:
        narrative = NarrativeResult(
            text=rule_narrative(digest),
            mode="digest",
            fallback_reason="解读事实校验未通过：" + "；".join(narrative_check["errors"]),
            retries=narrative.retries,
            elapsed_ms=narrative.elapsed_ms,
        )
        narrative_check = validate_narrative(narrative.text, digest, mode="digest")
        narrative_check["fallback_from"] = "model"
    warnings = list(state.get("warnings", [])) + narrative_warnings(narrative)
    mode = state.get("mode", "rule")
    if mode.startswith("rule"):
        warnings.append("当前离线模式使用规则 SQL 生成器；可在模型配置中启用模型生成。")
    if not execution_succeeded:
        warnings.append("查询未成功执行；没有可信数据结果，当前回答不是业务结论。")
        failure = (
            state.get("attempts", [{}])[-1].get("error")
            if state.get("attempts")
            else "查询未成功执行"
        ) or "查询未成功执行"
        narrative = NarrativeResult(
            text=(
                "查询未成功执行，不能给出业务结论。\n"
                f"失败原因：{failure}\n"
                "请检查 SQL 生成、筛选条件或模型配置后重试。"
            ),
            mode="error",
        )
        narrative_check = {
            "passed": True,
            "errors": [],
            "warnings": [],
            "contract": "execution-failure-v1",
        }
    final = QueryResult(
        question=state["question"],
        sql=state.get("sql", ""),
        rows=rows,
        columns=columns,
        chart_type=plan.chart_type,
        answer=narrative.text,
        plan=plan,
        retrieval=state["hits"],
        attempts=state.get("attempts", []),
        elapsed_ms=(time.perf_counter() - state["started"]) * 1000,
        mode=mode,
        warnings=warnings,
        trace_id=state["trace_id"],
        narrative_mode=narrative.mode,
        narrative_model=narrative.model,
        narrative_retries=narrative.retries,
        generation_retries=state.get("generation_retries", 0),
        run_context=state.get("run_context", {}),
        outcome=(
            OUTCOME_ANSWERED
            if execution_succeeded
            else "failed"
        ),
        narrative_validation=narrative_check,
        query_target=state.get("query_target"),
        derived_columns=derived_columns_for_plan(plan),
    )
    return {"final": final}


def build_graph():
    graph = StateGraph(GraphState)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("plan", plan_node)
    graph.add_node("generate", generate_node)
    graph.add_node("execute", execute_node)
    graph.add_node("repair", repair_node)
    graph.add_node("finalize", finalize_node)
    graph.set_entry_point("retrieve")
    graph.add_edge("retrieve", "plan")
    graph.add_edge("plan", "generate")
    graph.add_edge("generate", "execute")
    graph.add_conditional_edges("execute", should_repair, {"finish": "finalize", "repair": "repair", "finalize": "finalize"})
    graph.add_edge("repair", "execute")
    graph.add_edge("finalize", END)
    return graph.compile()


_GRAPH = None


def _initial_state(
    question: str,
    context: dict[str, Any] | None,
    *,
    narrate: bool,
    allow_rule_fallback: bool,
    force_rule: bool,
    trace_id: str | None = None,
    db_path: str | Path | None = None,
    query_target: QueryTarget | None = None,
    tenant: TenantContext | None = None,
) -> GraphState:
    trace_id = trace_id or uuid.uuid4().hex[:12]
    return {
        "question": question.strip(),
        "context": context or {},
        "started": time.perf_counter(),
        "trace_id": trace_id,
        "run_context": create_run_context(
            trace_id=trace_id,
            timeout_seconds=get_settings().query_timeout_seconds,
            max_repair_attempts=get_settings().max_repair_attempts,
            max_result_rows=get_settings().max_rows,
        ).as_dict(),
        "narrate": narrate,
        "allow_rule_fallback": allow_rule_fallback,
        "force_rule": force_rule,
        "db_path": str(db_path) if db_path else "",
        "query_target": query_target,
        "tenant": tenant,
    }


def query_stream_events(
    question: str,
    context: dict[str, Any] | None = None,
    *,
    narrate: bool = False,
    allow_rule_fallback: bool = True,
    force_rule: bool = False,
    trace_id: str | None = None,
    db_path: str | Path | None = None,
    query_target: QueryTarget | None = None,
    tenant: TenantContext | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield graph stage updates followed by the finalized QueryResult."""
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    initial = _initial_state(
        question,
        context,
        narrate=narrate,
        allow_rule_fallback=allow_rule_fallback,
        force_rule=force_rule,
        trace_id=trace_id,
        db_path=db_path,
        query_target=query_target,
        tenant=tenant,
    )
    state: GraphState = {}
    try:
        # LangGraph's default recursion limit is 25. A two-turn evaluation with
        # repair can legitimately exceed that when graph nodes and conditional
        # transitions are both counted. Keep the project's own bounded repair
        # budget authoritative while leaving headroom for graph plumbing.
        for mode, chunk in _GRAPH.stream(
                initial,
                stream_mode=["custom", "updates"],
                config={"recursion_limit": 50},
            ):
            if is_cancelled(initial["trace_id"]):
                yield {"type": "cancelled", "trace_id": initial["trace_id"]}
                return
            if mode == "custom":
                if isinstance(chunk, dict) and chunk.get("stage"):
                    yield {
                        "type": "stage",
                        "node": chunk["stage"],
                        "state": state,
                    }
                continue
            if mode == "updates" and isinstance(chunk, dict):
                for values in chunk.values():
                    if isinstance(values, dict):
                        state.update(values)
    except QueryCancelled:
        yield {"type": "cancelled", "trace_id": initial["trace_id"]}
        return
    yield {"type": "result", "result": state["final"]}


def run_query(
    question: str,
    context: dict[str, Any] | None = None,
    *,
    narrate: bool = True,
    allow_rule_fallback: bool = True,
    force_rule: bool = False,
    trace_id: str | None = None,
    db_path: str | Path | None = None,
    query_target: QueryTarget | None = None,
    tenant: TenantContext | None = None,
) -> QueryResult:
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    initial = _initial_state(
        question,
        context,
        narrate=narrate,
        allow_rule_fallback=allow_rule_fallback,
        force_rule=force_rule,
        trace_id=trace_id,
        db_path=db_path,
        query_target=query_target,
        tenant=tenant,
    )
    state = _GRAPH.invoke(initial)
    return state["final"]
