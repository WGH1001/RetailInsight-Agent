# -*- coding: utf-8 -*-
"""R01 · 应用配置模型（环境变量驱动，禁止硬编码敏感信息）。"""
from __future__ import annotations

import os
from typing import Mapping

from pydantic import BaseModel, Field, SecretStr


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def _parse_clamped_int(raw: str | None, default: int, lo: int, hi: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    return max(lo, min(val, hi))


class AppSettings(BaseModel):
    model_env: str = "demo"
    strict_inner_model_only: bool = False
    database_url: str = ""
    sqlite_db_path: str = "data/retailinsight.db"
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    snapshots_dir: str = "data/snapshots"
    pii_hash_salt: str = "retailinsight-dev-salt-change-me"
    vault_master_key_env: str = "VAULT_MASTER_KEY"
    jwt_secret_key_env: str = "JWT_SECRET_KEY"
    jwt_expire_minutes: int = Field(default=480, ge=5)
    max_excel_file_mb: int = Field(default=100, ge=1)
    max_zip_uncompressed_mb: int = Field(default=256, ge=1)
    default_area_code: str = "QY1201"
    default_region_name: str = "东北区域"
    live_batch_dir: str = ""
    llm_config_path: str = "config/models.yaml"
    llm_model: str = ""
    llm_base_url: str = ""
    llm_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    zhipu_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    zhipu_base_url: str = ""
    siliconflow_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    siliconflow_base_url: str = ""
    private_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    private_base_url: str = ""
    inner_llm_host_whitelist: str = ""
    llm_timeout_sec: float = Field(default=60.0, gt=1.0, le=300.0)
    auto_sync_background_enabled: bool = False
    snapshot_auto_cleanup_enabled: bool = False
    snapshot_keep_current_month: int = Field(default=5, ge=1, le=30)
    snapshot_keep_history_month: int = Field(default=1, ge=1, le=12)
    snapshot_incomplete_ttl_days: int = Field(default=3, ge=0, le=90)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AppSettings":
        src = env if env is not None else os.environ
        timeout_raw = src.get("LLM_TIMEOUT_SEC", "60").strip()
        try:
            timeout_val = float(timeout_raw) if timeout_raw else 60.0
        except ValueError:
            timeout_val = 60.0
        return cls(
            model_env=src.get("MODEL_ENV", "demo").strip() or "demo",
            strict_inner_model_only=_parse_bool(src.get("STRICT_INNER_MODEL_ONLY"), False),
            database_url=src.get("DATABASE_URL", "").strip(),
            sqlite_db_path=src.get("SQLITE_DB_PATH", "data/retailinsight.db").strip() or "data/retailinsight.db",
            db_pool_size=int(src.get("DB_POOL_SIZE", "5")),
            db_max_overflow=int(src.get("DB_MAX_OVERFLOW", "10")),
            snapshots_dir=src.get("SNAPSHOTS_DIR", "data/snapshots").strip() or "data/snapshots",
            pii_hash_salt=src.get("PII_HASH_SALT", "retailinsight-dev-salt-change-me").strip()
            or "retailinsight-dev-salt-change-me",
            vault_master_key_env=src.get("VAULT_MASTER_KEY_ENV", "VAULT_MASTER_KEY").strip() or "VAULT_MASTER_KEY",
            jwt_secret_key_env=src.get("JWT_SECRET_KEY_ENV", "JWT_SECRET_KEY").strip() or "JWT_SECRET_KEY",
            jwt_expire_minutes=int(src.get("JWT_EXPIRE_MINUTES", "480")),
            max_excel_file_mb=int(src.get("MAX_EXCEL_FILE_MB", "100")),
            max_zip_uncompressed_mb=int(src.get("MAX_ZIP_UNCOMPRESSED_MB", "256")),
            default_area_code=src.get("DEFAULT_AREA_CODE", "QY1201").strip() or "QY1201",
            default_region_name=src.get("DEFAULT_REGION_NAME", "东北区域").strip() or "东北区域",
            live_batch_dir=src.get("RETAILINSIGHT_LIVE_BATCH_DIR", "").strip(),
            llm_config_path=src.get("LLM_CONFIG_PATH", "config/models.yaml").strip() or "config/models.yaml",
            llm_model=src.get("LLM_MODEL", "").strip(),
            llm_base_url=src.get("LLM_BASE_URL", "").strip(),
            llm_api_key=SecretStr(src.get("LLM_API_KEY", "").strip()),
            zhipu_api_key=SecretStr(src.get("ZHIPU_API_KEY", "").strip()),
            zhipu_base_url=src.get("ZHIPU_BASE_URL", "").strip(),
            siliconflow_api_key=SecretStr(src.get("SILICONFLOW_API_KEY", "").strip()),
            siliconflow_base_url=src.get("SILICONFLOW_BASE_URL", "").strip(),
            private_api_key=SecretStr(src.get("PRIVATE_API_KEY", "").strip()),
            private_base_url=src.get("PRIVATE_BASE_URL", "").strip(),
            inner_llm_host_whitelist=src.get("INNER_LLM_HOST_WHITELIST", "").strip(),
            llm_timeout_sec=max(5.0, min(timeout_val, 300.0)),
            auto_sync_background_enabled=_parse_bool(src.get("AUTO_SYNC_BACKGROUND_ENABLED"), False),
            snapshot_auto_cleanup_enabled=_parse_bool(src.get("SNAPSHOT_AUTO_CLEANUP_ENABLED"), False),
            snapshot_keep_current_month=_parse_clamped_int(src.get("SNAPSHOT_KEEP_CURRENT_MONTH"), 5, 1, 30),
            snapshot_keep_history_month=_parse_clamped_int(src.get("SNAPSHOT_KEEP_HISTORY_MONTH"), 1, 1, 12),
            snapshot_incomplete_ttl_days=_parse_clamped_int(src.get("SNAPSHOT_INCOMPLETE_TTL_DAYS"), 3, 0, 90),
        )
