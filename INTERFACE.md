# INTERFACE · RetailInsight-Agent 核心模块接口契约

> 原则：任何被下游卡或 `backend/` 引用的公开函数、类、dataclass、ORM 模型与异常签名在此锁定；改动签名时须在同卡内同步本文件。

---

## 1. `backend/version.py`（R01）

- `APP_VERSION: str = "1.0.3"`（应用唯一版本号事实源，日常开发冻结，仅正式发版递增；v1.0.3 正式发版）

## 2. `core/settings.py`（R01）

- `class AppSettings(BaseModel)`:
  - `model_env: str = "demo"`
  - `strict_inner_model_only: bool = False`
  - `database_url: str = ""`（`DATABASE_URL`；空串默认回退 SQLite）
  - `sqlite_db_path: str = "data/retailinsight.db"`（`SQLITE_DB_PATH`）
  - `db_pool_size: int = 5`（`DB_POOL_SIZE`）
  - `db_max_overflow: int = 10`（`DB_MAX_OVERFLOW`）
  - `snapshots_dir: str = "data/snapshots"`（`SNAPSHOTS_DIR`）
  - `pii_hash_salt: str = "retailinsight-dev-salt-change-me"`（`PII_HASH_SALT`）
  - `vault_master_key_env: str = "VAULT_MASTER_KEY"`
  - `jwt_secret_key_env: str = "JWT_SECRET_KEY"`
  - `jwt_expire_minutes: int = 480`
  - `max_excel_file_mb: int = 100`
  - `max_zip_uncompressed_mb: int = 256`
  - `default_area_code: str = "QY1201"`
  - `default_region_name: str = "东北区域"`
  - `live_batch_dir: str = ""`（`RETAILINSIGHT_LIVE_BATCH_DIR`，仅用于本机/验收只读挂载）
  - R06/R06.1/R08.1/R09/R10.3 扩展配置：`llm_config_path`（默认 `config/models.yaml`）、`llm_model`、`llm_base_url`、`llm_api_key: SecretStr`、`zhipu_api_key: SecretStr`、`zhipu_base_url`、`siliconflow_api_key: SecretStr`、`siliconflow_base_url`、`private_api_key: SecretStr`、`private_base_url`、`inner_llm_host_whitelist`、`llm_timeout_sec`（默认 `60.0`）、`auto_sync_background_enabled: bool = False`（`AUTO_SYNC_BACKGROUND_ENABLED`）、`snapshot_auto_cleanup_enabled: bool = False`（`SNAPSHOT_AUTO_CLEANUP_ENABLED`，代码默认关闭保单测确定性，Compose/.env 生产模板默认 `1`）、`snapshot_keep_current_month: int = 5`（1～30）、`snapshot_keep_history_month: int = 1`（1～12）、`snapshot_incomplete_ttl_days: int = 3`（0～90）；全部密钥字段以 Pydantic `SecretStr` 屏蔽 `repr`/`str`/日志明文回显
  - `@classmethod def from_env(cls, env: Mapping[str, str] | None = None) -> "AppSettings"`

## 3. `core/pii.py`（R01）

- `def hash_pii(raw: str | None, *, salt: str, namespace: str = "member") -> str`
  - 使用 HMAC-SHA256 对手机号/姓名/unionId 等敏感字段执行不可逆脱敏哈希（返回 `f"pii_{namespace}_{digest[:20]}"`，空值返回 `""`）；严禁明文回显。
- `def normalize_phone(raw: Any) -> str`
  - 清洗 `.0` 浮点尾巴与空白，提取纯数字手机号用于哈希前归一化。

## 4. `core/db_engine.py`（R01）

- 常量：`PG_SCHEMAS = ("retail",)`、`SQLITE_SCHEMA_TRANSLATE_MAP = {"retail": None}`
- 函数：
  - `is_postgres_url(url: str | None) -> bool`
  - `normalize_database_url(url: str) -> str`（拒绝 `psycopg2`，统一 `postgresql+psycopg://`）
  - `mask_database_url(url: str | None) -> str`
  - `is_postgres_engine(engine: Engine) -> bool`
  - `ensure_schema_exists(engine: Engine, schema_name: str) -> None`
  - `create_db_engine(*, database_url=None, sqlite_path=None, settings=None, enable_sqlite_wal=True) -> Engine`
- 方言类型：
  - `PgNumericDecimalStr(scale: int = 2)`（PG 落 `NUMERIC(18, scale)`，SQLite 落 `String(32)`，Python 侧保精确 `Decimal` 字符串）

## 5. `core/db_models.py`（R01）

- `Base = declarative_base()`（全表归属 `schema="retail"`，SQLite 自动透明映射）
- 12 张核心 ORM 表：
  1. `UserORM`（`users`）
  2. `UpstreamConnectionORM`（`upstream_connections`）
  3. `AuditLogORM`（`audit_logs`）
  4. `DatasetVersionORM`（`dataset_versions`）
  5. `DatasetFileORM`（`dataset_files`）
  6. `DimStoreORM`（`dim_stores`）
  7. `FactStoreMonthlyORM`（`fact_store_monthly`）
  8. `FactStoreDailySalesORM`（`fact_store_daily_sales`）
  9. `FactMemberSegmentORM`（`fact_member_segments`）
  10. `RuleProfileORM`（`rule_profiles`）
  11. `SavedViewORM`（`saved_views`）
  12. `AiReportORM`（`ai_reports`）
- `def init_database(engine: Engine) -> None`（自动建 schema 与全量 12 张表）

## 6. `core/report_catalog.py`（R01 / R10.5）

- `EXPECTED_REPORT_COUNT: int = 24`（锁定 24 份核心必选标准报表完整度基线，向后兼容旧 24 表历史快照）
- `@dataclass(frozen=True) class ReportCatalogItem`: `report_key`, `name`, `system`, `period`, `area_policy`, `file_ext`, `contains_pii`, `optional: bool = False`, `summary_row_markers`, `description`
- `REPORT_CATALOG: tuple[ReportCatalogItem, ...]`（24 份核心必选表 + 可选扩展表 `bi_4409_current`「4409-券使用-开发门店及券类别」）
- `CORE_REPORT_CATALOG: tuple[ReportCatalogItem, ...]`（24 项，满足 `len(CORE_REPORT_CATALOG) == EXPECTED_REPORT_COUNT`）
- `CORE_REPORT_KEYS: frozenset[str]`、`OPTIONAL_REPORT_KEYS: frozenset[str]`
- `REPORT_CATALOG_MAP: dict[str, ReportCatalogItem]`
- `def get_report_spec(report_key: str) -> ReportCatalogItem`

## 7. `core/excel_reader.py`（R01）

