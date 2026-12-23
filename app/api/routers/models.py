from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException

from app.api.schemas import ModelProbeRequest, ModelSettingsRequest
from app.nl2sql.model_config import (
    ModelConfigurationError,
    candidate_config,
    get_model_config,
    model_error_message,
    save_model_config,
    test_model_chat,
)


def build_models_router(
    require_admin: Callable[..., None],
    get_available_models: Callable[[], Callable[[Any], list[str]]],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/model/config")
    def model_config(_: None = Depends(require_admin)) -> dict:
        return get_model_config().public()

    @router.put("/api/model/config")
    def update_model_config(
        payload: ModelSettingsRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            saved = save_model_config(**payload.model_dump())
            return saved.public()
        except ModelConfigurationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/model/models")
    def list_models(
        payload: ModelProbeRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            config = candidate_config(**payload.model_dump())
            return {"models": get_available_models()(config)}
        except Exception as exc:
            raise HTTPException(status_code=422, detail=model_error_message(exc)) from exc

    @router.post("/api/model/test")
    def test_model(
        payload: ModelProbeRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            config = candidate_config(**payload.model_dump())
            reply = test_model_chat(config)
            return {"status": "ok", "reply": reply}
        except Exception as exc:
            raise HTTPException(status_code=422, detail=model_error_message(exc)) from exc

    return router
