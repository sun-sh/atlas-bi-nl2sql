from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.api.routers.data_platform import build_data_platform_router
from app.api.routers.evaluation import build_evaluation_router
from app.api.routers.models import build_models_router
from app.api.schemas import QueryRequest, SessionCreateRequest
from app.nl2sql.analytics import overview_metrics
from app.nl2sql.data_platform import active_query_database
from app.nl2sql.harness import is_cancelled, register_cancel, release_cancel, request_cancel
from app.nl2sql.model_config import available_models, get_model_config
from app.nl2sql.model_runtime import snapshot as model_metrics_snapshot
from app.nl2sql.result_insight import (
    NarrativeResult,
    digest_from_result,
    narrate_result,
    narrative_warnings,
    rule_narrative,
    stream_result_narrative,
    validate_narrative,
)
from app.nl2sql.rls import RLSError, TenantContext, extract_tenant_context
from app.nl2sql.runtime_metrics import observe, snapshot as metrics_snapshot
from app.nl2sql.seed import generate_database
from app.nl2sql.session_store import (
    append_turn,
    create_session,
    delete_session,
    get_session,
    list_sessions,
)
from app.nl2sql.settings import get_settings
from app.nl2sql.sql_engine import QueryTarget
from app.nl2sql.workflow import get_retriever, query_stream_events, run_query


ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "app" / "static"
settings = get_settings()

app = FastAPI(title=settings.app_name, version="1.3.0")


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    return response


_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, tuple[float, float]] = {}
_RATE_LIMIT_PER_MINUTE = max(1, int(os.getenv("QUERY_RATE_LIMIT_PER_MINUTE", "30")))
_RATE_BUCKET_LIMIT = 4096


def _check_query_rate(remote_addr: str | None) -> None:
    """Bounded per-process query admission; return 429 instead of silent spending."""
    key = remote_addr or "unknown"
    now = time.monotonic()
    with _RATE_LOCK:
        if key not in _RATE_BUCKETS and len(_RATE_BUCKETS) >= _RATE_BUCKET_LIMIT:
            oldest = min(_RATE_BUCKETS, key=lambda item: _RATE_BUCKETS[item][1])
            _RATE_BUCKETS.pop(oldest, None)
        tokens, last = _RATE_BUCKETS.get(key, (float(_RATE_LIMIT_PER_MINUTE), now))
        tokens = min(_RATE_LIMIT_PER_MINUTE, tokens + (now - last) * (_RATE_LIMIT_PER_MINUTE / 60.0))
        if tokens < 1:
            _RATE_BUCKETS[key] = (tokens, now)
            raise HTTPException(status_code=429, detail="查询请求过于频繁，请稍后再试")
        _RATE_BUCKETS[key] = (tokens - 1, now)


def _require_admin_token(x_admin_token: str | None = Header(default=None)) -> None:
    """Optional operator gate; local default remains open for development."""
    expected = get_settings().admin_api_token
    if not expected:
        return
    if x_admin_token != expected:
        raise HTTPException(status_code=401, detail="需要有效的管理令牌")


def _ensure_default_db() -> None:
    if not settings.db_path.exists():
        generate_database(settings.db_path)


app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.include_router(build_data_platform_router(_require_admin_token))
app.include_router(build_evaluation_router(_require_admin_token, _ensure_default_db))
app.include_router(build_models_router(_require_admin_token, lambda: available_models))


EXAMPLES = [
    "上个月华东地区销售额是多少？",
    "近90天各品类销售额排名",
    "退款率最高的品类是什么？",
    "上个月各渠道 ROI",
    "按日看本月销售额趋势",
    "各渠道客单价",
]


def _prepare_query(payload: QueryRequest) -> tuple[str, str | None, dict, QueryTarget]:
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="问题不能为空")
    session_id = payload.session_id
    session = get_session(session_id) if session_id else None
    if session_id and session is None:
        raise HTTPException(status_code=404, detail="会话不存在或已过期，请新建会话")

    # Resolve this request's database in one place. Only the demo fallback may
    # be created on demand; an explicitly activated source is never replaced.
    fallback_db = active_query_database(settings.workspace_id)
    target = fallback_db["target"]
    if target.path is not None and not target.path.exists():
        if not fallback_db["fallback"]:
            raise HTTPException(status_code=503, detail="当前分析数据源文件不存在，请重新同步或切换数据源")
        generate_database(settings.db_path)

    context: dict = {}
    if session and session.get("turns"):
        latest_turn = session["turns"][-1]
        context = dict(session.get("context") or {})
        context.update({"question": latest_turn.get("question", "")})
    return question, session_id, context, fallback_db["target"]


def _persist_turn(session_id: str | None, question: str, result) -> dict | None:
    if not session_id:
        return None
    updated = append_turn(session_id, question, result)
    if updated is None:
        raise HTTPException(status_code=404, detail="会话不存在或已过期，请新建会话")
    return updated