- 异常：`ExcelParseError(ValueError)`、`ExcelSecurityError(ValueError)`
- `@dataclass(frozen=True) class SheetTable`: `name: str`, `rows: tuple[tuple[Any, ...], ...]`, `raw_row_count: int`
- 公开函数：
  - `validate_xlsx_zip_safety(path: Path, *, max_uncompressed_bytes: int) -> None`（Zip Bomb 防护）
  - `read_workbook_sheets(path: Path | str, *, sheet_names: Sequence[str] | None = None, max_file_mb: int = 100, max_uncompressed_mb: int = 256) -> dict[str, SheetTable]`（`.xlsx` 强制 `ws.reset_dimensions()` 流式读取；`.xls` 经 `xlrd` 读取）
  - `is_summary_label(val: Any) -> bool`（识别 `合计`、`总计`、`小计`、`汇总`、`整体 - 汇总`、`Grand Total`）
  - `is_empty_row(row: Sequence[Any]) -> bool`
  - `parse_decimal(val: Any, *, default: Decimal | None = None) -> Decimal | None`（严禁浮点直转，先经 `str` 清洗千分位/空白/货币符，转 `Decimal`）
  - `parse_int(val: Any, *, default: int = 0) -> int`
  - `parse_date_str(val: Any) -> str`（归一化为 `YYYY-MM-DD`）
  - `clean_text(val: Any) -> str`
  - `compute_file_sha256(path: Path | str) -> str`

## 8. `core/parsers/`（R01）

- `core/parsers/models.py`:
  - `@dataclass(frozen=True) class ParsedReportResult`:
    `report_key: str`, `filename: str`, `sha256: str`, `records: tuple[dict[str, Any], ...]`, `summary_rows: tuple[dict[str, Any], ...]`, `extra_tables: dict[str, tuple[dict[str, Any], ...]]`, `row_count: int`, `warnings: tuple[str, ...]`, `reconciliation: dict[str, Any]`
- `core/parsers/registry.py`:
  - `ParserFn = Callable[[Path, str, str], ParsedReportResult]`
  - `REPORT_PARSERS: dict[str, ParserFn]`（24 份核心必选表 + 可选扩展表 `bi_4409_current` 全部注册；`parse_bi_4409()` 解析双行表头提取开发门店×券类别当/同期发券数量、发券金额、核销数量(当前)、用券金额(当前)与带动销售额，全程 `Decimal` 并跳过汇总行）
  - `def parse_report_file(report_key: str, file_path: Path | str, *, pii_salt: str = ..., target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult`
  - `def parse_manifest_batch(batch_dir: Path | str, *, pii_salt: str = ..., target_region: str = "东北区域", area_code: str = "QY1201") -> dict[str, ParsedReportResult]`
  - `def verify_batch_reconciliation(parsed: Mapping[str, ParsedReportResult]) -> dict[str, Any]`（R05.1 分级校验：核心销售四方勾稽 `2106 == 4203 == 2101区域 == 2101店铺` 返回 `core_sales_exact_match` / `four_way_sales_wan.core_exact_match` / `four_way_sales_wan.exact_match` / `four_way_sales_wan.all_five_exact_match`，配合 `4406/4407/4104` 汇总行自检决定 `all_passed`；`bi_4406_current` 自带门店总销售额作为参考交叉项单独输出 `bi_4406_sales_reference_match` 与 6 位小数差额 `bi_4406_sales_diff_wan`，避免 BI 主题表刷新时差否决 24 表状态）

## 9. `core/crypto.py`（R02）

- 异常：`CryptoConfigError(ValueError)`
- 公开函数：
  - `generate_master_key() -> str`（生成 32 字节 URL-safe Base64 主密钥）
  - `decode_master_key(raw_key: str) -> bytes`（支持 64 位 Hex 或 URL-safe Base64，非 32 字节 fail-closed）
  - `resolve_master_key_bytes(env_var_name: str = "VAULT_MASTER_KEY", *, explicit_key: str | None = None) -> bytes`（`MODEL_ENV=prod` 缺失主密钥 fail-closed）
  - `encrypt_secret(plaintext: str, *, key_bytes: bytes, aad: str) -> tuple[bytes, bytes]`（AES-256-GCM，每记录独立 12 字节随机 nonce）
  - `decrypt_secret(ciphertext: bytes, nonce: bytes, *, key_bytes: bytes, aad: str) -> str`
  - `mask_secret_preview(value: str | None) -> str`（返回 `"********"` 或 `""`，零明文回显）

## 10. `core/weboperon_client.py`（R02 / R02.1）

- 异常：`WebOperonClientError(RuntimeError)`、`WebOperonAuthError(WebOperonClientError)`、`IntegrityMismatchError(WebOperonClientError)`
- `@dataclass(frozen=True) class PulledBatchResult`:
  `job_id: str`, `target_month: str`, `area_code: str`, `manifest: dict[str, Any]`, `downloaded_files: dict[str, Path]`, `fallback_keys: tuple[str, ...]`, `skipped_keys: tuple[str, ...]`
- `class WebOperonClient`:
  - 构造入参新增可选 `api_key: str | None = None`；只读属性 `auth_mode -> Literal["api_key", "jwt"]`
  - 鉴权优先级：配置 `api_key` 时直接发送 `X-API-Key` 请求头访问 WebOperon V1.1.1 全部 6 个只读接口（免走 `/api/v1/auth/login` 规避登录图形验证码），401/403 直接 fail-closed 抛 `WebOperonAuthError`；未配置 `api_key` 时回退 `username/password` Bearer JWT 流程
  - `login() -> str`（调用 `POST /api/v1/auth/login`，入参 `{tenant_id, username, password}`）
  - `get_latest_job(*, target_month: str | None = None, area_code: str | None = None, complete_only: bool = True) -> dict[str, Any]`（默认携带 `complete_only=true` 仅拉取上游完整批次，兼容旧版上游忽略未知参数）
  - `list_jobs(*, limit: int = 20) -> list[dict[str, Any]]`
  - `get_job(job_id: str) -> dict[str, Any]`
  - `get_manifest(job_id: str) -> dict[str, Any]`
  - `download_archive_zip(job_id: str) -> bytes`
  - `download_report_file(job_id: str, report_key: str) -> bytes`
  - `pull_batch_to_dir(dest_dir: Path, *, job_id: str | None = None, target_month: str | None = None, area_code: str | None = None, complete_only: bool = True) -> PulledBatchResult`（ZIP 路径穿越与 Zip Bomb 防护 + 逐文件 SHA-256 校验 + 缺件/校验异常自动降级 `/files/{report_key}` 补拉 + 仍不匹配 fail-closed）

## 11. `core/snapshot_service.py`（R02 / R02.1 / R05.1）

