from __future__ import annotations

from pydantic import BaseModel, Field

from app.nl2sql.data_platform import DEFAULT_WORKSPACE


class QueryRequest(BaseModel):
    question: str = Field(min_length=2, max_length=300)
    session_id: str | None = Field(default=None, max_length=64)
    request_id: str | None = Field(default=None, max_length=64)


class SessionCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=40)


class ModelSettingsRequest(BaseModel):
    enabled: bool = False
    provider: str = "custom"
    base_url: str = "https://api.openai.com/v1"
    model: str = ""
    api_key: str | None = None
    clear_api_key: bool = False


class ModelProbeRequest(BaseModel):
    provider: str = "custom"
    base_url: str = "https://api.openai.com/v1"
    model: str = ""
    api_key: str | None = None


class EvaluationTaskCreateRequest(BaseModel):
    label: str | None = Field(default=None, max_length=80)
    workers: int = Field(default=3, ge=1, le=3)
    dataset_id: str = "dataset_v3_100"
    experiment_id: str | None = None
    priority: int = Field(default=5, ge=1, le=9)


class DatasetCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    version: str = Field(default="v1", max_length=40)
    description: str = Field(default="", max_length=240)
    case_ids: list[str] = Field(min_length=1, max_length=500)


class ExperimentCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    dataset_id: str
    hypothesis: str = Field(default="", max_length=240)


class FeedbackCreateRequest(BaseModel):
    task_id: str
    case_id: str
    category: str
    note: str = Field(default="", max_length=500)


class RegressionCandidateApproveRequest(BaseModel):
    candidate_ids: list[str] = Field(min_length=1, max_length=500)
    name: str = Field(min_length=2, max_length=80)
    version: str = Field(default="v1", max_length=40)


class SourceCreateRequest(BaseModel):
    workspace_id: str = DEFAULT_WORKSPACE
    name: str = Field(min_length=2, max_length=80)
    kind: str
    location: str = ""
    sync_mode: str = "snapshot"
    sensitivity: str = "internal"
    schedule_minutes: int = Field(default=0, ge=0, le=10080)
    dsn: str = Field(default="", max_length=2000)


class MetricCreateRequest(BaseModel):
    workspace_id: str = DEFAULT_WORKSPACE
    name: str = Field(min_length=2, max_length=60)
    grain: str = Field(default="", max_length=60)
    definition: str = Field(min_length=1, max_length=500)
    owner: str = Field(default="", max_length=60)
    status: str = "draft"


class QualityRuleCreateRequest(BaseModel):
    workspace_id: str = DEFAULT_WORKSPACE
    source_id: str
    name: str = Field(min_length=2, max_length=80)
    rule_type: str
    table_name: str
    column_name: str = ""
    expression: str = ""
    severity: str = "error"