@app.get("/")
@app.get("/workspace")
@app.get("/overview")
@app.get("/evidence")
@app.get("/evaluation")
@app.get("/models")
@app.get("/data-assets")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict:
    retriever = get_retriever()
    model = get_model_config()
    query_db = active_query_database(settings.workspace_id)
    target = query_db["target"]
    target_available = (
        target.path.exists() if target.path is not None else bool(target.dsn)
    )
    return {
        "status": "ok",
        "database": target_available,
        "query_database": {
            "workspace_id": query_db["workspace_id"],
            "source_id": query_db["source_id"],
            "database": query_db["database"],
            "kind": target.kind,
            "dialect": target.dialect,
            "read_only": query_db["read_only"],
            "fallback": query_db["fallback"],
        },
        "retrieval": retriever.describe(),
        "llm_enabled": model.enabled,
        "llm_active": model.enabled and model.active,
        "model": model.public(),
        "max_repair_attempts": settings.max_repair_attempts,
        "streaming": {"query": True, "stages": True, "narrative": True},
    }


@app.get("/api/metrics")
def runtime_metrics() -> dict:
    return {
        **metrics_snapshot(),
        "model_calls": model_metrics_snapshot(),
    }


@app.get("/api/overview")
def overview() -> dict:
    query_db = active_query_database(settings.workspace_id)
    target = query_db["target"]
    if target.path is not None and not target.path.exists():
        if query_db["fallback"]:
            generate_database(settings.db_path)
        else:
            raise HTTPException(status_code=503, detail="当前分析数据源文件不存在，请重新同步或切换数据源")
    try:
        return overview_metrics(target)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"经营总览读取失败：{exc}") from exc


@app.get("/api/examples")
def examples() -> dict:
    return {"examples": EXAMPLES}


@app.get("/api/sessions")
def sessions(limit: int = 30) -> dict:
    return {"sessions": list_sessions(limit)}


@app.post("/api/sessions")
def create_session_endpoint(payload: SessionCreateRequest) -> dict:
    return create_session(payload.title)


@app.get("/api/sessions/{session_id}")
def session_detail(session_id: str) -> dict:
    session = get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    return session


@app.delete("/api/sessions/{session_id}")
def remove_session(session_id: str) -> dict:
    if not delete_session(session_id):
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    return {"deleted": True, "session_id": session_id}


@app.post("/api/query")
def query(payload: QueryRequest, request: Request) -> dict:
    _check_query_rate(request.client.host if request.client else None)
    started = time.perf_counter()
    error = False
    try:
        try:
            tenant = extract_tenant_context(request.headers)
        except RLSError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        question, session_id, context, query_target = _prepare_query(payload)
        result = run_query(question, context=context, query_target=query_target, tenant=tenant)
        payload_result = result.as_dict()
        payload_result["session_id"] = session_id
        updated = _persist_turn(session_id, question, result)
        if updated is not None:
            payload_result["session"] = updated
        return payload_result
    except HTTPException:
        error = True
        raise
    except Exception as exc:
        error = True
        raise HTTPException(status_code=500, detail=f"查询失败：{exc}") from exc
    finally:
        observe("query", (time.perf_counter() - started) * 1000, error=error)


def _sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


STREAM_STAGE_LABELS = {
    "retrieve": "正在查找相关数据表",
    "plan": "正在解析分析意图",
    "generate": "正在生成 SQL",
    "execute": "正在执行只读查询",
    "repair": "正在修复 SQL 并重试",
    "finalize": "正在校验结果并组织回答",
}


def _stream_stage(node: str, state: dict) -> dict:
    payload = {
        "stage": node,
        "message": STREAM_STAGE_LABELS.get(node, "正在分析"),
    }
    if node == "plan" and state.get("plan") is not None:
        plan = state["plan"]
        payload["time_range"] = plan.time_range
        payload["outcome"] = plan.outcome
        payload["reason_code"] = plan.reason_code
    if node in {"retrieve", "plan"} and state.get("hits"):
        payload["schema_count"] = len(state["hits"])
    if node in {"generate", "repair"} and state.get("mode"):
        payload["sql_mode"] = state["mode"]
    if node == "execute":
        attempts = state.get("attempts") or []
        if attempts:
            payload["attempt"] = attempts[-1].get("attempt")
            payload["attempt_status"] = attempts[-1].get("status")
            if attempts[-1].get("status") == "failed" and attempts[-1].get("error"):
                payload["error"] = attempts[-1]["error"]
    return payload