- 异常：`SnapshotError(RuntimeError)`、`SnapshotNotFoundError(SnapshotError)`、`SnapshotConflictError(SnapshotError)`、`BatchSyncConflictError(SnapshotConflictError)`（附 `.task_id`）
- `@dataclass(frozen=True) class SyncOutcome`: `version: dict[str, Any]`, `idempotent_reused: bool`, `fallback_keys: tuple[str, ...]`
- 工具函数：`infer_report_key_from_filename(filename: str) -> str | None`
- `class SnapshotService`:
  - R10.4 多 Worker 跨进程写锁与防孤儿清理：统一通过 `_acquire_snapshot_write_lock()`（PG16 会话级咨询锁 `SNAPSHOT_WRITE_PG_LOCK_KEY=2026122901` / SQLite 进程内可重入 `RLock`）串行保护 `sync_from_weboperon`、`ingest_uploaded_zip`、`ingest_uploaded_files`、`activate_version`、`delete_version`、`execute_retention_cleanup`；抽取 `_purge_version_db_rows(session, version_id)` 统一清理 `DimStoreORM`、`FactStoreMonthlyORM`、`FactStoreDailySalesORM`、`FactMemberSegmentORM`、`AiReportORM`、`DatasetFileORM`、`DatasetVersionORM` 共 7 张关联表；`_decrypt_row_credentials()` 捕获主密钥轮换解密异常安全返回 `("", "")` 不锁死配置页
  - `upsert_upstream_connection(..., username="", password=None, api_key=None, clear_api_key=False, clear_password=False, ...) -> dict[str, Any]`（自动规范化 `base_url` 并剔除误粘贴的末尾 `/collect`；采用版本化凭证信封经 AES-256-GCM 静态加密，不改动 `UpstreamConnectionORM` 表结构且 100% 向后兼容旧版纯密码密文；支持纯 `api_key`、纯账号密码及切换清除；响应仅返回 `auth_mode`/`has_api_key`/`api_key_masked`/`has_password`/`password_masked`，零明文回显）
  - `list_upstream_connections() -> list[dict[str, Any]]`
  - `probe_upstream_connection(*, connection_name: str | None = None) -> dict[str, Any]`（`api_key` 模式跳过 `login()` 直连 `/jobs` 并返回 `auth_mode`）
  - `sync_from_weboperon(*, connection_name=None, job_id=None, target_month=None, area_code=None, title=None, activate=True, force_resync=False, allow_incomplete=False, actor_username="system", actor_role="ANALYST") -> SyncOutcome`（默认传 `complete_only=True`；同 `upstream_job_id` + SHA-256 清单一致幂等复用；先以 `is_active=False` 落元数据并复用内存解析结果完成物化，物化成功后再原子激活并清理同批次残缺草稿；内置双重激活护栏避免缺表覆盖健康 `24/24` 激活版）
  - `ingest_uploaded_zip(*, zip_bytes, filename, target_month="", area_code="", title=None, activate=True, actor_username="system", actor_role="ANALYST") -> dict[str, Any]`
  - `ingest_uploaded_files(*, files, target_month="", area_code="", title=None, activate=True, actor_username="system", actor_role="ANALYST") -> dict[str, Any]`
  - `list_versions(*, limit: int = 50) -> list[dict[str, Any]]`（R10.7：单次 `WHERE version_id IN (...)` 批量查询全部版本文件清单，彻底消除 N+1 数据库查询）
  - `start_batch_sync(items, *, keep_active=True, connection_name=None, actor_username="system", actor_role="ANALYST") -> dict[str, Any]` & `get_batch_sync_status() -> dict[str, Any]`（R10.7：跨 Worker 后台异步批量同步历史月，基于 PG 咨询锁 `BATCH_SYNC_PG_LOCK_KEY=2026123001` 与进程锁防重入，复用 `RuleProfileORM(rule_type="batch_sync_runtime")` 每完成 1 个月即原子写回进度与耗时，零 Redis / 零改表）
  - `get_version(version_id: str) -> dict[str, Any]`
  - `activate_version(version_id: str, *, actor_username="system", actor_role="ANALYST") -> dict[str, Any]`
  - `delete_version(version_id: str, *, actor_username="system", actor_role="ANALYST") -> dict[str, Any]`（禁止删除当前激活版本，抛 `SnapshotConflictError`；删除前加写锁与 ETL 锁并彻底清理 7 张关联表与磁盘目录）
  - `plan_retention_cleanup(*, now_dt=None) -> dict[str, Any]`（按「当月/当前激活月滚动窗口 + 历史月锚点 + 残缺超期」规划待清理冗余快照：跨月 1 号保护将当月与激活月均纳入 `keep_current_month` 滚动窗口，同月完整锚点按 `(period_end, created_cn, version_id)` 降序选留防旧中旬顶掉全月封账版，4 条防误删红线）
  - `execute_retention_cleanup(*, dry_run=True, actor_username="system", actor_role="ADMIN", now_dt=None, trigger="manual") -> dict[str, Any]`（`dry_run=True` 仅预览，`dry_run=False` 在跨进程写锁与单版本 ETL 锁下执行 `plan + 二次红线核验 + 7 表与磁盘清理` 并写 `SNAPSHOT_RETENTION_CLEANUP` 审计日志；完整 24/24 自动采集激活且 `snapshot_auto_cleanup_enabled=True` 时于物化后静默自动触发）
  - `resolve_snapshot_file(version_id: str, report_key: str) -> tuple[str, Path]`
  - `build_snapshot_zip(version_id: str, *, report_keys=None, actor_username="system", actor_role="VIEWER") -> tuple[str, bytes]`（将快照全量或选中标准表原件按标准中文名打包为 `.zip`，忽略不存在的 key，全空抛 `SnapshotError`，写 `SNAPSHOT_ZIP_DOWNLOADED` 审计日志，原件永不改写）
  - `list_audit_logs(*, limit: int = 50) -> list[dict[str, Any]]`

## 12. `backend/auth.py`、`backend/schemas.py`、`backend/app.py`（R02）

- 权限矩阵（`backend/auth.py`，R02 / R09）：
  - 角色：`ADMIN`、`ANALYST`、`VIEWER`
  - 权限常量：`PERM_UPSTREAM_MANAGE`、`PERM_SNAPSHOT_WRITE`、`PERM_SNAPSHOT_READ`、`PERM_AUDIT_READ`、`PERM_USER_MANAGE`
  - 异常：`AuthError`、`UserManagementError`、`UserConflictError`、`UserNotFoundError`
  - `hash_password` / `verify_password`（`scrypt`）、`AuthService`（HS256 JWT 签发与校验；`ensure_user()` 捕获并发 `IntegrityError` 回滚重查；R09/R10.4 `list_users()`、`create_user()`、`update_user()` 约束仅 `VIEWER` 允许配置非空 `scope_supervisors`、零密码回显、防停用/降权最后活跃管理员；R10.4 新增全角色自助 `change_password()` 校验原密码/长度≥8/新旧不同并写 `PASSWORD_CHANGED` 审计）、`assert_permission`、`authenticate_bearer`
