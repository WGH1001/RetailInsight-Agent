# -*- coding: utf-8 -*-
"""R02 · FastAPI 请求与响应 Pydantic v2 模型（输入一律 extra='forbid'）。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from core.ast_formula import DerivedColumnSpec, PageReportLayout
from core.auto_sync_scheduler import AutoSyncConfig
from core.llm_gateway import LLMProbeDraft, LLMRuntimeConfigUpdate
from core.nl_view_service import DashboardPageKey, SavedViewSpec
from core.rules_store import RuleProfileConfig


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class UserProfileResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    role: str
    scope_supervisors: list[str] = Field(default_factory=list)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at_iso: str
    user: UserProfileResponse


class UpstreamConnectionUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=8, max_length=256)
    tenant_id: str = Field(default="tenant_a", min_length=1, max_length=64)
    username: str = Field(default="", max_length=64)
    password: str | None = Field(default=None, max_length=256)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    clear_password: bool = False
    default_area_code: str = Field(default="QY1201", min_length=1, max_length=32)
    is_default: bool = True
    is_enabled: bool = True


class UpstreamConnectionProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_name: str | None = Field(default=None, max_length=64)


class WebOperonSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_name: str | None = Field(default=None, max_length=64)
    job_id: str | None = Field(default=None, max_length=96)
    target_month: str | None = Field(default=None, max_length=7)
    area_code: str | None = Field(default=None, max_length=32)
    title: str | None = Field(default=None, max_length=128)
    activate: bool = True
    force_resync: bool = False
    allow_incomplete: bool = False


class SyncSnapshotResponse(BaseModel):
    idempotent_reused: bool
    fallback_keys: list[str] = Field(default_factory=list)
    version: dict[str, Any]


class RuleProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=96)
    config: RuleProfileConfig


class RecomputeSnapshotResponse(BaseModel):
    version_id: str
    store_count: int
    daily_row_count: int
    segment_row_count: int
    parsed_report_count: int
    already_materialized: bool


class UserPreferencesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: str = Field(default="teal", min_length=1, max_length=32)


class RulePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: str | None = Field(default=None, max_length=64)
    config: RuleProfileConfig


class AiBriefGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: str | None = Field(default=None, max_length=64)
    line: str | None = Field(default=None, max_length=32)
    supervisor: str | None = Field(default=None, max_length=64)
    brand: str | None = Field(default=None, max_length=16)
    biz_type: str | None = Field(default=None, max_length=32)
    hide_closed_zero: bool = True
    force_refresh: bool = False
    force_deterministic: bool = False


class NLViewPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=300)
    current_page: DashboardPageKey = "overview"
    version_id: str | None = Field(default=None, max_length=64)
    force_deterministic: bool = False


class SavedViewCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=96)
    page_key: DashboardPageKey
    is_shared: bool = False
    view_spec: SavedViewSpec


class SavedViewUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=96)
    is_shared: bool | None = None
    view_spec: SavedViewSpec | None = None


class ReportLayoutUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: DashboardPageKey
    layout: PageReportLayout


class ReportLayoutResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: DashboardPageKey | None = None


class SharedDerivedUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: DashboardPageKey
    derived_columns: list[DerivedColumnSpec] = Field(default_factory=list, max_length=8)


class FormulaValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: DashboardPageKey
    expression: str = Field(min_length=1, max_length=240)
    digits: int = Field(default=2, ge=0, le=4)
    version_id: str | None = Field(default=None, max_length=64)


class ModelConfigUpdateRequest(LLMRuntimeConfigUpdate):
    model_config = ConfigDict(extra="forbid")


class ModelConfigProbeRequest(LLMProbeDraft):
    model_config = ConfigDict(extra="forbid")


class AdminUserCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=8, max_length=256)
    role: Literal["ADMIN", "ANALYST", "VIEWER"] = "VIEWER"
    scope_supervisors: list[str] = Field(default_factory=list, max_length=64)
    is_active: bool = True


class AdminUserUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    role: Literal["ADMIN", "ANALYST", "VIEWER"] | None = None
    scope_supervisors: list[str] | None = Field(default=None, max_length=64)
    is_active: bool | None = None
    new_password: str | None = Field(default=None, max_length=256)


class AutoSyncConfigUpdateRequest(AutoSyncConfig):
    model_config = ConfigDict(extra="forbid")


class SnapshotDownloadZipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_keys: list[str] | None = Field(default=None, max_length=64)


class SnapshotCleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True


class BatchSyncItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=96)
    target_month: str = Field(default="", max_length=7)
    area_code: str | None = Field(default=None, max_length=32)


class BatchSyncStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[BatchSyncItemRequest] = Field(min_length=1, max_length=60)
    keep_active: bool = True
    connection_name: str | None = Field(default=None, max_length=64)