def _stream_turn(
    question: str,
    session_id: str | None,
    context: dict,
    trace_id: str,
    query_target: QueryTarget,
    request_id: str | None = None,
    tenant: TenantContext | None = None,
) -> Iterator[str]:
    yield _sse(
        "start",
        {
            "session_id": session_id,
            "request_id": request_id,
            "trace_id": trace_id,
            "message": "正在分析问题",
        },
    )
    result = None
    events = query_stream_events(
        question,
        context=context,
        narrate=False,
        trace_id=trace_id,
        query_target=query_target,
        tenant=tenant,
    )
    for event in events:
        state_data = event.get("state") or {}
        if trace_id and is_cancelled(trace_id):
            yield _sse("cancelled", {"message": "查询已取消", "trace_id": trace_id})
            return
        if event.get("type") == "cancelled":
            yield _sse("cancelled", {"message": "查询已取消", "trace_id": trace_id})
            return
        if event.get("type") == "stage":
            yield _sse("status", _stream_stage(event["node"], state_data))
        elif event.get("type") == "result":
            result = event["result"]
    if result is None:
        raise RuntimeError("查询工作流未返回结果")
    yield _sse("result", {"result": result.as_dict(), "session_id": session_id})
    if result.outcome != "answered":
        narrative = {
            "text": result.answer,
            "mode": "guard",
            "model": "",
            "retries": 0,
            "fallback_reason": "",
            "elapsed_ms": 0,
        }
        yield _sse("narrative", narrative)
        updated = _persist_turn(session_id, question, result)
        yield _sse(
            "done",
            {
                "session_id": session_id,
                "session": updated,
                "elapsed_ms": round(result.elapsed_ms, 1),
                "trace_id": result.trace_id,
            },
        )
        return
    digest = digest_from_result(result)
    narrative = None
    sent_thinking = False
    for event in stream_result_narrative(question, result.plan, digest, trace_id=trace_id):
        if trace_id and is_cancelled(trace_id):
            yield _sse("cancelled", {"message": "查询已取消", "trace_id": trace_id})
            return
        if event.get("type") == "cancelled":
            yield _sse("cancelled", {"message": "查询已取消", "trace_id": trace_id})
            return
        if event.get("type") == "delta":
            narrative = None
            yield _sse("delta", {"delta": event.get("delta", "")})
        elif event.get("type") == "reset":
            narrative = None
            yield _sse("reset", {"text": event.get("text", "")})
        elif event.get("type") == "thinking" and not sent_thinking:
            sent_thinking = True
            yield _sse("thinking", {"message": "模型正在组织分析结论"})
        elif event.get("type") == "done":
            narrative = event["narrative"]
    if narrative is None:
        narrative = narrate_result(question, result.plan, digest)
    check = validate_narrative(narrative.text, digest, mode=narrative.mode)
    if narrative.mode == "model" and not check["passed"]:
        narrative = NarrativeResult(
            text=rule_narrative(digest),
            mode="digest",
            fallback_reason="解读事实校验未通过：" + "；".join(check["errors"]),
            retries=narrative.retries,
            elapsed_ms=narrative.elapsed_ms,
        )
        check = validate_narrative(narrative.text, digest, mode="digest")
        check["fallback_from"] = "model"
    result.narrative_validation = check
    if narrative.mode == "model":
        result.answer = narrative.text
        result.narrative_mode = narrative.mode
        result.narrative_model = narrative.model
        result.narrative_retries = narrative.retries
    elif narrative.fallback_reason:
        result.warnings.extend(narrative_warnings(narrative))
    yield _sse("narrative", narrative.as_dict())
    updated = _persist_turn(session_id, question, result)
    yield _sse(
        "done",
        {
            "session_id": session_id,
            "session": updated,
            "elapsed_ms": round(result.elapsed_ms, 1),
            "trace_id": result.trace_id,
        },
    )


@app.post("/api/query/cancel/{trace_id}")
def cancel_query(trace_id: str) -> dict:
    accepted = request_cancel(trace_id)
    return {"cancelled": accepted, "trace_id": trace_id}


@app.post("/api/query/stream")
def query_stream(payload: QueryRequest, request: Request) -> StreamingResponse:
    _check_query_rate(request.client.host if request.client else None)
    started = time.perf_counter()
    error = False
    try:
        try:
            tenant = extract_tenant_context(request.headers)
        except RLSError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        question, session_id, context, query_target = _prepare_query(payload)
    except HTTPException:
        error = True
        raise
    except Exception as exc:
        error = True
        raise HTTPException(status_code=500, detail=f"查询失败：{exc}") from exc
    # request_id is a client correlation/idempotency value, not a cancellation
    # handle. Always allocate a server-owned execution id so retries or
    # duplicate client ids cannot make two streams share cancellation state.
    request_id = payload.request_id
    trace_id = __import__("uuid").uuid4().hex[:12]
    cancel_event = register_cancel(trace_id)

    def stream():
        nonlocal error
        try:
            yield from _stream_turn(
                question,
                session_id,
                context,
                trace_id,
                query_target,
                request_id=request_id,
                tenant=tenant,
            )
        except Exception as exc:
            error = True
            yield _sse("error", {"message": f"查询失败：{exc}", "trace_id": trace_id})
        finally:
            release_cancel(trace_id, cancel_event)
            observe("query_stream", (time.perf_counter() - started) * 1000, error=error)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