- 应用工厂：`create_backend_app(*, settings=None, engine=None, snapshot_service=None, master_key=None, jwt_secret=None, transport_factory=None) -> FastAPI`（R10.4 提供 `pg_startup_advisory_lock(engine)` 在 PG16 多 Worker 启动时串行保护 `init_database` + `ensure_default_profile` + `_bootstrap_initial_admin_if_empty`）
- R02 REST 契约：
  - `GET /health`（数据库 `SELECT 1` 探针 + `version = APP_VERSION`）
  - `POST /api/v1/auth/login`、`GET /api/v1/auth/me`、`POST /api/v1/auth/change-password`（R10.4 全角色自助修改密码，`ChangePasswordRequest(extra="forbid")`）
  - `GET /api/v1/catalog/reports`（返回 24 份标准报表目录）
  - `GET /api/v1/upstream/connections`（`ADMIN`/`ANALYST`）、`PUT /api/v1/upstream/connections`（仅 `ADMIN`）、`POST /api/v1/upstream/connections/probe`（`ADMIN`/`ANALYST`）、`GET /api/v1/upstream/available-months`（R10.6，仅 `ADMIN`/`ANALYST`，查询上游完整终态批次按 `(target_month, area_code)` 去重并比对本机同步状态 `new | upgradable | synced`）
  - `POST /api/v1/snapshots/sync`、`POST /api/v1/snapshots/batch-sync`（R10.7，仅全区 `ADMIN`/`ANALYST`，`BatchSyncStartRequest(extra="forbid")`，返回 `202 Accepted` 及 `task_id`，已有批量同步在跑时返回 `409` 并带出 `task_id`）、`GET /api/v1/snapshots/batch-sync/status`（全角色可读，查询 `RuleProfileORM(rule_type="batch_sync_runtime")` 跨 Worker 共享进度）、`POST /api/v1/snapshots/upload-zip`、`POST /api/v1/snapshots/upload-files`、`POST /api/v1/snapshots/cleanup`（`ADMIN`/`ANALYST`，`SnapshotCleanupRequest(extra="forbid")`，支持 `dry_run: true|false` 预览与一键清理冗余快照）
  - `GET /api/v1/snapshots`、`GET /api/v1/snapshots/{version_id}`（全角色可读，R10.4 对受限运营负责人账号 `scope_supervisors` 非空自动裁剪 `reconciliation` 全区具体销售额与 `area_baselines` 并标注 `scope_masked=True`）、`GET /api/v1/snapshots/{version_id}/files/{report_key}` & `POST /api/v1/snapshots/{version_id}/download-zip`（受限运营负责人账号 `scope_supervisors` 非空一律返回 `403` 防全区原件越权）
  - `POST /api/v1/snapshots/{version_id}/activate`、`DELETE /api/v1/snapshots/{version_id}`（`ADMIN`/`ANALYST`）
  - `GET /api/v1/audit/logs`（仅全区权限 `ADMIN`/`ANALYST`，受限范围账号返回 403）
  - R03 新增路由：
    - `POST /api/v1/snapshots/{version_id}/recompute`（`ADMIN`/`ANALYST`，强制重跑 24 表物化流水线）
    - `GET /api/v1/rules/active`（全角色）、`PUT /api/v1/rules/active`（`ADMIN`/`ANALYST`）、`POST /api/v1/rules/reset`（仅 `ADMIN`）
    - `GET /api/v1/dashboard/filters`、`GET /api/v1/dashboard/overview`、`GET /api/v1/dashboard/online-sales`、`GET /api/v1/dashboard/member-structure`、`GET /api/v1/dashboard/member-assets`（R10.5：`kpis.recharge` 与 `kpis.pickup` 新增年度累计 `ytd_wan`/`ytd_month_count`/`ytd_months`，新增 `coupon_issuance` 4409 券发放核销效率模块）、`GET /api/v1/dashboard/stores/{store_name}`（全角色，内置 `user.scope_supervisors` 行级数据隔离）
  - R04 新增路由：
    - `GET /api/v1/dashboard/export-xlsx`（参数 `page=overview|online_sales|member_structure|member_assets` 及全量筛选条件，全角色可读并执行行级隔离，返回 3 工作表含口径说明的 `.xlsx`）
    - `GET /api/v1/auth/preferences`、`PUT /api/v1/auth/preferences`（持久化用户主题换肤偏好）
    - SPA 静态托管（当 `frontend/dist/index.html` 存在时自动挂载根路径回退，`/api/*` 严格保留 404）
  - R05 / R10.4 规则路由：
    - `GET /api/v1/rules/stores`（返回当前快照全部门店原始与生效维度及 13 类 EC 邀约任务列表，执行 `scope_supervisors` 行级过滤）
    - `POST /api/v1/rules/preview`（仅全区权限 `ADMIN`/`ANALYST`，受限账号或 `VIEWER` 返回 403；`MetricsEngine._load_context` 纵深防御基于已落库规则判定行级准入，纯内存实时试算四页 KPI 与三维度排名 Diff，绝不写库）
    - `GET /api/v1/rules/history`（历史规则版本列表）、`PUT /api/v1/rules/active` / `POST /api/v1/rules/reset` / `POST /api/v1/rules/{rule_id}/activate`（受限范围账号一律 403）
  - R06 新增路由：
    - `GET /api/v1/ai/status`（全角色，返回当前 LLM 通道与就绪状态，零明文密钥）
    - `GET /api/v1/ai/brief/current`（全角色，执行 `scope_supervisors` 行级隔离，返回当前版本+规则+筛选缓存简报或即时确定性异常扫描）
    - `POST /api/v1/ai/brief/generate`（`force_deterministic=False` 需 `ADMIN`/`ANALYST`；`force_deterministic=True` 允许全角色零费用规则直出；无 Key 自动优雅降级）
    - `GET /api/v1/ai/brief/history`、`GET /api/v1/ai/brief/{report_id}`、`GET /api/v1/ai/brief/{report_id}/export`（全角色，严格按 `scope_supervisors` 隔离，导出 UTF-8 Markdown 简报）
  - R07 / R07.1 新增路由：
    - `POST /api/v1/ai/view-patch`（全角色，受限 `NLViewPatchRequest(extra="forbid")`；成本边界对齐 R06：`VIEWER` 自动走零费用确定性中文解析，仅 `ADMIN`/`ANALYST` 调用 `LLMGateway.chat_structured_with_repair(..., ViewPatchSpec)` 并在无 Key/异常时优雅降级；严格经白名单与 `scope_supervisors` 行级防越权校准，记录 `NL_VIEW_PATCH` 费用审计）
    - `GET /api/v1/views`（返回当前用户个人视角 + 全员共享视角）、`POST /api/v1/views`（仅 `ADMIN`/`ANALYST` 可发布 `is_shared=True` 共享视角；受限运营负责人账号禁止保存越权 `supervisor` 视角，返回 403）、`PUT /api/v1/views/{view_id}`（同步校验 `scope_supervisors`）、`DELETE /api/v1/views/{view_id}`（个人仅改删本人视角，`ADMIN` 可管理共享视角，跨用户越权返回 403）
  - R08 新增路由：
    - `GET /api/v1/report-layout`（全角色，返回个人列显隐/列序/个人派生列、团队共享派生列、生效合并派生列、内置列目录、可用数值变量目录与公式示例）
    - `PUT /api/v1/report-layout`（全角色，`ReportLayoutUpdateRequest(extra="forbid")`，保存单页个人列显隐、列序与个人派生列，`store_name` 锁定不可隐藏）
    - `POST /api/v1/report-layout/reset`（全角色，`ReportLayoutResetRequest(extra="forbid")`，一键恢复单页或全部页面个人默认列布局）
    - `PUT /api/v1/report-layout/shared`（仅 `ADMIN`/`ANALYST`，`VIEWER` 返回 403；发布团队共享派生列并写入 `AuditLogORM`）
    - `POST /api/v1/report-layout/validate-formula`（全角色，`FormulaValidateRequest(extra="forbid")`，校验 AST 安全白名单并对当前版本前 3 家授权门店试算结果，严格受 `scope_supervisors` 隔离）
    - 既有四页看板路由（`/dashboard/{overview,online-sales,member-structure,member-assets}`）与 `/dashboard/export-xlsx` 同步支持自动注入当前用户生效派生列、按派生列排序，并在导出 `.xlsx` 时融合列显隐、列序、派生列与扩展卡片汇总
  - R08.1 新增路由与启动入口升级：
    - `GET /api/v1/ai/model-config`（全登录角色可读当前脱敏模型配置、生效来源与 `models.yaml` 预设模板列表，零明文密钥回显）
    - `PUT /api/v1/ai/model-config`（仅 `ADMIN`，`ModelConfigUpdateRequest(extra="forbid")`，密钥经 AES-256-GCM 静态加密存 `RuleProfileORM(rule_type="llm_runtime_config")` 并立即热生效、写审计日志）
    - `POST /api/v1/ai/model-config/reset`（仅 `ADMIN`，一键恢复回 `config/models.yaml` + `.env` 默认并写审计日志）
    - `POST /api/v1/ai/model-config/probe`（`ADMIN`/`ANALYST`，`ModelConfigProbeRequest(extra="forbid")`，探测自定义 `base_url` 时仅限 `ADMIN` 且严禁复用任何 DB/环境变量既有密钥；`max_tokens=128` 透出 `finish_reason` 与 `reasoning_tokens` 并拦截空内容假成功；严格受 `STRICT_INNER_MODEL_ONLY` 403 拦截）
  - R09 / R10.4 新增路由与生命周期挂载：
    - `GET /api/v1/admin/users`、`POST /api/v1/admin/users`、`PUT /api/v1/admin/users/{user_id}`（仅 `ADMIN` / `PERM_USER_MANAGE`，输入一律 `extra="forbid"`，仅 `VIEWER` 允许配置非空 `scope_supervisors`，零密码回显，防停用/降权最后活跃管理员返回 409）
    - `GET /api/v1/upstream/auto-sync`（全角色可读，PG 下查 `pg_locks` 返回真实跨 Worker `is_running_now`）、`PUT /api/v1/upstream/auto-sync`（仅 `ADMIN`，`AutoSyncConfigUpdateRequest(extra="forbid")`）、`POST /api/v1/upstream/auto-sync/run-now`（`ADMIN`/`ANALYST` 立即执行一次轮询检查，状态写回不覆写管理员并发修改的配置）
    - `GET /api/v1/dashboard/multi-month-trend` & `GET /api/v1/dashboard/multi-month-trend/export-xlsx`（全角色可读，支持 `months` 逗号勾选及全量顶栏筛选，非激活月过滤残缺草稿，MoM 严格要求相邻自然月并支持跨年，严格受 `scope_supervisors` 隔离，支持一键导出 3 工作表标准 `.xlsx`）
    - 应用 `lifespan` 挂载 `AutoSyncScheduler`：仅当 `cfg.auto_sync_background_enabled=True` 启动后台守护线程，退出时优雅停止
