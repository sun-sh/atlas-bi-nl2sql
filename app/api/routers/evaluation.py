from __future__ import annotations

import os
from typing import Callable

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException

from app.api.schemas import (
    DatasetCreateRequest,
    EvaluationTaskCreateRequest,
    ExperimentCreateRequest,
    FeedbackCreateRequest,
    RegressionCandidateApproveRequest,
)
from app.nl2sql.evaluation_tasks import (
    ActiveEvaluationTaskError,
    DatasetNotFound,
    ModelUnavailableError,
    TaskStateError,
    add_feedback,
    approve_regression_candidates,
    cancel_evaluation_task,
    claim_next_evaluation_task,
    compare_evaluation_tasks,
    create_dataset,
    create_evaluation_task,
    create_experiment,
    execute_evaluation_task,
    get_evaluation_task,
    ingest_failed_cases,
    list_datasets,
    list_evaluation_tasks,
    list_experiments,
    list_feedback,
    list_regression_candidates,
    retry_evaluation_task,
)


def build_evaluation_router(
    require_admin: Callable[..., None],
    ensure_db: Callable[[], None],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/evaluation/datasets")
    def evaluation_datasets(_: None = Depends(require_admin)) -> dict:
        return {"datasets": list_datasets()}

    @router.post("/api/evaluation/datasets", status_code=201)
    def create_evaluation_dataset(
        payload: DatasetCreateRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            return create_dataset(**payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/evaluation/experiments")
    def evaluation_experiments(_: None = Depends(require_admin)) -> dict:
        return {"experiments": list_experiments()}

    @router.post("/api/evaluation/experiments", status_code=201)
    def create_evaluation_experiment(
        payload: ExperimentCreateRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            return create_experiment(**payload.model_dump())
        except DatasetNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/evaluation/feedback")
    def evaluation_feedback(
        status: str | None = None, _: None = Depends(require_admin)
    ) -> dict:
        return {"feedback": list_feedback(status)}

    @router.post("/api/evaluation/feedback", status_code=201)
    def create_evaluation_feedback(
        payload: FeedbackCreateRequest, _: None = Depends(require_admin)
    ) -> dict:
        try:
            return add_feedback(**payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/evaluation/tasks/{task_id}/regression-candidates", status_code=201)
    def create_regression_candidates(
        task_id: str, _: None = Depends(require_admin)
    ) -> dict:
        try:
            candidates = ingest_failed_cases(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"candidates": candidates, "count": len(candidates)}

    @router.get("/api/evaluation/regression-candidates")
    def regression_candidates(
        status: str | None = None, _: None = Depends(require_admin)
    ) -> dict:
        return {"candidates": list_regression_candidates(status)}

    @router.post("/api/evaluation/regression-candidates/approve", status_code=201)
    def approve_candidates(
        payload: RegressionCandidateApproveRequest,
        _: None = Depends(require_admin),
    ) -> dict:
        try:
            return approve_regression_candidates(
                payload.candidate_ids,
                name=payload.name,
                version=payload.version,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/evaluation/tasks/{task_id}/cancel")
    def cancel_evaluation(task_id: str, _: None = Depends(require_admin)) -> dict:
        try:
            return cancel_evaluation_task(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TaskStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/evaluation/tasks/{task_id}/retry", status_code=202)
    def retry_evaluation(
        task_id: str,
        background_tasks: BackgroundTasks,
        _: None = Depends(require_admin),
    ) -> dict:
        try:
            task = retry_evaluation_task(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TaskStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        background_tasks.add_task(execute_evaluation_task, task["id"])
        return task

    @router.post("/api/evaluation/queue/claim")
    def claim_evaluation_queue(_: None = Depends(require_admin)) -> dict:
        task = claim_next_evaluation_task()
        return {"task": task, "claimed": bool(task)}

    @router.get("/api/evaluation")
    def evaluation(_: None = Depends(require_admin)) -> dict:
        """Legacy synchronous evaluation; disabled unless explicitly opted in."""
        if os.getenv("ATLAS_ENABLE_SYNC_EVALUATION") != "1":
            raise HTTPException(
                status_code=410,
                detail="同步评测兼容入口已停用，请使用 POST /api/evaluation/tasks",
            )
        from app.nl2sql.evaluation import run_evaluation

        ensure_db()
        return run_evaluation()

    @router.get("/api/evaluation/tasks")
    def evaluation_tasks(limit: int = 20, _: None = Depends(require_admin)) -> dict:
        return list_evaluation_tasks(limit)

    @router.post("/api/evaluation/tasks", status_code=202)
    def start_evaluation_task(
        payload: EvaluationTaskCreateRequest,
        background_tasks: BackgroundTasks,
        _: None = Depends(require_admin),
    ) -> dict:
        try:
            task = create_evaluation_task(
                label=payload.label,
                workers=payload.workers,
                dataset_id=payload.dataset_id,
                experiment_id=payload.experiment_id,
                priority=payload.priority,
            )
        except ModelUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ActiveEvaluationTaskError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except DatasetNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # The explicit id only executes this newly queued task. Other pending
        # tasks are consumed by the queue worker / claim endpoint.
        background_tasks.add_task(execute_evaluation_task, task["id"])
        return task

    @router.get("/api/evaluation/tasks/{task_id}")
    def evaluation_task_detail(task_id: str, _: None = Depends(require_admin)) -> dict:
        task = get_evaluation_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="评测任务不存在")
        return task

    @router.get("/api/evaluation/compare")
    def evaluation_compare(
        baseline: str, candidate: str, _: None = Depends(require_admin)
    ) -> dict:
        try:
            return compare_evaluation_tasks(baseline, candidate)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"评测任务不存在：{exc.args[0]}") from exc

    return router
