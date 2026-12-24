# INTERFACE · RetailInsight-Agent 核心模块接口契约

> 原则：任何被下游卡或 `backend/` 引用的公开函数、类、dataclass、ORM 模型与异常签名在此锁定；改动签名时须在同卡内同步本文件。

---

## 1. `backend/version.py`（R01）

- `APP_VERSION: str = "0.1.0"`（应用唯一版本号事实源，日常开发冻结，仅正式发版递增）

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

## 6. `core/report_catalog.py`（R01）

- `EXPECTED_REPORT_COUNT: int = 24`（锁定上游 WebOperon V1.1.0 / W35.8 的 24 份标准报表）
- `@dataclass(frozen=True) class ReportCatalogItem`: `report_key`, `name`, `system`, `period`, `area_policy`, `file_ext`, `contains_pii`, `summary_row_markers`, `description`
- `REPORT_CATALOG: tuple[ReportCatalogItem, ...]`（24 项）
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
  - `REPORT_PARSERS: dict[str, ParserFn]`（24 个 `report_key` 全部注册）
  - `def parse_report_file(report_key: str, file_path: Path | str, *, pii_salt: str = ..., target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult`
  - `def parse_manifest_batch(batch_dir: Path | str, *, pii_salt: str = ..., target_region: str = "东北区域", area_code: str = "QY1201") -> dict[str, ParsedReportResult]`
  - `def verify_batch_reconciliation(parsed: Mapping[str, ParsedReportResult]) -> dict[str, Any]`（执行 `2106 == 4203 == 2101 == 4406` 四方精确勾稽、`4406/4407` 去汇总勾稽、`4104` 去合计勾稽等确定性校验）