- 启动入口：`backend/main.py`（暴露 `load_dotenv_file()` 与 `app`；启动时自动加载项目根目录 `.env` 且不覆盖显式进程环境变量，默认设置 `AUTO_SYNC_BACKGROUND_ENABLED=true`，支持引导初始管理员账号，生产模式缺失密码 fail-closed 不设弱默认密码）；CORS 跨域读取同时兼容 `CORS_ALLOWED_ORIGINS`（标准键）与 `CORS_ALLOW_ORIGINS`（向后兼容）。

## 13. `core/rules_store.py`（R03）

- 常量：`DEFAULT_RULE_TYPE = "dashboard_bundle"`、`DEFAULT_CORE_INVITE_TASKS`、`DEFAULT_BRAND_MERGE_MAP`、`DEFAULT_LINE_BRAND_MAP`、`DEFAULT_BRAND_LABELS`、`DEFAULT_CHANNEL_RULES`
- Pydantic v2 模型（全量 `extra="forbid"`）：
  - `StoreOverrideRule`、`CaliberSwitches`、`AlertThresholds`、`RuleProfileConfig`（含 `to_canonical_json()`、`compute_rule_hash()`、`resolve_brand()`、`resolve_line()`）
- `default_rule_config() -> RuleProfileConfig`
- `class RuleStore`:
  - `ensure_default_profile() -> dict[str, Any]`
  - `get_active_profile() -> tuple[int, str, RuleProfileConfig]`
  - `get_active_profile_dict() -> dict[str, Any]`
  - `update_active_profile(config, *, name=None, actor_username="system", actor_role="ANALYST") -> dict[str, Any]`
  - `reset_to_default(*, actor_username="system", actor_role="ADMIN") -> dict[str, Any]`
  - `list_profile_history(*, limit=20) -> list[dict[str, Any]]`（R05）
  - `activate_profile_by_id(rule_id, *, actor_username="system", actor_role="ANALYST") -> dict[str, Any]`（R05，失败抛 `RuleNotFoundError`）

## 14. `core/etl_pipeline.py`（R03）

- 异常：`EtlError(RuntimeError)`
- `@dataclass(frozen=True) class MaterializeResult`:
  `version_id: str`, `store_count: int`, `daily_row_count: int`, `segment_row_count: int`, `parsed_report_count: int`, `already_materialized: bool`
- `class RetailEtlPipeline`:
  - `is_materialized(version_id: str) -> bool`
  - `ensure_coupon_4411_materialized(version_id: str) -> int`（R08：为旧已物化快照按需单表快速补刷 `bi_4411_current` 券核销切片至 `FactMemberSegmentORM(segment_type="coupon_4411")`，幂等零重读全量 24 表）
  - `ensure_coupon_4409_materialized(version_id: str) -> int`（R10.5：按需补刷可选扩展表 `bi_4409_current` 至 `FactMemberSegmentORM(segment_type="coupon_4409" / "coupon_4409_amt")`，旧 24 表快照无此文件时静默跳过并写 `coupon_4409_checked=True` 防重复扫盘）
  - `materialize_version(version_id: str, *, parsed_reports=None, force=False) -> MaterializeResult`（将不可变原件经 R01 24 表及可选扩展表解析内核物化为纯 `Decimal` 元与整型基础分子/分母事实，原子写入 4 张维/事实表并写回 `reconciliation_json["materialized_at"]` 东八区时间戳用于跨 Worker 缓存失效；R08.1 修复 `force=True` 或缺少 `core_sales_exact_match`/`bi_4406_sales_reference_match` 时无条件重跑 `verify_batch_reconciliation(parsed)` 刷新升级旧快照核对状态）

