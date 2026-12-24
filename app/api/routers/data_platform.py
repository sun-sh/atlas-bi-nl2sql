from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, Depends, HTTPException

from app.api.schemas import MetricCreateRequest, QualityRuleCreateRequest, SourceCreateRequest
from app.nl2sql.data_assets import data_assets_overview
from app.nl2sql.domains import list_domains
from app.nl2sql.data_platform import (
    DEFAULT_WORKSPACE,
    DataPlatformError,
    DataSourceNotFound,
    PermissionDenied,
    activate_query_source,
    create_metric,
    create_quality_rule,
    create_workspace,
    data_service_query,
    dispatch_due_syncs,
    list_data_sources,
    list_metrics,
    list_quality_rules,
    list_workspaces,
    platform_overview,
    register_data_source,
    run_quality,
    sync_data_source,
)


def build_data_platform_router(require_admin: Callable[..., None]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/data-assets")
    def data_assets() -> dict:
        return data_assets_overview()

    @router.get("/api/domains")
    def semantic_domains() -> dict:
        return {"domains": list_domains()}

    @router.get("/api/data-platform")
    def data_platform(
        workspace_id: str = DEFAULT_WORKSPACE,
        _: None = Depends(require_admin),
    ) -> dict:
        try:
            return platform_overview(workspace_id)
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/data-platform/workspaces")
    def data_platform_workspaces(_: None = Depends(require_admin)) -> dict:
        return {"workspaces": list_workspaces()}

    @router.post("/api/data-platform/workspaces", status_code=201)
    def create_data_workspace(payload: dict, _: None = Depends(require_admin)) -> dict:
        try:
            return create_workspace(
                name=str(payload.get("name", "")),
                description=str(payload.get("description", "")),
            )
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/data-platform/sources")
    def data_platform_sources(
        workspace_id: str = DEFAULT_WORKSPACE,
        _: None = Depends(require_admin),
    ) -> dict:
        return {"sources": list_data_sources(workspace_id)}

    @router.post("/api/data-platform/sources", status_code=201)
    def register_platform_source(
        payload: SourceCreateRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            return register_data_source(**payload.model_dump())
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/data-platform/sources/{source_id}/sync")
    def sync_platform_source(source_id: str, _: None = Depends(require_admin)) -> dict:
        try:
            return sync_data_source(source_id)
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/data-platform/metrics")
    def data_platform_metrics(
        workspace_id: str = DEFAULT_WORKSPACE,
        _: None = Depends(require_admin),
    ) -> dict:
        return {"metrics": list_metrics(workspace_id)}

    @router.post("/api/data-platform/metrics", status_code=201)
    def add_data_platform_metric(
        payload: MetricCreateRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            return create_metric(**payload.model_dump())
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/data-platform/quality-rules")
    def data_platform_quality_rules(
        workspace_id: str = DEFAULT_WORKSPACE,
        _: None = Depends(require_admin),
    ) -> dict:
        return {"rules": list_quality_rules(workspace_id)}

    @router.post("/api/data-platform/quality-rules", status_code=201)
    def add_data_platform_quality_rule(
        payload: QualityRuleCreateRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            return create_quality_rule(**payload.model_dump())
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/data-platform/sources/{source_id}/quality")
    def run_platform_quality(
        source_id: str,
        workspace_id: str = DEFAULT_WORKSPACE,
        _: None = Depends(require_admin),
    ) -> dict:
        try:
            return run_quality(workspace_id, source_id)
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/data-platform/sources/{source_id}/activate")
    def activate_data_source(source_id: str, _: None = Depends(require_admin)) -> dict:
        try:
            return activate_query_source(source_id)
        except DataSourceNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/data-platform/data-service")
    def query_data_service(
        source_id: str,
        table: str,
        limit: int = 100,
        workspace_id: str = DEFAULT_WORKSPACE,
        _: None = Depends(require_admin),
    ) -> dict:
        try:
            return data_service_query(workspace_id, source_id, table, limit=limit)
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DataPlatformError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/data-platform/scheduler/run")
    def run_data_scheduler(_: None = Depends(require_admin)) -> dict:
        try:
            return dispatch_due_syncs()
        except PermissionDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    return router
