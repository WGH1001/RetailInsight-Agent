# -*- coding: utf-8 -*-
"""R02 · RetailInsight-Agent FastAPI 应用装配与认证/上游拉数/快照路由。"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
import json
import mimetypes
import os
from pathlib import Path
import threading
from typing import Any, Callable, Iterator
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Query, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
import httpx
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from backend.auth import (
    AuthError,
    AuthService,
    AuthenticatedUser,
    PERM_AUDIT_READ,
    PERM_SNAPSHOT_READ,
    PERM_SNAPSHOT_WRITE,
    PERM_UPSTREAM_MANAGE,
    PERM_USER_MANAGE,
    UserConflictError,
    UserManagementError,
    UserNotFoundError,
    assert_permission,
    authenticate_bearer,
)
from backend.schemas import (
    AdminUserCreateRequest,
    AdminUserUpdateRequest,
    AiBriefGenerateRequest,
    AutoSyncConfigUpdateRequest,
    BatchSyncStartRequest,
    ChangePasswordRequest,
    FormulaValidateRequest,
    LoginRequest,
    ModelConfigProbeRequest,
    ModelConfigUpdateRequest,
    NLViewPatchRequest,
    RecomputeSnapshotResponse,
    ReportLayoutResetRequest,
    ReportLayoutUpdateRequest,
    RulePreviewRequest,
    RuleProfileUpdateRequest,
    SavedViewCreateRequest,
    SavedViewUpdateRequest,
    SharedDerivedUpdateRequest,
    SnapshotCleanupRequest,
    SnapshotDownloadZipRequest,
    SyncSnapshotResponse,
    TokenResponse,
    UpstreamConnectionProbeRequest,
    UpstreamConnectionUpsertRequest,
    UserPreferencesUpdateRequest,
    UserProfileResponse,
    WebOperonSyncRequest,
)
from backend.version import APP_VERSION
from core.ai_brief_service import AiBriefNotFoundError, AiBriefService
from core.ast_formula import (
    FormulaValidationError,
    ReportLayoutPermissionError,
    ReportLayoutService,
    evaluate_derived_columns_for_rows,
    evaluate_formula_decimal,
    validate_formula_expression,
)
from core.auto_sync_scheduler import AutoSyncScheduler
from core.db_engine import create_db_engine
from core.db_models import SavedViewORM, UserORM, init_database
from core.etl_pipeline import EtlError, RetailEtlPipeline
from core.excel_reader import ExcelSecurityError
from core.export_excel import (
    ExportPageKind,
    build_dashboard_export_xlsx,
    build_multi_month_trend_export_xlsx,
)
from core.llm_gateway import (
    InnerModelHostForbiddenError,
    LLMGateway,
    LLMGatewayError,
    LLMNotConfiguredError,
    LLMRuntimeConfigError,
    LLMRuntimeConfigStore,
)
from core.metrics_engine import DashboardFilter, MetricsEngine, MetricsNotFoundError, _sort_rows
from core.nl_view_service import (
    DashboardPageKey,
    NLViewService,
    SavedViewNotFoundError,
    SavedViewPermissionError,
    ViewPatchError,
)
from core.report_catalog import EXPECTED_REPORT_COUNT, REPORT_CATALOG
from core.rules_store import RuleNotFoundError, RuleStore
from core.settings import AppSettings
from core.snapshot_service import (
    BatchSyncConflictError,
    SnapshotConflictError,
    SnapshotError,
    SnapshotNotFoundError,
    SnapshotService,
)
from core.weboperon_client import (
    IntegrityMismatchError,
    WebOperonAuthError,
    WebOperonClientError,
)


# PostgreSQL 多 Worker 冷启动 DDL/初始化串行咨询锁固定整数键
STARTUP_DDL_PG_LOCK_KEY = 2026122902
_STARTUP_LOCK_TLS = threading.local()


@contextmanager
def pg_startup_advisory_lock(engine: Engine) -> Iterator[None]:
    """PostgreSQL 多 Worker 启动 DDL/种子初始化串行保护（同线程可重入，SQLite 下无开销透传）。"""
    if engine.dialect.name != "postgresql":
        yield
        return
    scope = str(engine.url)
    depths: dict[str, int] = getattr(_STARTUP_LOCK_TLS, "depths", None)  # type: ignore[assignment]
    if depths is None:
        depths = {}
        _STARTUP_LOCK_TLS.depths = depths
    depth = depths.get(scope, 0) + 1
    depths[scope] = depth
    pg_conn = None
    try:
        if depth == 1:
            pg_conn = engine.connect()
            pg_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": STARTUP_DDL_PG_LOCK_KEY})
            pg_conn.commit()
        yield
    finally:
        if pg_conn is not None:
            try:
                pg_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": STARTUP_DDL_PG_LOCK_KEY})
                pg_conn.commit()
            except Exception:
                pass
            finally:
                pg_conn.close()
        next_depth = depths.get(scope, 1) - 1
        if next_depth <= 0:
            depths.pop(scope, None)
        else:
            depths[scope] = next_depth


def _sanitize_snapshot_for_restricted_scope(ver: dict[str, Any]) -> dict[str, Any]:
    """对受限运营负责人账号脱敏全区汇总销售额（仅保留核对布尔结论与表数计数，不暴露全区具体金额与 area_baselines）。"""
    out = dict(ver)
    recon = ver.get("reconciliation")
    if isinstance(recon, dict):
        clean_recon: dict[str, Any] = {}
        for keep_k in (
            "all_passed",
            "core_sales_exact_match",
            "bi_4406_sales_reference_match",
            "bi_4406_summary_match",
            "bi_4407_summary_match",
            "bi_4104_summary_match",
            "auto_activate_blocked_reason",
            "parsed_ok_count",
            "parsed_failed_count",
            "expected_report_count",
            "missing_report_keys",
            "coupon_4411_checked",
        ):
            if keep_k in recon:
                clean_recon[keep_k] = recon[keep_k]
        fw = recon.get("four_way_sales_wan")
        if isinstance(fw, dict):
            clean_fw: dict[str, Any] = {}
            for fw_k in ("exact_match", "core_exact_match", "all_five_exact_match"):
                if fw_k in fw:
                    clean_fw[fw_k] = fw[fw_k]
            clean_recon["four_way_sales_wan"] = clean_fw
        clean_recon["scope_masked"] = True
        out["reconciliation"] = clean_recon
    return out


def _assert_full_region_scope(user: AuthenticatedUser, detail: str) -> None:
    if user.scope_supervisors:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _attachment_disposition(filename: str) -> str:
    clean = filename.replace("\r", "_").replace("\n", "_").replace('"', "_")
    ascii_fb = "".join(ch if 32 <= ord(ch) < 127 and ch not in '\\/"' else "_" for ch in clean) or "download"
    encoded = quote(clean, safe="")
    return f'attachment; filename="{ascii_fb}"; filename*=UTF-8\'\'{encoded}'


def create_backend_app(
    *,
    settings: AppSettings | None = None,
    engine: Engine | None = None,
    snapshot_service: SnapshotService | None = None,
    llm_gateway: LLMGateway | None = None,
    master_key: str | None = None,
    jwt_secret: str | None = None,
    transport_factory: Callable[[str], httpx.BaseTransport | None] | None = None,
) -> FastAPI:
    cfg = settings or AppSettings.from_env()
    db_engine = engine or create_db_engine(settings=cfg)
    rule_store = RuleStore(engine=db_engine)
    with pg_startup_advisory_lock(db_engine):
        init_database(db_engine)
        rule_store.ensure_default_profile()

    auth_service = AuthService(engine=db_engine, settings=cfg, jwt_secret=jwt_secret)
    etl_pipeline = RetailEtlPipeline(engine=db_engine, settings=cfg)
    snap_service = snapshot_service or SnapshotService(
        engine=db_engine,
        settings=cfg,
        master_key=master_key,
        transport_factory=transport_factory,
        etl_pipeline=etl_pipeline,
    )
    if snap_service._etl_pipeline is None:
        snap_service._etl_pipeline = etl_pipeline
    metrics_engine = MetricsEngine(
        engine=db_engine,
        settings=cfg,
        rule_store=rule_store,
        etl_pipeline=etl_pipeline,
    )
    llm_runtime_store = LLMRuntimeConfigStore(engine=db_engine, settings=cfg, master_key=master_key)
    if llm_gateway is None:
        gateway = LLMGateway(settings=cfg, runtime_config_store=llm_runtime_store)
    else:
        gateway = llm_gateway
        if gateway._runtime_store is None:
            gateway._runtime_store = llm_runtime_store
    ai_brief_service = AiBriefService(
        engine=db_engine,
        metrics_engine=metrics_engine,
        rule_store=rule_store,
        llm_gateway=gateway,
    )
    nl_view_service = NLViewService(
        engine=db_engine,
        metrics_engine=metrics_engine,
        rule_store=rule_store,
        llm_gateway=gateway,
    )
    report_layout_service = ReportLayoutService(engine=db_engine)
    auto_sync_scheduler = AutoSyncScheduler(
        engine=db_engine,
        settings=cfg,
        snapshot_service=snap_service,
        etl_pipeline=etl_pipeline,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        if cfg.auto_sync_background_enabled:
            auto_sync_scheduler.start()
        try:
            yield
        finally:
            auto_sync_scheduler.stop()

    app = FastAPI(title="RetailInsight-Agent", version=APP_VERSION, lifespan=_lifespan)
    cors_env_val = os.environ.get("CORS_ALLOWED_ORIGINS")
    if cors_env_val is None or not cors_env_val.strip():
        cors_env_val = os.environ.get("CORS_ALLOW_ORIGINS")
    cors_raw = (
        cors_env_val
        if cors_env_val is not None and cors_env_val.strip()
        else (
            "http://localhost:5175,http://127.0.0.1:5175,http://localhost:5173,http://127.0.0.1:5173"
            if cfg.model_env.lower() != "prod"
            else ""
        )
    ).strip()
    cors_origins = [x.strip() for x in cors_raw.split(",") if x.strip()]
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.state.settings = cfg
    app.state.engine = db_engine
    app.state.auth_service = auth_service
    app.state.snapshot_service = snap_service
    app.state.rule_store = rule_store
    app.state.etl_pipeline = etl_pipeline
    app.state.metrics_engine = metrics_engine
    app.state.llm_gateway = gateway
    app.state.ai_brief_service = ai_brief_service
    app.state.nl_view_service = nl_view_service
    app.state.report_layout_service = report_layout_service
    app.state.auto_sync_scheduler = auto_sync_scheduler

    # ------------------------------------------------------------------
    # 健康检查
    # ------------------------------------------------------------------
    @app.get("/health")
    def health_check() -> dict[str, Any]:
        try:
            with db_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Database probe failed: {exc}",
            ) from None
        return {
            "status": "ok",
            "database": "ok",
            "db_dialect": db_engine.dialect.name,
            "version": APP_VERSION,
        }

    # ------------------------------------------------------------------
    # 认证与当前用户信息
    # ------------------------------------------------------------------
    @app.post("/api/v1/auth/login", response_model=TokenResponse)
    def login(payload: LoginRequest) -> TokenResponse:
        try:
            user = auth_service.authenticate(payload.username, payload.password)
        except AuthError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from None
        token, exp_iso = auth_service.issue_token(user)
        return TokenResponse(
            access_token=token,
            expires_at_iso=exp_iso,
            user=UserProfileResponse(
                user_id=user.user_id,
                username=user.username,
                display_name=user.display_name,
                role=user.role,
                scope_supervisors=list(user.scope_supervisors),
            ),
        )

    @app.get("/api/v1/auth/me", response_model=UserProfileResponse)
    def get_me(user: AuthenticatedUser = Depends(authenticate_bearer)) -> UserProfileResponse:
        return UserProfileResponse(
            user_id=user.user_id,
            username=user.username,
            display_name=user.display_name,
            role=user.role,
            scope_supervisors=list(user.scope_supervisors),
        )

    @app.post("/api/v1/auth/change-password")
    def change_own_password(
        payload: ChangePasswordRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        try:
            auth_service.change_password(
                user.user_id,
                old_password=payload.old_password,
                new_password=payload.new_password,
                actor_role=user.role,
            )
            return {"ok": True, "message": "密码修改成功，下次登录请使用新密码。"}
        except AuthError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
        except UserManagementError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    @app.get("/api/v1/auth/preferences")
    def get_preferences(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        with Session(db_engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user.user_id)).scalar_one_or_none()
            prefs = json.loads((row.preferences_json if row else "{}") or "{}")
            return {"preferences": prefs}

    @app.put("/api/v1/auth/preferences")
    def update_preferences(
        payload: UserPreferencesUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        with Session(db_engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user.user_id)).scalar_one_or_none()
            if row is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            prefs = json.loads(row.preferences_json or "{}")
            prefs["theme"] = payload.theme
            row.preferences_json = json.dumps(prefs, ensure_ascii=False)
            session.commit()
            return {"preferences": prefs}

    # ------------------------------------------------------------------
    # R09 · 管理员账号与运营负责人行级权限管理（仅 ADMIN 可操作，零密码回显）
    # ------------------------------------------------------------------
    @app.get("/api/v1/admin/users")
    def list_admin_users(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_USER_MANAGE)
        return {
            "users": auth_service.list_users(),
            "available_supervisors": metrics_engine.list_known_supervisors(),
        }

    @app.post("/api/v1/admin/users", status_code=status.HTTP_201_CREATED)
    def create_admin_user(
        payload: AdminUserCreateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_USER_MANAGE)
        try:
            created = auth_service.create_user(
                username=payload.username,
                display_name=payload.display_name,
                password=payload.password,
                role=payload.role,
                scope_supervisors=payload.scope_supervisors,
                is_active=payload.is_active,
                actor_username=user.username,
                actor_role=user.role,
            )
            return {"user": created}
        except UserConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
        except UserManagementError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    @app.put("/api/v1/admin/users/{user_id}")
    def update_admin_user(
        user_id: int,
        payload: AdminUserUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_USER_MANAGE)
        try:
            updated = auth_service.update_user(
                user_id,
                display_name=payload.display_name,
                role=payload.role,
                scope_supervisors=payload.scope_supervisors,
                is_active=payload.is_active,
                new_password=payload.new_password,
                actor_username=user.username,
                actor_role=user.role,
            )
            return {"user": updated}
        except UserNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except UserConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
        except UserManagementError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    # ------------------------------------------------------------------
    # 24 表标准目录
    # ------------------------------------------------------------------
    @app.get("/api/v1/catalog/reports")
    def get_report_catalog(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return {
            "total": EXPECTED_REPORT_COUNT,
            "reports": [
                {
                    "report_key": item.report_key,
                    "name": item.name,
                    "system": item.system,
                    "period": item.period,
                    "area_policy": item.area_policy,
                    "file_ext": item.file_ext,
                    "contains_pii": item.contains_pii,
                    "optional": item.optional,
                    "description": item.description,
                }
                for item in REPORT_CATALOG
            ],
        }

    # ------------------------------------------------------------------
    # 上游 WebOperon 连接管理（写仅 ADMIN，读/探测 ADMIN+ANALYST）
    # ------------------------------------------------------------------
    @app.get("/api/v1/upstream/connections")
    def list_upstream_connections(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        return {"connections": snap_service.list_upstream_connections()}

    @app.put("/api/v1/upstream/connections")
    def upsert_upstream_connection(
        payload: UpstreamConnectionUpsertRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_UPSTREAM_MANAGE)
        try:
            conn = snap_service.upsert_upstream_connection(
                name=payload.name,
                base_url=payload.base_url,
                tenant_id=payload.tenant_id,
                username=payload.username,
                password=payload.password,
                api_key=payload.api_key,
                clear_api_key=payload.clear_api_key,
                clear_password=payload.clear_password,
                default_area_code=payload.default_area_code,
                is_default=payload.is_default,
                is_enabled=payload.is_enabled,
                actor_username=user.username,
                actor_role=user.role,
            )
            return {"connection": conn}
        except SnapshotError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    @app.post("/api/v1/upstream/connections/probe")
    def probe_upstream_connection(
        payload: UpstreamConnectionProbeRequest = Body(default_factory=UpstreamConnectionProbeRequest),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        try:
            return snap_service.probe_upstream_connection(connection_name=payload.connection_name)
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except WebOperonAuthError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from None
        except WebOperonClientError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from None

    @app.get("/api/v1/upstream/available-months")
    def list_upstream_available_months(
        connection_name: str | None = Query(default=None),
        area_code: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        try:
            return snap_service.list_upstream_available_months(
                connection_name=connection_name,
                area_code=area_code,
                limit=limit,
            )
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except WebOperonAuthError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from None
        except WebOperonClientError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from None

    # ------------------------------------------------------------------
    # R09 · 上游自动轮询拉数调度配置与手动立即触发
    # ------------------------------------------------------------------
    @app.get("/api/v1/upstream/auto-sync")
    def get_upstream_auto_sync(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return auto_sync_scheduler.get_status(role=user.role)

    @app.put("/api/v1/upstream/auto-sync")
    def update_upstream_auto_sync(
        payload: AutoSyncConfigUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_UPSTREAM_MANAGE)
        return auto_sync_scheduler.update_config(
            payload,
            actor_username=user.username,
            actor_role=user.role,
        )

    @app.post("/api/v1/upstream/auto-sync/run-now")
    def run_upstream_auto_sync_now(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        run_res = auto_sync_scheduler.run_once(
            manual=True,
            actor_username=user.username,
            actor_role=user.role,
        )
        return {
            "run": run_res,
            "status": auto_sync_scheduler.get_status(role=user.role),
        }

    # ------------------------------------------------------------------
    # 跨机拉数 & 手动 ZIP / 单表上传 & 版本快照生命周期
    # ------------------------------------------------------------------
    @app.post("/api/v1/snapshots/sync", response_model=SyncSnapshotResponse, status_code=status.HTTP_201_CREATED)
    def sync_from_weboperon(
        payload: WebOperonSyncRequest = Body(default_factory=WebOperonSyncRequest),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> SyncSnapshotResponse:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        try:
            outcome = snap_service.sync_from_weboperon(
                connection_name=payload.connection_name,
                job_id=payload.job_id,
                target_month=payload.target_month,
                area_code=payload.area_code,
                title=payload.title,
                activate=payload.activate,
                force_resync=payload.force_resync,
                allow_incomplete=payload.allow_incomplete,
                actor_username=user.username,
                actor_role=user.role,
            )
            return SyncSnapshotResponse(
                idempotent_reused=outcome.idempotent_reused,
                fallback_keys=list(outcome.fallback_keys),
                version=outcome.version,
            )
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except IntegrityMismatchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except WebOperonClientError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from None

    @app.post("/api/v1/snapshots/batch-sync", status_code=status.HTTP_202_ACCEPTED)
    def start_batch_sync(
        payload: BatchSyncStartRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> Any:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        if user.scope_supervisors:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前账号仅限指定运营负责人数据范围，无权发起全区批量同步。",
            )
        try:
            state = snap_service.start_batch_sync(
                [item.model_dump(mode="json") for item in payload.items],
                keep_active=payload.keep_active,
                connection_name=payload.connection_name,
                actor_username=user.username,
                actor_role=user.role,
            )
            return state
        except BatchSyncConflictError as exc:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={"detail": str(exc), "task_id": exc.task_id},
            )
        except SnapshotError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    @app.get("/api/v1/snapshots/batch-sync/status")
    def get_batch_sync_status(
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return snap_service.get_batch_sync_status()

    @app.post("/api/v1/snapshots/upload-zip", status_code=status.HTTP_201_CREATED)
    async def upload_snapshot_zip(
        file: UploadFile = File(...),
        target_month: str = Form(default=""),
        area_code: str = Form(default=""),
        title: str = Form(default=""),
        activate: bool = Form(default=True),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        raw = await file.read()
        try:
            ver = snap_service.ingest_uploaded_zip(
                zip_bytes=raw,
                filename=file.filename or "upload.zip",
                target_month=target_month,
                area_code=area_code,
                title=title or None,
                activate=activate,
                actor_username=user.username,
                actor_role=user.role,
            )
            return {"version": ver}
        except (ExcelSecurityError, IntegrityMismatchError, SnapshotError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.post("/api/v1/snapshots/upload-files", status_code=status.HTTP_201_CREATED)
    async def upload_snapshot_files(
        files: list[UploadFile] = File(...),
        report_keys_json: str = Form(default=""),
        target_month: str = Form(default=""),
        area_code: str = Form(default=""),
        title: str = Form(default=""),
        activate: bool = Form(default=True),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        key_overrides: dict[str, str] = {}
        if report_keys_json.strip():
            try:
                parsed_map = json.loads(report_keys_json)
                if not isinstance(parsed_map, dict):
                    raise ValueError("report_keys_json must be a JSON object")
                key_overrides = {str(k): str(v) for k, v in parsed_map.items()}
            except Exception as exc:
                raise HTTPException(
                    status_code=422, detail=f"Invalid report_keys_json: {exc}"
                ) from None

        items: list[tuple[str, bytes, str | None]] = []
        for uf in files:
            fname = uf.filename or "report.xlsx"
            content = await uf.read()
            items.append((fname, content, key_overrides.get(fname)))
        try:
            ver = snap_service.ingest_uploaded_files(
                files=items,
                target_month=target_month,
                area_code=area_code,
                title=title or None,
                activate=activate,
                actor_username=user.username,
                actor_role=user.role,
            )
            return {"version": ver}
        except (ExcelSecurityError, SnapshotError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.post("/api/v1/snapshots/cleanup")
    def cleanup_redundant_snapshots(
        payload: SnapshotCleanupRequest = Body(default_factory=SnapshotCleanupRequest),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        return snap_service.execute_retention_cleanup(
            dry_run=payload.dry_run,
            actor_username=user.username,
            actor_role=user.role,
            trigger="manual",
        )

    @app.get("/api/v1/snapshots")
    def list_snapshots(
        limit: int = Query(default=50, ge=1, le=200),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        versions = snap_service.list_versions(limit=limit)
        if user.scope_supervisors:
            versions = [_sanitize_snapshot_for_restricted_scope(v) for v in versions]
        return {"versions": versions}

    @app.get("/api/v1/snapshots/{version_id}")
    def get_snapshot(
        version_id: str,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            ver = snap_service.get_version(version_id)
            if user.scope_supervisors:
                ver = _sanitize_snapshot_for_restricted_scope(ver)
            return {"version": ver}
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.post("/api/v1/snapshots/{version_id}/activate")
    def activate_snapshot(
        version_id: str,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        try:
            ver = snap_service.activate_version(version_id, actor_username=user.username, actor_role=user.role)
            return {"version": ver}
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except SnapshotConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None

    @app.delete("/api/v1/snapshots/{version_id}")
    def delete_snapshot(
        version_id: str,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        try:
            return snap_service.delete_version(version_id, actor_username=user.username, actor_role=user.role)
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except SnapshotConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None

    @app.get("/api/v1/snapshots/{version_id}/files/{report_key}")
    def download_snapshot_file(
        version_id: str,
        report_key: str,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> Any:
        assert_permission(user, PERM_SNAPSHOT_READ)
        if user.scope_supervisors:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前账号仅限指定运营负责人数据范围，无权下载全区原始报表文件。",
            )
        try:
            filename, abs_path = snap_service.resolve_snapshot_file(version_id, report_key)
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        media_type, _ = mimetypes.guess_type(filename)

        def _iter_bytes():
            with abs_path.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(
            _iter_bytes(),
            media_type=media_type or "application/octet-stream",
            headers={"Content-Disposition": _attachment_disposition(filename)},
        )

    @app.post("/api/v1/snapshots/{version_id}/download-zip")
    def download_snapshot_zip(
        version_id: str,
        payload: SnapshotDownloadZipRequest = Body(default_factory=SnapshotDownloadZipRequest),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> Response:
        assert_permission(user, PERM_SNAPSHOT_READ)
        if user.scope_supervisors:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前账号仅限指定运营负责人数据范围，无权打包下载全区原始报表文件。",
            )
        try:
            zip_filename, zip_bytes = snap_service.build_snapshot_zip(
                version_id,
                report_keys=payload.report_keys,
                actor_username=user.username,
                actor_role=user.role,
            )
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except SnapshotError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": _attachment_disposition(zip_filename)},
        )

    @app.get("/api/v1/audit/logs")
    def list_audit_logs(
        limit: int = Query(default=50, ge=1, le=200),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_AUDIT_READ)
        _assert_full_region_scope(user, "受限运营负责人账号无权查看全局系统审计日志。")
        return {"logs": snap_service.list_audit_logs(limit=limit)}

    # ------------------------------------------------------------------
    # R03 · 快照物化、基础规则配置与四页确定性看板 REST API
    # ------------------------------------------------------------------
    def _build_dashboard_filter(
        user: AuthenticatedUser,
        *,
        version_id: str | None = None,
        line: str | None = None,
        supervisor: str | None = None,
        brand: str | None = None,
        biz_type: str | None = None,
        hide_closed_zero: bool = True,
        keyword: str = "",
        sort_by: str | None = None,
        sort_asc: bool = False,
    ) -> DashboardFilter:
        return DashboardFilter(
            version_id=version_id or None,
            line=line or None,
            supervisor=supervisor or None,
            brand=brand or None,
            biz_type=biz_type or None,
            hide_closed_zero=hide_closed_zero,
            keyword=keyword or "",
            sort_by=sort_by or None,
            sort_asc=sort_asc,
            scope_supervisors=user.scope_supervisors,
        )

    @app.post("/api/v1/snapshots/{version_id}/recompute", response_model=RecomputeSnapshotResponse)
    def recompute_snapshot(
        version_id: str,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> RecomputeSnapshotResponse:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        try:
            res = etl_pipeline.materialize_version(version_id, force=True)
            return RecomputeSnapshotResponse(
                version_id=res.version_id,
                store_count=res.store_count,
                daily_row_count=res.daily_row_count,
                segment_row_count=res.segment_row_count,
                parsed_report_count=res.parsed_report_count,
                already_materialized=res.already_materialized,
            )
        except EtlError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.get("/api/v1/rules/active")
    def get_active_rules(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return {"rule": rule_store.get_active_profile_dict()}

    @app.put("/api/v1/rules/active")
    def update_active_rules(
        payload: RuleProfileUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        _assert_full_region_scope(user, "受限运营负责人账号无权修改全局经营规则配置。")
        updated = rule_store.update_active_profile(
            payload.config,
            name=payload.name,
            actor_username=user.username,
            actor_role=user.role,
        )
        return {"rule": updated}

    @app.post("/api/v1/rules/reset")
    def reset_active_rules(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_UPSTREAM_MANAGE)
        _assert_full_region_scope(user, "受限运营负责人账号无权重置全局经营规则配置。")
        updated = rule_store.reset_to_default(actor_username=user.username, actor_role=user.role)
        return {"rule": updated}

    @app.get("/api/v1/rules/history")
    def list_rule_history(
        limit: int = Query(default=20, ge=1, le=100),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return {"history": rule_store.list_profile_history(limit=limit)}

    @app.post("/api/v1/rules/{rule_id}/activate")
    def activate_rule_profile(
        rule_id: int,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        _assert_full_region_scope(user, "受限运营负责人账号无权回滚激活全局经营规则。")
        try:
            updated = rule_store.activate_profile_by_id(
                rule_id, actor_username=user.username, actor_role=user.role
            )
            return {"rule": updated}
        except RuleNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.get("/api/v1/rules/stores")
    def list_rule_stores(
        version_id: str | None = Query(default=None),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            return metrics_engine.list_store_dimensions(
                version_id=version_id or None,
                scope_supervisors=user.scope_supervisors,
            )
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.post("/api/v1/rules/preview")
    def preview_rule_profile(
        payload: RulePreviewRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        if user.scope_supervisors or user.role not in ("ADMIN", "ANALYST"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="仅全区权限的管理员或分析师可执行规则试算预览。",
            )
        try:
            return metrics_engine.preview_rule_diff(
                payload.config,
                version_id=payload.version_id or None,
                scope_supervisors=user.scope_supervisors,
            )
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.get("/api/v1/dashboard/filters")
    def get_dashboard_filters(
        version_id: str | None = Query(default=None),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            return metrics_engine.get_filter_options(
                version_id=version_id or None,
                scope_supervisors=user.scope_supervisors,
            )
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    def _apply_user_derived_columns(
        page: DashboardPageKey,
        payload: dict[str, Any],
        *,
        user: AuthenticatedUser,
        sort_by: str | None = None,
        sort_asc: bool = False,
    ) -> dict[str, Any]:
        _personal, derived_specs = report_layout_service.get_effective_page_bundle(
            user_id=user.user_id, page=page
        )
        if derived_specs:
            rows = evaluate_derived_columns_for_rows(page, payload.get("store_rows") or [], derived_specs)
            if sort_by and any(dc.key == sort_by for dc in derived_specs):
                rows = _sort_rows(rows, sort_by, sort_asc, default_key=sort_by)
            payload["store_rows"] = rows
        payload["derived_columns"] = [d.model_dump(mode="json") for d in derived_specs]
        return payload

    @app.get("/api/v1/dashboard/overview")
    def get_dashboard_overview(
        version_id: str | None = Query(default=None),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        keyword: str = Query(default=""),
        sort_by: str | None = Query(default=None),
        sort_asc: bool = Query(default=False),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        flt = _build_dashboard_filter(
            user,
            version_id=version_id,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
            keyword=keyword,
            sort_by=sort_by,
            sort_asc=sort_asc,
        )
        try:
            payload = metrics_engine.get_overview(flt)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        return _apply_user_derived_columns("overview", payload, user=user, sort_by=sort_by, sort_asc=sort_asc)

    @app.get("/api/v1/dashboard/online-sales")
    def get_dashboard_online_sales(
        version_id: str | None = Query(default=None),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        keyword: str = Query(default=""),
        sort_by: str | None = Query(default=None),
        sort_asc: bool = Query(default=False),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        flt = _build_dashboard_filter(
            user,
            version_id=version_id,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
            keyword=keyword,
            sort_by=sort_by,
            sort_asc=sort_asc,
        )
        try:
            payload = metrics_engine.get_online_sales(flt)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        return _apply_user_derived_columns("online_sales", payload, user=user, sort_by=sort_by, sort_asc=sort_asc)

    @app.get("/api/v1/dashboard/member-structure")
    def get_dashboard_member_structure(
        version_id: str | None = Query(default=None),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        keyword: str = Query(default=""),
        sort_by: str | None = Query(default=None),
        sort_asc: bool = Query(default=False),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        flt = _build_dashboard_filter(
            user,
            version_id=version_id,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
            keyword=keyword,
            sort_by=sort_by,
            sort_asc=sort_asc,
        )
        try:
            payload = metrics_engine.get_member_structure(flt)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        return _apply_user_derived_columns(
            "member_structure", payload, user=user, sort_by=sort_by, sort_asc=sort_asc
        )

    @app.get("/api/v1/dashboard/member-assets")
    def get_dashboard_member_assets(
        version_id: str | None = Query(default=None),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        keyword: str = Query(default=""),
        sort_by: str | None = Query(default=None),
        sort_asc: bool = Query(default=False),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        flt = _build_dashboard_filter(
            user,
            version_id=version_id,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
            keyword=keyword,
            sort_by=sort_by,
            sort_asc=sort_asc,
        )
        try:
            payload = metrics_engine.get_member_assets(flt)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        return _apply_user_derived_columns("member_assets", payload, user=user, sort_by=sort_by, sort_asc=sort_asc)

    @app.get("/api/v1/dashboard/stores/{store_name}")
    def get_dashboard_store_detail(
        store_name: str,
        version_id: str | None = Query(default=None),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        flt = _build_dashboard_filter(user, version_id=version_id)
        try:
            return metrics_engine.get_store_detail(store_name, flt)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.get("/api/v1/dashboard/multi-month-trend")
    def get_dashboard_multi_month_trend(
        months: str = Query(default=""),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        month_list = [x.strip() for x in months.split(",") if x.strip()]
        flt = _build_dashboard_filter(
            user,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
        )
        try:
            return metrics_engine.get_multi_month_trend(flt, months=month_list)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.get("/api/v1/dashboard/multi-month-trend/export-xlsx")
    def export_dashboard_multi_month_trend_xlsx(
        months: str = Query(default=""),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> Response:
        assert_permission(user, PERM_SNAPSHOT_READ)
        month_list = [x.strip() for x in months.split(",") if x.strip()]
        flt = _build_dashboard_filter(
            user,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
        )
        try:
            trend_data = metrics_engine.get_multi_month_trend(flt, months=month_list)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        filename, xlsx_bytes = build_multi_month_trend_export_xlsx(trend_data)
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": _attachment_disposition(filename)},
        )

    @app.get("/api/v1/dashboard/export-xlsx")
    def export_dashboard_xlsx(
        page: ExportPageKind = Query(default="overview"),
        version_id: str | None = Query(default=None),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        keyword: str = Query(default=""),
        sort_by: str | None = Query(default=None),
        sort_asc: bool = Query(default=False),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> Response:
        assert_permission(user, PERM_SNAPSHOT_READ)
        flt = _build_dashboard_filter(
            user,
            version_id=version_id,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
            keyword=keyword,
            sort_by=sort_by,
            sort_asc=sort_asc,
        )
        try:
            if page == "overview":
                payload = metrics_engine.get_overview(flt)
            elif page == "online_sales":
                payload = metrics_engine.get_online_sales(flt)
            elif page == "member_structure":
                payload = metrics_engine.get_member_structure(flt)
            else:
                payload = metrics_engine.get_member_assets(flt)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

        personal_layout, derived_specs = report_layout_service.get_effective_page_bundle(
            user_id=user.user_id, page=page
        )
        if derived_specs:
            rows = evaluate_derived_columns_for_rows(page, payload.get("store_rows") or [], derived_specs)
            if sort_by and any(dc.key == sort_by for dc in derived_specs):
                rows = _sort_rows(rows, sort_by, sort_asc, default_key=sort_by)
            payload["store_rows"] = rows

        filename, xlsx_bytes = build_dashboard_export_xlsx(
            page,
            payload,
            hidden_columns=personal_layout.hidden_columns,
            column_order=personal_layout.column_order,
            derived_columns=derived_specs,
        )
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": _attachment_disposition(filename)},
        )

    # ------------------------------------------------------------------
    # R06 / R08.1 · LLM 状态、模型配置管理、确定性异常扫描与 AI 经营简报
    # ------------------------------------------------------------------
    @app.get("/api/v1/ai/status")
    def get_ai_status(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return {"llm": ai_brief_service.get_llm_status()}

    @app.get("/api/v1/ai/model-config")
    def get_ai_model_config(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return {"config": gateway.get_model_config_view(role=user.role)}

    @app.put("/api/v1/ai/model-config")
    def update_ai_model_config(
        payload: ModelConfigUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_UPSTREAM_MANAGE)
        try:
            updated = gateway.update_runtime_config(
                payload,
                actor_username=user.username,
                actor_role=user.role,
            )
            return {"config": updated}
        except LLMRuntimeConfigError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    @app.post("/api/v1/ai/model-config/reset")
    def reset_ai_model_config(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_UPSTREAM_MANAGE)
        try:
            updated = gateway.reset_runtime_config(actor_username=user.username, actor_role=user.role)
            return {"config": updated}
        except LLMRuntimeConfigError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    @app.post("/api/v1/ai/model-config/probe")
    def probe_ai_model_config(
        payload: ModelConfigProbeRequest = Body(default_factory=ModelConfigProbeRequest),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_WRITE)
        active_route, _ = gateway._resolve_route()
        if payload.base_url and payload.base_url.rstrip("/") != active_route.base_url.rstrip("/"):
            if user.role != "ADMIN":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="探测自定义模型接口地址仅限管理员权限操作。",
                )
        try:
            return gateway.probe_connection(payload)
        except InnerModelHostForbiddenError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"当前已启用仅内网模型限制，公网或非白名单端点已被安全拦截：{exc}",
            ) from None
        except LLMNotConfiguredError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"当前通道尚未配置 API 密钥，请先填写密钥或配置环境变量：{exc}",
            ) from None
        except LLMGatewayError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from None

    @app.get("/api/v1/ai/brief/current")
    def get_current_ai_brief(
        version_id: str | None = Query(default=None),
        line: str | None = Query(default=None),
        supervisor: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        biz_type: str | None = Query(default=None),
        hide_closed_zero: bool = Query(default=True),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        flt = _build_dashboard_filter(
            user,
            version_id=version_id,
            line=line,
            supervisor=supervisor,
            brand=brand,
            biz_type=biz_type,
            hide_closed_zero=hide_closed_zero,
        )
        try:
            return ai_brief_service.get_current_brief_or_scan(flt)
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.post("/api/v1/ai/brief/generate", status_code=status.HTTP_201_CREATED)
    def generate_ai_brief(
        payload: AiBriefGenerateRequest = Body(default_factory=AiBriefGenerateRequest),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        if payload.force_deterministic:
            assert_permission(user, PERM_SNAPSHOT_READ)
        else:
            assert_permission(user, PERM_SNAPSHOT_WRITE)
        flt = _build_dashboard_filter(
            user,
            version_id=payload.version_id,
            line=payload.line,
            supervisor=payload.supervisor,
            brand=payload.brand,
            biz_type=payload.biz_type,
            hide_closed_zero=payload.hide_closed_zero,
        )
        try:
            return ai_brief_service.generate_brief(
                flt,
                force_refresh=payload.force_refresh,
                force_deterministic=payload.force_deterministic,
                actor_username=user.username,
                actor_role=user.role,
            )
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.get("/api/v1/ai/brief/history")
    def list_ai_brief_history(
        version_id: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return {
            "reports": ai_brief_service.list_history(
                version_id=version_id or None,
                scope_supervisors=user.scope_supervisors,
                limit=limit,
            )
        }

    @app.get("/api/v1/ai/brief/{report_id}")
    def get_ai_brief_detail(
        report_id: int,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            return {"report": ai_brief_service.get_report(report_id, scope_supervisors=user.scope_supervisors)}
        except AiBriefNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None

    @app.get("/api/v1/ai/brief/{report_id}/export")
    def export_ai_brief_markdown(
        report_id: int,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> Response:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            filename, md_bytes = ai_brief_service.export_report_markdown(
                report_id, scope_supervisors=user.scope_supervisors
            )
        except AiBriefNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        return Response(
            content=md_bytes,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": _attachment_disposition(filename)},
        )

    # ------------------------------------------------------------------
    # R07 · AI 自然语言驱动分析视图（NL → ViewPatchSpec）与常用视角持久化
    # ------------------------------------------------------------------
    @app.post("/api/v1/ai/view-patch")
    def parse_nl_view_patch(
        payload: NLViewPatchRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        # R07.1 成本边界对齐 R06：VIEWER 自动走零费用确定性解析，仅 ADMIN/ANALYST 调用 LLM 网关
        effective_deterministic = payload.force_deterministic or (user.role not in ("ADMIN", "ANALYST"))
        try:
            return nl_view_service.parse_view_patch(
                query=payload.query,
                current_page=payload.current_page,
                version_id=payload.version_id,
                force_deterministic=effective_deterministic,
                scope_supervisors=user.scope_supervisors,
                actor_username=user.username,
                actor_role=user.role,
            )
        except MetricsNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except ViewPatchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.get("/api/v1/views")
    def list_saved_views(
        page_key: DashboardPageKey | None = Query(default=None),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return {
            "views": nl_view_service.list_saved_views(
                actor_username=user.username,
                actor_role=user.role,
                page_key=page_key,
            )
        }

    @app.post("/api/v1/views", status_code=status.HTTP_201_CREATED)
    def create_saved_view(
        payload: SavedViewCreateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        _pers, derived_specs = report_layout_service.get_effective_page_bundle(
            user_id=user.user_id, page=payload.page_key
        )
        extra_sort_cols = [d.key for d in derived_specs]
        try:
            view = nl_view_service.create_saved_view(
                name=payload.name,
                page_key=payload.page_key,
                view_spec=payload.view_spec,
                is_shared=payload.is_shared,
                actor_username=user.username,
                actor_role=user.role,
                scope_supervisors=user.scope_supervisors,
                allowed_extra_sort_cols=extra_sort_cols,
            )
            return {"view": view}
        except SavedViewPermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
        except ViewPatchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.put("/api/v1/views/{view_id}")
    def update_saved_view(
        view_id: int,
        payload: SavedViewUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        extra_sort_cols: list[str] = []
        if payload.view_spec is not None:
            with Session(db_engine) as session:
                existing_pk = session.execute(
                    select(SavedViewORM.page_key).where(SavedViewORM.id == view_id)
                ).scalar_one_or_none()
            if existing_pk in ("overview", "online_sales", "member_structure", "member_assets"):
                _pers, derived_specs = report_layout_service.get_effective_page_bundle(
                    user_id=user.user_id,
                    page=existing_pk,  # type: ignore[arg-type]
                )
                extra_sort_cols = [d.key for d in derived_specs]
        try:
            view = nl_view_service.update_saved_view(
                view_id,
                name=payload.name,
                view_spec=payload.view_spec,
                is_shared=payload.is_shared,
                actor_username=user.username,
                actor_role=user.role,
                scope_supervisors=user.scope_supervisors,
                allowed_extra_sort_cols=extra_sort_cols,
            )
            return {"view": view}
        except SavedViewNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except SavedViewPermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
        except ViewPatchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.delete("/api/v1/views/{view_id}")
    def delete_saved_view(
        view_id: int,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            return nl_view_service.delete_saved_view(
                view_id,
                actor_username=user.username,
                actor_role=user.role,
            )
        except SavedViewNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
        except SavedViewPermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None

    # ------------------------------------------------------------------
    # R08 · 自助报表列显隐/列序与安全 AST 派生指标配置
    # ------------------------------------------------------------------
    @app.get("/api/v1/report-layout")
    def get_report_layout(user: AuthenticatedUser = Depends(authenticate_bearer)) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        return report_layout_service.get_full_layout_payload(user_id=user.user_id, role=user.role)

    @app.put("/api/v1/report-layout")
    def update_report_layout(
        payload: ReportLayoutUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            return report_layout_service.update_personal_page_layout(
                user_id=user.user_id,
                role=user.role,
                page=payload.page,
                layout=payload.layout,
            )
        except FormulaValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.post("/api/v1/report-layout/reset")
    def reset_report_layout(
        payload: ReportLayoutResetRequest = Body(default_factory=ReportLayoutResetRequest),
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            return report_layout_service.reset_personal_layout(
                user_id=user.user_id,
                role=user.role,
                page=payload.page,
            )
        except FormulaValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.put("/api/v1/report-layout/shared")
    def update_shared_derived_columns(
        payload: SharedDerivedUpdateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        _assert_full_region_scope(user, "受限运营负责人账号无权修改全员共享派生指标。")
        try:
            return report_layout_service.update_shared_derived_columns(
                page=payload.page,
                derived_columns=payload.derived_columns,
                actor_username=user.username,
                actor_role=user.role,
                user_id=user.user_id,
            )
        except ReportLayoutPermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
        except FormulaValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.post("/api/v1/report-layout/validate-formula")
    def validate_derived_formula(
        payload: FormulaValidateRequest,
        user: AuthenticatedUser = Depends(authenticate_bearer),
    ) -> dict[str, Any]:
        assert_permission(user, PERM_SNAPSHOT_READ)
        try:
            referenced = validate_formula_expression(payload.expression, payload.page)
        except FormulaValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

        samples: list[dict[str, Any]] = []
        flt = _build_dashboard_filter(user, version_id=payload.version_id)
        try:
            if payload.page == "overview":
                page_data = metrics_engine.get_overview(flt)
            elif payload.page == "online_sales":
                page_data = metrics_engine.get_online_sales(flt)
            elif payload.page == "member_structure":
                page_data = metrics_engine.get_member_structure(flt)
            else:
                page_data = metrics_engine.get_member_assets(flt)
            for row in (page_data.get("store_rows") or [])[:3]:
                val = evaluate_formula_decimal(
                    payload.expression,
                    row,
                    page=payload.page,
                    digits=payload.digits,
                )
                samples.append(
                    {
                        "store_name": row.get("store_name", ""),
                        "supervisor": row.get("supervisor", ""),
                        "value": val,
                    }
                )
        except MetricsNotFoundError:
            samples = []

        return {
            "valid": True,
            "page": payload.page,
            "expression": payload.expression.strip(),
            "referenced_columns": referenced,
            "samples": samples,
        }

    # ------------------------------------------------------------------
    # R04 · 静态前端构建产物 SPA 托管（存在 frontend/dist 时自动生效）
    # ------------------------------------------------------------------
    dist_dir = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if (dist_dir / "index.html").is_file():
        dist_root = dist_dir.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str) -> Any:
            if full_path.startswith("api/") or full_path == "health":
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
            candidate = (dist_root / full_path).resolve()
            if full_path and dist_root in candidate.parents and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist_root / "index.html")

    return app