## 15. `core/metrics_engine.py`（R03）

- 异常：`MetricsError(RuntimeError)`、`MetricsNotFoundError(MetricsError)`
- `@dataclass(frozen=True) class DashboardFilter`:
  `version_id`, `line`, `supervisor`, `brand`, `biz_type`, `hide_closed_zero`, `keyword`, `sort_by`, `sort_asc`, `scope_supervisors`, `rule_override`
- `class MetricsEngine`:
  - `clear_cache() -> None`（R10.7：线程安全有界 LRU 查询缓存 `maxsize=64`，键严格纳入 `(endpoint, version_sigs_with_recon_sha16, rule_id, rule_hash, filter_sig, scope_supervisors)` 并深拷贝隔离读写；`rule_override` 试算不入缓存，重算写入 `materialized_at` 或改规则后立即失效）
  - `get_filter_options(*, version_id=None, scope_supervisors=(), rule_override=None) -> dict[str, Any]`
  - `get_overview(flt: DashboardFilter) -> dict[str, Any]`（第 1 页：7 KPI 卡 + 四维按完成率降序排名 + 每日全渠道/同期趋势 + R08 `weekly_wow` 近 7 天/自然周环比进度 + 13 列单店明细）
  - `get_online_sales(flt: DashboardFilter) -> dict[str, Any]`（第 2 页：4 KPI 卡 + 双商城拆分构成 + EC 朋友圈/群发/邀约进度 + 13 列单店明细）
  - `get_member_structure(flt: DashboardFilter) -> dict[str, Any]`（第 3 页：5 KPI 卡含 `gold_birthday_count: None` + 4 档等级含 `4113_prior` 同比 + 4 档消费时长 + 19 列二级分组单店明细）
  - `get_member_assets(flt: DashboardFilter) -> dict[str, Any]`（第 4 页：6 KPI 卡含 `积分消化率 = 消化 ÷ 新增` + R10.5/R10.7 批量 SQL 聚合年度累计充值/提货 YTD + 礼品核销 `4406/4407` + 金卡+礼品参考标注 + R10.5 `coupon_issuance` 4409 发券核销效率 + R08 `coupon_redemption` 4411 券核销统计与券类别分布 + 12 列单店明细）
  - `get_store_detail(store_name: str, flt: DashboardFilter) -> dict[str, Any]`（单店四页综合详情，严格执行 `scope_supervisors` 行级权限）
  - `list_store_dimensions(*, version_id=None, scope_supervisors=()) -> dict[str, Any]`（R05）
  - `preview_rule_diff(draft_config: RuleProfileConfig, *, version_id=None, scope_supervisors=()) -> dict[str, Any]`（R05，零落库、零重读实时试算对比）
  - `list_known_supervisors() -> list[str]`（R09，提取当前激活快照与规则覆写中的运营负责人清单供账号权限分配）
  - `get_multi_month_trend(flt: DashboardFilter, *, months=()) -> dict[str, Any]`（R09/R10.7：批量 `WHERE version_id IN (...)` 查询 `DimStoreORM`、`FactStoreMonthlyORM` 及必要 `FactMemberSegmentORM`，严禁加载 `FactStoreDailySalesORM`，默认返回全部可用月份并兼容 `months` 过滤，全 `Decimal` 聚合跨月 15 项核心趋势指标与相邻月 MoM/YoY，严格执行 `scope_supervisors` 行级隔离，与单月四页核算 100% 一致）

## 16. `core/export_excel.py`（R04 / R08）

- 类型：`ExportPageKind = Literal["overview", "online_sales", "member_structure", "member_assets"]`
- 常量：`PAGE_LABELS`
- `build_dashboard_export_xlsx(page: ExportPageKind, data: dict[str, Any], *, hidden_columns=(), column_order=(), derived_columns=()) -> tuple[str, bytes]`（生成含「单店明细」「汇总与结构」「指标口径与勾稽说明」三张工作表的标准化 `.xlsx`；R08 支持按用户自定义列显隐/列序与安全 AST 派生列同步导出，锁定店铺首列不可隐藏，并在汇总页附 `周环比进度`/`4411 券核销分布`、口径页附派生公式定义，零明文 PII）
- `build_multi_month_trend_export_xlsx(trend_data: dict[str, Any]) -> tuple[str, bytes]`（R10.4：生成含「月度趋势明细」「趋势概览与筛选范围」「口径说明」三张工作表的多月对比标准 `.xlsx`，零明文 PII）

## 17. `core/time_utils.py`、`core/llm_gateway.py`、`core/anomaly_detector.py`、`core/ai_brief_service.py`（R06）

- `core/time_utils.py`：
  - `CN_TZ = timezone(timedelta(hours=8))`、`now_cn()`、`to_cn_datetime(dt)`（兼容 SQLite 丢失时区后缀的 naive UTC 读回）、`format_cn_iso(dt)`（输出 `+08:00` 标准 ISO）、`format_cn_display(dt)`（`YYYY-MM-DD HH:MM:SS`）。全站快照/规则/审计/AI 简报时间与 `_new_version_id()` 统一采用北京时间。
- `core/llm_gateway.py`（配合 `config/models.yaml`，R06 / R08.1）：
  - 异常：`LLMGatewayError`、`LLMNotConfiguredError`、`InnerModelHostForbiddenError`、`StructuredRepairError`、`LLMRuntimeConfigError`
  - 配置结构：统一解析团队标准扁平 `envs`（`default_env: prod`、`envs.demo` 智谱 `glm-5.3-flash` / `ZHIPU_API_KEY`、`envs.prod` 企业内网 `http://10.0.2.81:3000/v1` / `PRIVATE_API_KEY`、`models.{flagship,flash}`、`pricing.{prompt_per_1m,completion_per_1m}` 与 `chat_options.{reasoning_effort}`）并向 `/chat/completions` 请求体透传 `chat_options`，同时兼容旧 `environments` 格式
  - 函数与存储：`sanitize_text()`、`sanitize_messages()`、`calculate_cost_rmb()`、`is_inner_or_whitelisted_host()`、`class LLMRuntimeConfigStore`（复用 `RuleProfileORM(rule_type="llm_runtime_config")`，AES-256-GCM 加密存储自定义 API Key）
  - `class LLMGateway`：`is_configured()`、`get_status()`、`get_presets()`、`get_model_config_view()`、`update_runtime_config()`、`reset_runtime_config()`、`probe_connection()`、`chat()`、`chat_structured_with_repair()`
- `core/anomaly_detector.py`：
  - `build_fact_bundle_and_anomalies(*, overview, online, member_structure, member_assets, thresholds, filter_summary) -> tuple[dict, list[dict]]`（100% 确定性扫描四页指标与 R05 阈值，生成唯一 `fact_id` 索引的零 PII `FactBundle` 及红/黄/绿异常关注清单）
- `core/ai_brief_service.py`（R06 / R06.1）：
  - Pydantic v2 模型（`extra="forbid"`）：`BriefPoint`、`BriefRiskPoint`、`BriefActionItem`、`AiBriefStructured`
  - 核心函数：`verify_brief_facts()`（确定性校验所有引用 `fact_id` 与正文带单位数值，拦截编造幻觉）、`build_deterministic_brief()`（无 Key/规则快速模式/网关异常/复核不通过时优雅降级）、`render_brief_markdown()`
  - `class AiBriefService`：`get_llm_status()`、`get_current_brief_or_scan()`、`generate_brief()`（LLM 已配置时缓存仅命中 `generation_mode="llm"` 不被旧降级缓存阻挡；LLM 首次 `verify_brief_facts` 不通过时定向回灌修正 1 次，复核仍不通过自动降级为确定性规则简报确保零编造数字；复用 `AiReportORM` 与 `AuditLogORM` 费用账本）、`list_history()`、`get_report()`、`export_report_markdown()`（清洗 Windows 非法文件名字符 `: \ / * ? " < > |`）

## 18. `core/nl_view_service.py`（R07 / R07.1）

- 异常：`ViewPatchError(ValueError)`、`SavedViewNotFoundError(LookupError)`、`SavedViewPermissionError(PermissionError)`
- 常量：`PAGE_LABELS`、`PAGE_NUMERIC_COLUMNS`、`PAGE_SORT_COLUMNS`、`ALL_VALID_SORT_COLUMNS`、`ALL_VALID_NUMERIC_COLUMNS`
- Pydantic v2 模型（全量 `extra="forbid"`）：
  - `ViewHighlightRule`（`field` 强校验为合法数值列、`op: lt|lte|gt|gte|eq`、`value`、`label`、`tone: warn|good|accent`）
  - `ViewPatchSpec`（`target_page: overview|online_sales|member_structure|member_assets|None`、`reset_filters`、`line`/`supervisor`/`brand`/`biz_type`/`hide_closed_zero`/`keyword`、`sort_by`/`sort_asc`、`highlight`、`top_n: 1..200`、`explanation`；跨页非法排序/高亮列由模型校验直接拦截）
  - `SavedViewSpec`（持久化常用视角配置结构，复用 `SavedViewORM.view_spec_json`）
- 公开函数与类：
  - `parse_nl_view_deterministic(...) -> ViewPatchSpec`（无 Key 或降级时的确定性中文自然语言意图解析器；R07.1 优先匹配显式 `按/根据<指标>` 排序列，负向语义未显式要求降序时默认升序）
  - `validate_and_clamp_patch(...) -> tuple[ViewPatchSpec, DashboardPageKey, list[str], bool]`（白名单对齐、品牌合并 `L→N`、业态别名对齐及 `scope_supervisors` 行级硬防越权拦截）
  - `class NLViewService`：`parse_view_patch()`、`list_saved_views()`、`create_saved_view(..., scope_supervisors=())`、`update_saved_view(..., scope_supervisors=())`、`delete_saved_view()`（所有时间字段经 `format_cn_iso()` 输出 `+08:00` 北京时间，保存与更新均校验 `scope_supervisors` 行级边界）

## 19. `core/ast_formula.py`（R08）

- 异常：`FormulaValidationError(ValueError)`、`ReportLayoutPermissionError(PermissionError)`
- 常量：`SHARED_DERIVED_RULE_TYPE = "shared_derived_columns"`、`PAGE_BUILTIN_COLUMNS`、`FORMULA_EXAMPLES_BY_PAGE`
- Pydantic v2 模型（全量 `extra="forbid"`）：`DerivedColumnSpec`、`PageReportLayout`、`ReportLayoutConfig`
- 安全 AST 核心函数（严禁 `eval`/`exec`，全程 `Decimal` + `ROUND_HALF_UP`）：
  - `validate_formula_expression(expression: str, page: DashboardPageKey) -> list[str]`（严格白名单校验：仅允许当前页 `PAGE_NUMERIC_COLUMNS` 变量名、数字常量不含 `bool`、括号、`+`/`-`/`*`/`/` 与一元正负号，拦截函数调用、属性/下标访问、幂运算、双下划线、超长/超深/超节点）
  - `evaluate_formula_decimal(expression: str, row: Mapping[str, Any], *, page: DashboardPageKey, digits: int = 2) -> float | None`（除零或任一操作数为 `None` 安全返回 `None`）
  - `evaluate_derived_columns_for_rows(page, rows, derived_columns) -> list[dict[str, Any]]`
  - `get_formula_variables_catalog(page) -> list[dict[str, str]]`、`validate_page_layout(page, layout, *, extra_valid_keys=()) -> PageReportLayout`
- `class ReportLayoutService`（零表结构变更：个人布局复用 `UserORM.preferences_json["report_layout"]`，团队共享派生列复用 `RuleProfileORM(rule_type="shared_derived_columns")`）：
  - `get_shared_derived_map()`、`get_personal_layout(user_id)`、`get_effective_page_bundle(user_id, page)`、`get_full_layout_payload(user_id, role)`、`update_personal_page_layout(...)`、`reset_personal_layout(...)`、`update_shared_derived_columns(...)`

## 20. `core/auto_sync_scheduler.py`（R09）

- 常量：`AUTO_SYNC_RULE_TYPE = "auto_sync_config"`、`AUTO_SYNC_RULE_NAME`
- Pydantic v2 模型：`AutoSyncConfig(extra="forbid")`（`enabled`、`interval_minutes: 5..1440`、`area_code`、`connection_name`、`schedule_window: all_day|work_hours`、`work_start_hour`、`work_end_hour`）
- `class AutoSyncScheduler`（复用 `RuleProfileORM` 持久化配置与最近运行状态，零表结构变更）：
  - `get_status(*, role="VIEWER") -> dict[str, Any]`（返回配置、东八区最近检查/下次预计时间、结果摘要与累计新入库次数）
  - `update_config(new_cfg, *, actor_username, actor_role) -> dict[str, Any]`（持久化配置、写入审计并唤醒守护线程重算下次间隔）
  - `run_once(*, manual=False, actor_username="auto_sync", actor_role="SYSTEM", now_dt=None) -> dict[str, Any]`（线程锁保护、工作时段判定、依赖 R02 同批次 SHA-256 幂等去重实现无新批次零下载跳过、发现新批次自动拉取校验入库并调用 `etl_pipeline.materialize_version()` 自动物化激活）
  - `start() -> bool` / `stop(timeout=2.0) -> None`（仅当 `settings.auto_sync_background_enabled=True` 时启动守护线程，支持毫秒级优雅退出）

## 21. `frontend/`（R04 / R05 / R05.1 / R06 / R07 / R08 / R08.1 / R09 · Vue 3 + TypeScript + Vite + ECharts 5）

- 主题系统（`frontend/src/themes.ts`）：6 组浅色主调预设（`teal`、`azure`、`sand`、`lilac`、`rose`、`obsidian`），CSS 变量与 ECharts 色板同步联动，支持 `localStorage` 与 `/api/v1/auth/preferences` 持久化。
- 统一时间格式化、行高亮与动态列工具（`frontend/src/utils/format.ts`、`frontend/src/utils/highlight.ts`、`frontend/src/utils/tableLayout.ts`）：`fmtDateTimeCn()` / `fmtShortTimeCn()` 兼容历史库无时区后缀的 UTC 字符串自动补 `Z` 转东八区北京时间展示；`matchesHighlightRule()` / `rowHighlightClass()` / `applyTopN()` 支持确定性单店行高亮与前 N 条聚焦；`resolveVisibleColumns()` / `formatDerivedCell()` / `layoutCustomBadge()` 支持四页单店明细动态列显隐、列序与派生列渲染。
- 四页固定看板、单店抽屉与自助列配置抽屉：`OverviewPage.vue`（含 R08 可折叠「周环比进度」卡片）、`OnlineSalesPage.vue`、`MemberStructurePage.vue`（支持动态二级分组表头与跨组自定义列序平滑切换）、`MemberAssetsPage.vue`（含 R08 可折叠「券核销统计（4411）」卡片及 ECharts 类别柱状图）、`ColumnConfigModal.vue`（四页单店表工具栏「列设置 / 派生指标」抽屉：列显隐/上移下移/个人与团队共享安全公式编辑/实时试算/一键恢复默认）、`StoreDetailDrawer.vue`、`CaliberModal.vue`（四页单店表支持三态排序循环、按派生列排序与「恢复默认排序」一键复位）。
- 自然语言分析视角与常用视角管理（R07）：`NlViewBar.vue`（自然语言指令输入、快捷示例、视角解释与高亮命中胶囊、一键撤销恢复至应用前状态、中文错误/防越权提示）、`SavedViewsModal.vue`（个人/团队共享视角保存、应用、共享切换与安全删除）。
- 经营简报与重点关注清单（R06）：`AiBriefView.vue`（联动顶栏全局筛选与版本切换，支持实时确定性异常扫描、红/黄/绿与板块筛选、异常门店一键直达单店详情、一键生成/规则快速生成/复制发群/导出 Markdown、确定性 `fact_id` 事实核验底表与历史简报切换）。
- 数据管理与版本快照中心：`DataCenterView.vue`、`UpstreamConnModal.vue`（默认地址 `http://10.0.2.103` 并自动剔除末尾 `/collect`，支持行者采集「只读密钥（推荐）」与「账号登录」双模式配置、连通探测、一键跨机拉数、手工 ZIP/单表上传、分级核对状态与可点击「多源销售与汇总核对明细弹窗」、24 表清单与原件下载、版本激活/重算/删除）。
- 自助规则工作台（R05）：`RuleWorkbenchView.vue`（5 项口径开关、EC 13 类邀约白名单、门店归属覆写表、品牌合并/条线/渠道字典、红黄绿阈值联动、实时试算对比预览与历史规则一键回滚）；开发默认端口锁定 Vite `5175`、代理后端 `8015`。
- 模型配置管理与多页保活（R08.1）：顶栏与「经营简报」均提供「模型配置」入口与 `ModelConfigModal.vue`（一键套用 `models.yaml` 预设、自定义地址/模型/加密密钥/思考深度/单价、连通探测、恢复默认与即时状态刷新）；`App.vue` 通过懒挂载 + `v-show` 保活 `DataCenterView` / `RuleWorkbenchView` / `AiBriefView` / 四页看板，保留规则草稿与后台进行中任务状态，登录/退出经会话 `key` 隔离重置；`DataCenterView.vue` 核对明细弹窗兼容识别旧版口径快照并提示点击「重算」升级。
- 账号权限、自动同步调度与多月趋势（R09）：顶栏管理员专属「账号权限」入口与 `UserAccessModal.vue`（账号创建/编辑、角色分配、`scope_supervisors` 运营负责人多选勾选、密码重置与启停保护）；`DataCenterView.vue` 新增「定时自动同步调度」控制卡片（启用开关、间隔、时段窗口、立即检查拉取与东八区最近检查摘要）；顶栏新增「多月趋势」页签与 `MultiMonthTrendPage.vue`（对比月份勾选条、单月基线友好提示、双 ECharts 组合趋势图与月度对比明细表，同样保活并服从顶栏筛选与行级隔离）。

## 22. `scripts/` 与 `deploy/` 容器化封板契约（R10）

- `scripts/migrate_sqlite_to_pg.py`：
  - 常量：`ALL_12_TABLES`（严格对齐 `core/db_models.py` 12 张核心表，PG16 归属 `schema="retail"`）
  - 数据类：`TableMigrationStat`、`MigrationParityReport`、`MigrationReport`
  - 核心函数：`migrate_sqlite_to_postgres(sqlite_path, target_url, *, truncate_target=False, dry_run=False, verify_only=False, master_key=None, allow_sqlite_target_for_test=False) -> MigrationReport`、`verify_migration_parity(sqlite_path, target_engine, *, master_key=None) -> MigrationParityReport`（原子事务写入 + 幂等 `ON CONFLICT DO NOTHING` + 12 张表 PG `serial` 序列同步 + 12 表行数/核心金额 `Decimal` 精确合计/AES-256-GCM 密文与可选解密冒烟/快照清单与文件 SHA-256 全量验真；CLI 强校验目标必须为 `postgresql+psycopg://`）。
- `scripts/bootstrap_admin.py`：幂等创建或经 `--reset` 重置系统管理员账号（拒绝少于 8 位弱口令），供 `install.sh` 与运维命令行复用。
- 单编排与脚本套件：
  - 根目录统一单个 `docker-compose.yml`（严禁拆分 `docker-compose.prod.yml`）：`postgres:16.8-alpine`（仅绑 `127.0.0.1:${POSTGRES_PORT:-15435}:5432`）、`retailinsight-app:<APP_VERSION>`、`retailinsight-nginx:<APP_VERSION>`（映射 `${NGINX_HTTP_PORT:-8085}:80`），全绑定 `./data/` 与只读 `./config` 挂载；
  - `deploy/{Dockerfile.app,Dockerfile.nginx,nginx/nginx.conf,.env.docker.example,ctl.sh,scripts/build_offline_bundle.ps1}`、`install.sh`、`scripts/dev_env.ps1`（自动递增避让 `8085`/`15435` 占用且强制跳过禁用端口 `80`/`8081`，同步写回 `.env` 与 `CORS_ALLOWED_ORIGINS`）；
  - `tests_pg/`（`RETAILINSIGHT_PG_TEST_URL` 指向 `*_test` 专用库，未就绪时清晰 skip 并输出启动命令；就绪时全量验真 PG16 12 表建表与 `NUMERIC(18, scale)` 类型、24 表物化四方 6 位勾稽、RBAC 隔离、AST 派生列与迁移验真）。
