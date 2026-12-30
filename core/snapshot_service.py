# -*- coding: utf-8 -*-
"""R02 · 不可变数据版本快照服务（WebOperon 同步 + 手动 ZIP/单表上传 + 版本切换 + 审计）。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gc
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import zipfile

import httpx
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.crypto import (
    decrypt_secret,
    encrypt_secret,
    mask_secret_preview,
    resolve_master_key_bytes,
)
from core.db_models import (
    AiReportORM,
    AuditLogORM,
    DatasetFileORM,
    DatasetVersionORM,
    DimStoreORM,
    FactMemberSegmentORM,
    FactStoreDailySalesORM,
    FactStoreMonthlyORM,
    RuleProfileORM,
    UpstreamConnectionORM,
)
from core.etl_pipeline import _get_version_lock, _pg_advisory_key
from core.excel_reader import ExcelSecurityError, compute_file_sha256
from core.parsers import parse_report_file, verify_batch_reconciliation
from core.report_catalog import (
    CORE_REPORT_KEYS,
    EXPECTED_REPORT_COUNT,
    OPTIONAL_REPORT_KEYS,
    REPORT_CATALOG,
    REPORT_CATALOG_MAP,
)
from core.settings import AppSettings
from core.time_utils import format_cn_iso, now_cn, to_cn_datetime
from core.weboperon_client import IntegrityMismatchError, WebOperonClient

# PostgreSQL 多 Worker 快照写操作串行咨询锁固定整数键
SNAPSHOT_WRITE_PG_LOCK_KEY = 2026122901
_SNAPSHOT_WRITE_LOCKS_GUARD = threading.Lock()
_SNAPSHOT_WRITE_RLOCKS: dict[str, threading.RLock] = {}
_SNAPSHOT_LOCK_TLS = threading.local()

# R10.7 · 跨 Worker 后台批量同步历史月运行状态（复用 RuleProfileORM，零改表）与串行咨询锁
BATCH_SYNC_RULE_TYPE = "batch_sync_runtime"
BATCH_SYNC_RULE_NAME = "后台批量同步历史月运行状态"
BATCH_SYNC_PG_LOCK_KEY = 2026123001
BATCH_SYNC_STALE_TIMEOUT_SECONDS = 3600
_BATCH_SYNC_LOCKS_GUARD = threading.Lock()
_BATCH_SYNC_LOCKS: dict[str, threading.Lock] = {}


def _get_batch_sync_lock(lock_scope: str) -> threading.Lock:
    with _BATCH_SYNC_LOCKS_GUARD:
        lk = _BATCH_SYNC_LOCKS.get(lock_scope)
        if lk is None:
            lk = threading.Lock()
            _BATCH_SYNC_LOCKS[lock_scope] = lk
        return lk


def _get_snapshot_write_rlock(lock_scope: str) -> threading.RLock:
    with _SNAPSHOT_WRITE_LOCKS_GUARD:
        lk = _SNAPSHOT_WRITE_RLOCKS.get(lock_scope)
        if lk is None:
            lk = threading.RLock()
            _SNAPSHOT_WRITE_RLOCKS[lock_scope] = lk
        return lk


def _purge_version_db_rows(session: Session, version_id: str) -> None:
    """统一清理指定快照的全部 7 张关联业务表，杜绝数据库孤儿行。"""
    session.execute(delete(DimStoreORM).where(DimStoreORM.version_id == version_id))
    session.execute(delete(FactStoreMonthlyORM).where(FactStoreMonthlyORM.version_id == version_id))
    session.execute(delete(FactStoreDailySalesORM).where(FactStoreDailySalesORM.version_id == version_id))
    session.execute(delete(FactMemberSegmentORM).where(FactMemberSegmentORM.version_id == version_id))
    session.execute(delete(AiReportORM).where(AiReportORM.version_id == version_id))
    session.execute(delete(DatasetFileORM).where(DatasetFileORM.version_id == version_id))
    session.execute(delete(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id))


class SnapshotError(RuntimeError):
    """快照服务通用异常。"""


class SnapshotNotFoundError(SnapshotError):
    """版本或连接不存在。"""


class SnapshotConflictError(SnapshotError):
    """版本状态冲突（如尝试删除当前激活版本）。"""


class BatchSyncConflictError(SnapshotConflictError):
    """已有后台批量同步任务正在运行中（附带当前 task_id）。"""

    def __init__(self, message: str, *, task_id: str = "") -> None:
        super().__init__(message)
        self.task_id = task_id


@dataclass(frozen=True)
class SyncOutcome:
    version: dict[str, Any]
    idempotent_reused: bool
    fallback_keys: tuple[str, ...] = ()


# 文件名关键词 -> report_key 确定性推断规则（用于手动上传未带 manifest.json 时自动匹配）
_FILENAME_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("2101", "区域"), "bi_2101_area_current"),
    (("2101", "店铺"), "bi_2101_store_current"),
    (("2106", "同期"), "bi_2106_prior"),
    (("2106",), "bi_2106_current"),
    (("4204",), "bi_4204_current"),
    (("4203",), "bi_4203_current"),
    (("4302", "同期"), "bi_4302_prior"),
    (("4302",), "bi_4302_current"),
    (("4112", "同期"), "bi_4112_prior"),
    (("4112",), "bi_4112_current"),
    (("4113", "同期"), "bi_4113_prior"),
    (("4113",), "bi_4113_current"),
    (("4105", "同期"), "bi_4105_prior"),
    (("4105",), "bi_4105_current"),
    (("4104",), "bi_4104_current"),
    (("4115",), "bi_4115_current"),
    (("4404",), "bi_4404_current"),
    (("4406",), "bi_4406_current"),
    (("4407",), "bi_4407_current"),
    (("4409",), "bi_4409_current"),
    (("4411",), "bi_4411_current"),
    (("POS", "充值"), "pos_recharge_current"),
    (("充值消费记录",), "pos_recharge_current"),
    (("朋友圈",), "ec_moment_current"),
    (("群发",), "ec_chat_current"),
    (("邀约任务",), "ec_task_store_current"),
)


def infer_report_key_from_filename(filename: str) -> str | None:
    clean = (filename or "").strip()
    if not clean:
        return None
    low = clean.lower()
    for tokens, key in _FILENAME_RULES:
        if all(tok.lower() in low for tok in tokens):
            return key
    return None


def _safe_basename(filename: str) -> str:
    clean = (filename or "").replace("\\", "/").split("/")[-1].strip()
    if not clean or clean in (".", "..") or "\x00" in clean:
        raise SnapshotError(f"Illegal filename: {filename!r}")
    return clean


def _set_readonly(path: Path) -> None:
    """将已落盘原件标记为只读（跨平台兼容 Windows / Linux）。"""
    try:
        mode = path.stat().st_mode
        path.chmod(mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
    except OSError:
        pass


def _rmtree_readonly(path: Path) -> None:
    def _on_error(func: Any, fpath: str, _exc: Any) -> None:
        try:
            os.chmod(fpath, stat.S_IWRITE | stat.S_IREAD)
            func(fpath)
        except OSError:
            pass

    if path.exists():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_on_error)
        else:
            shutil.rmtree(path, onerror=_on_error)


def _calc_version_disk_bytes(ver_dir: Path, files: Sequence[DatasetFileORM]) -> int:
    db_sum = sum(int(f.size_bytes or 0) for f in files)
    if ver_dir.is_dir():
        disk_sum = 0
        try:
            for entry in ver_dir.rglob("*"):
                if entry.is_file():
                    disk_sum += int(entry.stat().st_size)
        except OSError:
            disk_sum = 0
        if disk_sum > 0:
            return max(disk_sum, db_sum)
    return db_sum


def _new_version_id(prefix: str = "ver") -> str:
    stamp = now_cn().strftime("%Y%m%d%H%M%S")
    return f"{prefix}_{stamp}_{secrets.token_hex(3)}"


def _manifest_sha_signature(manifest: Mapping[str, Any]) -> dict[str, str]:
    reports = manifest.get("reports") or manifest.get("files") or []
    sig: dict[str, str] = {}
    for item in reports:
        if item.get("status") == "success" and item.get("report_key") and item.get("sha256"):
            sig[str(item["report_key"])] = str(item["sha256"]).lower()
    return sig


def _manifest_skipped_keys(manifest: Mapping[str, Any]) -> tuple[str, ...]:
    reports = manifest.get("reports") or manifest.get("files") or []
    skipped: list[str] = []
    for item in reports:
        key = str(item.get("report_key") or "").strip()
        if key and (item.get("status") != "success" or not item.get("filename")):
            skipped.append(key)
    return tuple(skipped)


def _manifest_declared_total(manifest: Mapping[str, Any]) -> int:
    summary = manifest.get("summary")
    if isinstance(summary, Mapping) and summary.get("total") is not None:
        try:
            return int(summary["total"])
        except (TypeError, ValueError):
            pass
    reports = manifest.get("reports") or manifest.get("files")
    if isinstance(reports, list):
        return len(reports)
    return 0


def _manifest_has_incomplete_status(manifest: Mapping[str, Any]) -> bool:
    st = str(manifest.get("status") or "").strip().lower()
    if st in ("partial_failed", "failed", "incomplete"):
        return True
    summary = manifest.get("summary")
    if isinstance(summary, Mapping):
        try:
            if int(summary.get("failed") or 0) > 0 or int(summary.get("pending") or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _extract_period_bounds(parsed: Mapping[str, Any]) -> tuple[str, str]:
    dates: list[str] = []
    if "bi_2106_current" in parsed:
        for rec in parsed["bi_2106_current"].records:
            d = str(rec.get("sale_date") or "")
            if len(d) == 10:
                dates.append(d)
    if dates:
        return min(dates), max(dates)
    return "", ""


def _normalize_upstream_base_url(raw_url: str) -> str:
    clean = (raw_url or "").strip().rstrip("/")
    if clean.lower().endswith("/collect"):
        clean = clean[:-8].rstrip("/")
    return clean


def _format_default_snapshot_title(
    *,
    source_type: str,
    target_month: str,
    period_start: str,
    period_end: str,
    file_count: int,
    manual_kind: str = "",
) -> str:
    cn_now = now_cn()
    stamp = cn_now.strftime("%m-%d %H:%M")
    month = target_month or (period_start[:7] if period_start else "")
    period_txt = ""
    if len(period_start) == 10 and len(period_end) == 10:
        period_txt = f"{period_start[5:].replace('-', '.')}~{period_end[5:].replace('-', '.')}"
    if source_type == "weboperon":
        prefix = "自动采集"
    elif manual_kind == "files":
        prefix = f"单表上传({file_count}表)"
    else:
        prefix = "手工上传"
    detail = f"{period_txt} · {stamp}" if period_txt else stamp
    return f"{month} {prefix}（{detail}）".strip()


_CRED_ENVELOPE_MARKER = "__ri_cred_v2__"


def _encode_connection_secret(*, password: str, api_key: str) -> str:
    """将密码与只读 API Key 打包为版本化 JSON 凭证信封后再交由 AES-256-GCM 静态加密。"""
    return json.dumps(
        {_CRED_ENVELOPE_MARKER: 1, "password": password, "api_key": api_key},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decode_connection_secret(decrypted: str) -> tuple[str, str]:
    """解析加密凭证信封，同时 100% 向后兼容 R02 旧版纯密码密文。"""
    if decrypted.startswith('{"__ri_cred_v2__":'):
        try:
            obj = json.loads(decrypted)
            if isinstance(obj, dict) and obj.get(_CRED_ENVELOPE_MARKER) == 1:
                return str(obj.get("password") or ""), str(obj.get("api_key") or "")
        except ValueError:
            pass
    return decrypted, ""


class SnapshotService:
    """版本快照与上游连接核心服务（原件只读不可变，全量操作落审计）。"""

    def __init__(
        self,
        *,
        engine: Engine,
        settings: AppSettings,
        master_key: str | None = None,
        transport_factory: Callable[[str], httpx.BaseTransport | None] | None = None,
        etl_pipeline: Any | None = None,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self._key_bytes = resolve_master_key_bytes(settings.vault_master_key_env, explicit_key=master_key)
        self.snapshots_root = Path(settings.snapshots_dir).resolve()
        self.snapshots_root.mkdir(parents=True, exist_ok=True)
        self._transport_factory = transport_factory
        self._etl_pipeline = etl_pipeline
        self._batch_sync_thread: threading.Thread | None = None

    @contextmanager
    def _acquire_snapshot_write_lock(self) -> Iterator[None]:
        """串行保护快照入库/激活/删除/清理写操作：PostgreSQL 用会话级咨询锁，SQLite 用进程内可重入 RLock。"""
        scope = str(self.engine.url)
        rlock = _get_snapshot_write_rlock(scope)
        rlock.acquire()
        depths: dict[str, int] = getattr(_SNAPSHOT_LOCK_TLS, "depths", None)  # type: ignore[assignment]
        if depths is None:
            depths = {}
            _SNAPSHOT_LOCK_TLS.depths = depths
        depth = depths.get(scope, 0) + 1
        depths[scope] = depth
        pg_conn = None
        try:
            if depth == 1 and self.engine.dialect.name == "postgresql":
                pg_conn = self.engine.connect()
                pg_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": SNAPSHOT_WRITE_PG_LOCK_KEY})
                pg_conn.commit()
            yield
        finally:
            if pg_conn is not None:
                try:
                    pg_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SNAPSHOT_WRITE_PG_LOCK_KEY})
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
            rlock.release()

    @contextmanager
    def _acquire_etl_lock_for_version(self, version_id: str) -> Iterator[None]:
        """删除或清理单版本前获取对应 version_id 的 ETL 互斥锁（始终在快照写锁之内获取，无死锁）。"""
        if self._etl_pipeline is not None and hasattr(self._etl_pipeline, "_acquire_version_lock"):
            with self._etl_pipeline._acquire_version_lock(version_id):
                yield
            return
        local_lock = _get_version_lock(version_id)
        local_lock.acquire()
        pg_conn = None
        pg_key = _pg_advisory_key("retailinsight_etl", version_id)
        try:
            if self.engine.dialect.name == "postgresql":
                pg_conn = self.engine.connect()
                pg_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": pg_key})
                pg_conn.commit()
            yield
        finally:
            if pg_conn is not None:
                try:
                    pg_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": pg_key})
                    pg_conn.commit()
                except Exception:
                    pass
                finally:
                    pg_conn.close()
            local_lock.release()

    def _audit(
        self,
        session: Session,
        *,
        actor_username: str,
        actor_role: str,
        action: str,
        target_type: str = "",
        target_id: str = "",
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        session.add(
            AuditLogORM(
                actor_username=actor_username,
                actor_role=actor_role,
                action=action,
                target_type=target_type,
                target_id=target_id,
                detail_json=json.dumps(detail or {}, ensure_ascii=False),
            )
        )

    # ------------------------------------------------------------------
    # 上游 WebOperon 连接管理（密码 / X-API-Key AES-256-GCM 静态加密，零明文回显）
    # ------------------------------------------------------------------
    def _decrypt_row_credentials(self, row: UpstreamConnectionORM) -> tuple[str, str]:
        aad = f"retailinsight-upstream-v1|{row.name}|{row.tenant_id}"
        try:
            plain = decrypt_secret(row.password_ciphertext, row.password_nonce, key_bytes=self._key_bytes, aad=aad)
            return _decode_connection_secret(plain)
        except Exception:
            # 主密钥 VAULT_MASTER_KEY 轮换后安全降级返回空凭证，避免锁死连接配置管理页
            return "", ""

    def upsert_upstream_connection(
        self,
        *,
        name: str,
        base_url: str,
        tenant_id: str,
        username: str = "",
        password: str | None = None,
        api_key: str | None = None,
        clear_api_key: bool = False,
        clear_password: bool = False,
        default_area_code: str = "QY1201",
        is_default: bool = True,
        is_enabled: bool = True,
        actor_username: str = "system",
        actor_role: str = "ADMIN",
    ) -> dict[str, Any]:
        clean_name = name.strip()
        clean_url = _normalize_upstream_base_url(base_url)
        clean_tenant = tenant_id.strip() or "tenant_a"
        clean_user = (username or "").strip()
        if not clean_name or not clean_url.startswith(("http://", "https://")):
            raise SnapshotError("Invalid connection name or base_url")
        aad = f"retailinsight-upstream-v1|{clean_name}|{clean_tenant}"

        with Session(self.engine) as session:
            existing = session.execute(
                select(UpstreamConnectionORM).where(UpstreamConnectionORM.name == clean_name)
            ).scalar_one_or_none()
            if is_default:
                session.execute(update(UpstreamConnectionORM).values(is_default=False))

            prev_pwd = ""
            prev_api_key = ""
            if existing is not None:
                prev_pwd, prev_api_key = self._decrypt_row_credentials(existing)

            eff_pwd = "" if clear_password else (password if password else prev_pwd)
            eff_api_key = "" if clear_api_key else (api_key.strip() if api_key else prev_api_key)
            eff_user = clean_user if clean_user else (existing.username if existing is not None else "")

            has_key = bool(eff_api_key)
            has_pwd_auth = bool(eff_user and eff_pwd)
            if not has_key and not has_pwd_auth:
                raise SnapshotError("Either api_key or username+password is required for an upstream connection")

            envelope = _encode_connection_secret(password=eff_pwd, api_key=eff_api_key)
            ct, nonce = encrypt_secret(envelope, key_bytes=self._key_bytes, aad=aad)

            if existing is None:
                row = UpstreamConnectionORM(
                    name=clean_name,
                    base_url=clean_url,
                    tenant_id=clean_tenant,
                    username=eff_user,
                    password_ciphertext=ct,
                    password_nonce=nonce,
                    default_area_code=default_area_code.strip() or self.settings.default_area_code,
                    is_default=is_default,
                    is_enabled=is_enabled,
                )
                session.add(row)
                session.flush()
            else:
                existing.base_url = clean_url
                existing.tenant_id = clean_tenant
                existing.username = eff_user
                existing.password_ciphertext = ct
                existing.password_nonce = nonce
                existing.default_area_code = default_area_code.strip() or existing.default_area_code
                existing.is_default = is_default
                existing.is_enabled = is_enabled
                row = existing

            auth_mode = "api_key" if has_key else "password"
            self._audit(
                session,
                actor_username=actor_username,
                actor_role=actor_role,
                action="UPSTREAM_CONNECTION_UPSERT",
                target_type="upstream_connection",
                target_id=clean_name,
                detail={
                    "base_url": clean_url,
                    "tenant_id": row.tenant_id,
                    "username": row.username,
                    "auth_mode": auth_mode,
                    "has_api_key": has_key,
                    "has_password": bool(eff_pwd),
                },
            )
            session.commit()
            return self._conn_to_dict(row)

    def list_upstream_connections(self) -> list[dict[str, Any]]:
        with Session(self.engine) as session:
            rows = session.execute(
                select(UpstreamConnectionORM).order_by(UpstreamConnectionORM.is_default.desc(), UpstreamConnectionORM.id.asc())
            ).scalars().all()
            return [self._conn_to_dict(r) for r in rows]

    def _conn_to_dict(self, row: UpstreamConnectionORM) -> dict[str, Any]:
        pwd, api_key = self._decrypt_row_credentials(row)
        has_pwd = bool(pwd)
        has_key = bool(api_key)
        return {
            "id": row.id,
            "name": row.name,
            "base_url": row.base_url,
            "tenant_id": row.tenant_id,
            "username": row.username,
            "auth_mode": "api_key" if has_key else "password",
            "has_api_key": has_key,
            "api_key_masked": mask_secret_preview("set") if has_key else "",
            "has_password": has_pwd,
            "password_masked": mask_secret_preview("set") if has_pwd else "",
            "default_area_code": row.default_area_code,
            "is_default": bool(row.is_default),
            "is_enabled": bool(row.is_enabled),
            "updated_at": format_cn_iso(row.updated_at),
        }

    def _build_client_for_connection(self, connection_name: str | None = None) -> tuple[WebOperonClient, str]:
        with Session(self.engine) as session:
            if connection_name:
                row = session.execute(
                    select(UpstreamConnectionORM).where(UpstreamConnectionORM.name == connection_name)
                ).scalar_one_or_none()
            else:
                row = session.execute(
                    select(UpstreamConnectionORM)
                    .where(UpstreamConnectionORM.is_enabled.is_(True))
                    .order_by(UpstreamConnectionORM.is_default.desc(), UpstreamConnectionORM.id.asc())
                ).scalars().first()
            if row is None:
                raise SnapshotNotFoundError("No enabled WebOperon upstream connection configured")
            if not row.is_enabled:
                raise SnapshotError(f"Upstream connection {row.name!r} is disabled")
            pwd, api_key = self._decrypt_row_credentials(row)
            transport = self._transport_factory(row.base_url) if self._transport_factory else None
            client = WebOperonClient(
                base_url=row.base_url,
                tenant_id=row.tenant_id,
                username=row.username,
                password=pwd,
                api_key=api_key or None,
                max_zip_uncompressed_bytes=self.settings.max_zip_uncompressed_mb * 1024 * 1024,
                transport=transport,
            )
            return client, row.default_area_code

    def probe_upstream_connection(self, *, connection_name: str | None = None) -> dict[str, Any]:
        client, default_area = self._build_client_for_connection(connection_name)
        with client:
            if client.auth_mode != "api_key":
                client.login()
            jobs = client.list_jobs(limit=5)
        return {
            "ok": True,
            "auth_mode": client.auth_mode,
            "base_url": client.base_url,
            "tenant_id": client.tenant_id,
            "default_area_code": default_area,
            "recent_jobs_count": len(jobs),
            "latest_job_id": jobs[0].get("job_id") if jobs else None,
        }

    def list_upstream_available_months(
        self,
        *,
        connection_name: str | None = None,
        area_code: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """R10.6 · 查询上游 WebOperon 完整终态批次并按 (target_month, area_code) 去重比对本机同步状态。"""
        with Session(self.engine) as session:
            if connection_name:
                conn_row = session.execute(
                    select(UpstreamConnectionORM).where(UpstreamConnectionORM.name == connection_name)
                ).scalar_one_or_none()
            else:
                conn_row = session.execute(
                    select(UpstreamConnectionORM)
                    .where(UpstreamConnectionORM.is_enabled.is_(True))
                    .order_by(UpstreamConnectionORM.is_default.desc(), UpstreamConnectionORM.id.asc())
                ).scalars().first()
            resolved_conn_name = conn_row.name if conn_row is not None else (connection_name or "")

        client, default_area = self._build_client_for_connection(connection_name)
        with client:
            if client.auth_mode != "api_key":
                client.login()
            jobs = client.list_jobs(limit=max(1, min(int(limit), 500)))

        def _as_int(val: Any) -> int:
            try:
                return int(val)
            except (TypeError, ValueError):
                return 0

        area_filter = (area_code or "").strip()

        # 1. 筛选 status == "completed" 且 success == total > 0 的完整终态批次，按 (target_month, area_code) 取最新 1 份
        candidates: list[dict[str, Any]] = []
        for j in jobs:
            if not isinstance(j, Mapping):
                continue
            st = str(j.get("status") or "").strip().lower()
            if st != "completed":
                continue
            summary = j.get("summary") if isinstance(j.get("summary"), Mapping) else {}
            total = _as_int(j.get("total")) or _as_int(j.get("total_count")) or _as_int(summary.get("total"))
            success = _as_int(j.get("success")) or _as_int(j.get("success_count")) or _as_int(summary.get("success"))
            if total <= 0 or success != total:
                continue
            jid = str(j.get("job_id") or "").strip()
            t_month = str(j.get("target_month") or "").strip()[:7]
            j_area = str(j.get("area_code") or "").strip()
            if not jid or not t_month:
                continue
            if area_filter and j_area and j_area != area_filter:
                continue
            ts = str(j.get("finished_at") or j.get("completed_at") or j.get("created_at") or "").strip()
            candidates.append(
                {
                    "target_month": t_month,
                    "area_code": j_area,
                    "job_id": jid,
                    "upstream_report_count": total,
                    "created_at": ts,
                }
            )

        candidates.sort(key=lambda x: (x["created_at"], x["job_id"]), reverse=True)
        deduped: dict[tuple[str, str], dict[str, Any]] = {}
        for item in candidates:
            key = (item["target_month"], item["area_code"])
            if key not in deduped:
                deduped[key] = item

        # 2. 读取本地 ready 快照与文件状态（含 parsed_ok_count / file_count / has_4409）
        with Session(self.engine) as session:
            local_vers = session.execute(
                select(DatasetVersionORM)
                .where(DatasetVersionORM.status == "ready")
                .order_by(DatasetVersionORM.created_at.desc(), DatasetVersionORM.version_id.desc())
            ).scalars().all()
            local_files = session.execute(select(DatasetFileORM)).scalars().all()

        files_by_ver: dict[str, list[DatasetFileORM]] = {}
        for f in local_files:
            files_by_ver.setdefault(f.version_id, []).append(f)

        local_infos: list[dict[str, Any]] = []
        for v in local_vers:
            flist = files_by_ver.get(v.version_id, [])
            ok_cnt = sum(1 for f in flist if f.parse_status == "ok")
            has_4409 = any(f.report_key == "bi_4409_current" and f.parse_status == "ok" for f in flist)
            mkey = (v.target_month or (v.period_start[:7] if v.period_start else "")).strip()[:7]
            local_infos.append(
                {
                    "version_id": v.version_id,
                    "target_month": mkey,
                    "area_code": (v.area_code or "").strip(),
                    "upstream_job_id": (v.upstream_job_id or "").strip(),
                    "parsed_ok_count": ok_cnt,
                    "file_count": len(flist),
                    "has_4409": has_4409,
                    "is_active": bool(v.is_active),
                    "created_at": format_cn_iso(v.created_at),
                }
            )

        # 3. 逐月比对判定 sync_state: new | upgradable | synced
        months_out: list[dict[str, Any]] = []
        for item in sorted(deduped.values(), key=lambda x: (x["target_month"], x["area_code"]), reverse=True):
            t_m = item["target_month"]
            j_area = item["area_code"]
            jid = item["job_id"]
            up_cnt = int(item["upstream_report_count"])

            matched_locals = [
                lv
                for lv in local_infos
                if lv["target_month"] == t_m and (not j_area or not lv["area_code"] or lv["area_code"] == j_area)
            ]
            if not matched_locals:
                months_out.append(
                    {
                        **item,
                        "sync_state": "new",
                        "local_version_id": None,
                        "local_job_id": None,
                        "local_parsed_ok_count": 0,
                        "local_file_count": 0,
                        "local_has_4409": False,
                        "local_is_active": False,
                    }
                )
                continue

            # 优先同 job_id 且表数最多、其次表数最多/激活态/最新
            matched_locals.sort(
                key=lambda lv: (
                    1 if lv["upstream_job_id"] == jid else 0,
                    lv["parsed_ok_count"],
                    1 if lv["has_4409"] else 0,
                    1 if lv["is_active"] else 0,
                    lv["created_at"],
                ),
                reverse=True,
            )
            best = matched_locals[0]
            same_job_synced = any(
                lv["upstream_job_id"] == jid
                and lv["parsed_ok_count"] >= up_cnt
                and (up_cnt <= EXPECTED_REPORT_COUNT or lv["has_4409"] or lv["parsed_ok_count"] >= up_cnt)
                for lv in matched_locals
            )
            sync_state = "synced" if same_job_synced else "upgradable"
            months_out.append(
                {
                    **item,
                    "sync_state": sync_state,
                    "local_version_id": best["version_id"],
                    "local_job_id": best["upstream_job_id"] or None,
                    "local_parsed_ok_count": best["parsed_ok_count"],
                    "local_file_count": best["file_count"],
                    "local_has_4409": best["has_4409"],
                    "local_is_active": best["is_active"],
                }
            )

        return {
            "connection_name": resolved_conn_name,
            "base_url": client.base_url,
            "default_area_code": default_area,
            "total_upstream_jobs": len(jobs),
            "months": months_out,
        }

    # ------------------------------------------------------------------
    # 跨机拉取 WebOperon 24 表批次并生成不可变快照
    # ------------------------------------------------------------------
    def _has_complete_active_version(
        self,
        session: Session,
        *,
        exclude_version_id: str | None = None,
    ) -> bool:
        stmt = select(DatasetVersionORM.version_id).where(DatasetVersionORM.is_active.is_(True))
        if exclude_version_id:
            stmt = stmt.where(DatasetVersionORM.version_id != exclude_version_id)
        active_vids = session.execute(stmt).scalars().all()
        for active_vid in active_vids:
            ok_cnt = int(
                session.execute(
                    select(func.count())
                    .select_from(DatasetFileORM)
                    .where(
                        DatasetFileORM.version_id == active_vid,
                        DatasetFileORM.parse_status == "ok",
                    )
                ).scalar_one()
                or 0
            )
            if ok_cnt >= EXPECTED_REPORT_COUNT:
                return True
        return False

    def _compute_auto_activate_block_reason(
        self,
        session: Session,
        *,
        source_type: str,
        parsed_ok_count: int,
        failed_count: int,
        manifest: Mapping[str, Any],
        skipped_keys: Sequence[str] = (),
        exclude_version_id: str | None = None,
        parsed_ok_keys: Sequence[str] | None = None,
    ) -> str | None:
        # 核心 24 张必选表成功计数（防止「23 核心表 + 1 可选 4409 = 24」绕过缺表护栏）
        core_ok_count = (
            len(set(parsed_ok_keys) & CORE_REPORT_KEYS) if parsed_ok_keys is not None else parsed_ok_count
        )
        # 护栏 A：上游半成品拦截（存在跳过表、partial_failed、解析失败或声明 >=24 表但核心表不足 24 表）
        if source_type == "weboperon":
            declared_total = _manifest_declared_total(manifest)
            if (
                len(skipped_keys) > 0
                or _manifest_has_incomplete_status(manifest)
                or failed_count > 0
                or (declared_total >= EXPECTED_REPORT_COUNT and core_ok_count < EXPECTED_REPORT_COUNT)
            ):
                return (
                    f"上游批次存在缺表或采集未完成（核心 {core_ok_count}/{EXPECTED_REPORT_COUNT} 表成功），"
                    "已拦截自动激活并按非激活草稿留存，避免覆盖看板健康数据。"
                )

        # 护栏 B：禁止残缺快照覆盖既有完整 24/24 激活版本（自动同步与手工上传均生效）
        if core_ok_count < EXPECTED_REPORT_COUNT and self._has_complete_active_version(
            session, exclude_version_id=exclude_version_id
        ):
            return (
                f"当前已存在完整 {EXPECTED_REPORT_COUNT}/{EXPECTED_REPORT_COUNT} 激活版本，"
                f"本次入库仅核心 {core_ok_count}/{EXPECTED_REPORT_COUNT} 表成功，已拦截自动激活以保护看板完整性。"
            )

        return None

    def sync_from_weboperon(
        self,
        *,
        connection_name: str | None = None,
        job_id: str | None = None,
        target_month: str | None = None,
        area_code: str | None = None,
        title: str | None = None,
        activate: bool = True,
        force_resync: bool = False,
        allow_incomplete: bool = False,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> SyncOutcome:
        with self._acquire_snapshot_write_lock():
            client, default_area = self._build_client_for_connection(connection_name)
            eff_area = (area_code or default_area or self.settings.default_area_code).strip()
            complete_only = not allow_incomplete
            with client:
                if not job_id:
                    latest = client.get_latest_job(
                        target_month=target_month,
                        area_code=eff_area,
                        complete_only=complete_only,
                    )
                    job_id = str(latest.get("job_id") or "").strip()
                manifest = client.get_manifest(job_id)
                incoming_sig = _manifest_sha_signature(manifest)

                # 幂等去重：相同 upstream_job_id 且全部文件 SHA-256 一致且状态 ready 时复用
                if not force_resync:
                    reused = self._find_idempotent_version(job_id, incoming_sig)
                    if reused is not None:
                        if activate and not reused["is_active"]:
                            with Session(self.engine) as session:
                                block_reason = self._compute_auto_activate_block_reason(
                                    session,
                                    source_type="weboperon",
                                    parsed_ok_count=int(reused.get("parsed_ok_count") or 0),
                                    failed_count=int(reused.get("parsed_failed_count") or 0),
                                    manifest=manifest,
                                    skipped_keys=_manifest_skipped_keys(manifest),
                                    exclude_version_id=reused["version_id"],
                                )
                            if not block_reason:
                                reused = self.activate_version(
                                    reused["version_id"], actor_username=actor_username, actor_role=actor_role
                                )
                        return SyncOutcome(version=reused, idempotent_reused=True)

                version_id = _new_version_id("sync")
                raw_dir = self.snapshots_root / version_id / "raw"
                try:
                    pulled = client.pull_batch_to_dir(
                        raw_dir,
                        job_id=job_id,
                        target_month=target_month,
                        area_code=eff_area,
                        complete_only=complete_only,
                    )
                except Exception:
                    _rmtree_readonly(self.snapshots_root / version_id)
                    raise

            ver_title = (title or "").strip()
            ver_dict = self._finalize_snapshot_from_files(
                version_id=version_id,
                title=ver_title,
                source_type="weboperon",
                upstream_job_id=pulled.job_id,
                target_month=pulled.target_month or (target_month or ""),
                area_code=pulled.area_code or eff_area,
                raw_dir=raw_dir,
                file_map=pulled.downloaded_files,
                manifest=pulled.manifest,
                activate=activate,
                actor_username=actor_username,
                actor_role=actor_role,
                extra_audit={"fallback_keys": list(pulled.fallback_keys), "skipped_keys": list(pulled.skipped_keys)},
                skipped_keys=pulled.skipped_keys,
            )
            return SyncOutcome(version=ver_dict, idempotent_reused=False, fallback_keys=pulled.fallback_keys)

    def _find_idempotent_version(self, upstream_job_id: str, incoming_sig: dict[str, str]) -> dict[str, Any] | None:
        if not upstream_job_id or not incoming_sig:
            return None
        with Session(self.engine) as session:
            candidates = session.execute(
                select(DatasetVersionORM)
                .where(
                    DatasetVersionORM.upstream_job_id == upstream_job_id,
                    DatasetVersionORM.status == "ready",
                )
                .order_by(DatasetVersionORM.created_at.desc())
            ).scalars().all()
            for ver in candidates:
                files = session.execute(
                    select(DatasetFileORM).where(DatasetFileORM.version_id == ver.version_id)
                ).scalars().all()
                existing_sig = {f.report_key: f.sha256.lower() for f in files if f.parse_status == "ok"}
                if existing_sig == incoming_sig:
                    return self._version_to_dict(ver, files)
        return None

    # ------------------------------------------------------------------
    # 手动上传 ZIP / 单表或多表兜底入库
    # ------------------------------------------------------------------
    def ingest_uploaded_zip(
        self,
        *,
        zip_bytes: bytes,
        filename: str,
        target_month: str = "",
        area_code: str = "",
        title: str | None = None,
        activate: bool = True,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> dict[str, Any]:
        with self._acquire_snapshot_write_lock():
            max_bytes = self.settings.max_zip_uncompressed_mb * 1024 * 1024
            version_id = _new_version_id("zip")
            raw_dir = self.snapshots_root / version_id / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            try:
                extracted: dict[str, Path] = {}
                manifest: dict[str, Any] = {}
                total_uncompressed = 0
                try:
                    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                        for info in zf.infolist():
                            if info.is_dir():
                                continue
                            if ".." in info.filename or info.filename.startswith(("/", "\\")):
                                raise ExcelSecurityError(f"Unsafe path in uploaded zip: {info.filename!r}")
                            total_uncompressed += int(info.file_size or 0)
                            if total_uncompressed > max_bytes:
                                raise ExcelSecurityError("Uploaded ZIP exceeds uncompressed size limit")
                            bname = _safe_basename(info.filename)
                            data = zf.read(info.filename)
                            out_path = raw_dir / bname
                            out_path.write_bytes(data)
                            if bname.lower() == "manifest.json":
                                manifest = json.loads(data.decode("utf-8"))
                            elif out_path.suffix.lower() in (".xlsx", ".xls", ".xlsm"):
                                extracted[bname] = out_path
                except zipfile.BadZipFile as exc:
                    raise SnapshotError(f"Corrupted ZIP file: {filename}") from exc

                file_map: dict[str, Path] = {}
                manifest_reports = manifest.get("reports") or manifest.get("files") or []
                for item in manifest_reports:
                    key = str(item.get("report_key") or "").strip()
                    fname = _safe_basename(str(item.get("filename") or "")) if item.get("filename") else ""
                    if key in REPORT_CATALOG_MAP and fname in extracted:
                        expected_sha = str(item.get("sha256") or "").strip().lower()
                        actual_sha = compute_file_sha256(extracted[fname])
                        if expected_sha and actual_sha != expected_sha:
                            raise IntegrityMismatchError(
                                f"Uploaded ZIP file SHA-256 mismatch for {key} ({fname}): expected={expected_sha}, actual={actual_sha}"
                            )
                        file_map[key] = extracted[fname]

                # 对未列入 manifest 的 Excel 文件按文件名规则自动映射
                used_paths = set(file_map.values())
                for bname, path in extracted.items():
                    if path in used_paths:
                        continue
                    inferred = infer_report_key_from_filename(bname)
                    if inferred and inferred not in file_map:
                        file_map[inferred] = path

                if not file_map:
                    raise SnapshotError("No recognizable standard retail Excel reports found in uploaded ZIP")

                eff_month = target_month.strip() or str(manifest.get("target_month") or "")
                eff_area = area_code.strip() or str(manifest.get("area_code") or self.settings.default_area_code)
                ver_title = (title or "").strip()
                return self._finalize_snapshot_from_files(
                    version_id=version_id,
                    title=ver_title,
                    source_type="upload",
                    upstream_job_id=str(manifest.get("job_id") or "") or None,
                    target_month=eff_month,
                    area_code=eff_area,
                    raw_dir=raw_dir,
                    file_map=file_map,
                    manifest=manifest,
                    activate=activate,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    extra_audit={"upload_filename": _safe_basename(filename), "file_count": len(file_map)},
                    manual_kind="zip",
                )
            except Exception:
                _rmtree_readonly(self.snapshots_root / version_id)
                raise

    def ingest_uploaded_files(
        self,
        *,
        files: Sequence[tuple[str, bytes, str | None]],  # (filename, content, optional_report_key)
        target_month: str = "",
        area_code: str = "",
        title: str | None = None,
        activate: bool = True,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> dict[str, Any]:
        if not files:
            raise SnapshotError("At least one Excel file is required")
        with self._acquire_snapshot_write_lock():
            max_file_bytes = self.settings.max_excel_file_mb * 1024 * 1024
            version_id = _new_version_id("upl")
            raw_dir = self.snapshots_root / version_id / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            try:
                file_map: dict[str, Path] = {}
                for raw_name, content, explicit_key in files:
                    bname = _safe_basename(raw_name)
                    if len(content) > max_file_bytes:
                        raise ExcelSecurityError(f"File exceeds {self.settings.max_excel_file_mb} MB limit: {bname}")
                    suffix = Path(bname).suffix.lower()
                    if suffix not in (".xlsx", ".xls", ".xlsm"):
                        raise SnapshotError(f"Unsupported file extension for {bname}: must be .xlsx or .xls")
                    key = (explicit_key or "").strip() or infer_report_key_from_filename(bname)
                    if not key or key not in REPORT_CATALOG_MAP:
                        raise SnapshotError(f"Cannot identify standard report_key for uploaded file: {bname}")
                    if key in file_map:
                        raise SnapshotError(f"Duplicate report_key in upload batch: {key}")
                    out_path = raw_dir / bname
                    out_path.write_bytes(content)
                    file_map[key] = out_path

                eff_area = area_code.strip() or self.settings.default_area_code
                ver_title = (title or "").strip()
                return self._finalize_snapshot_from_files(
                    version_id=version_id,
                    title=ver_title,
                    source_type="upload",
                    upstream_job_id=None,
                    target_month=target_month.strip(),
                    area_code=eff_area,
                    raw_dir=raw_dir,
                    file_map=file_map,
                    manifest={"source": "manual_upload", "file_count": len(file_map)},
                    activate=activate,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    extra_audit={"file_keys": sorted(file_map.keys())},
                    manual_kind="files",
                )
            except Exception:
                _rmtree_readonly(self.snapshots_root / version_id)
                raise

    # ------------------------------------------------------------------
    # 核心：只读锁死原件 + 确定性解析 + 四方勾稽 + 落库
    # ------------------------------------------------------------------
    def _finalize_snapshot_from_files(
        self,
        *,
        version_id: str,
        title: str,
        source_type: str,
        upstream_job_id: str | None,
        target_month: str,
        area_code: str,
        raw_dir: Path,
        file_map: Mapping[str, Path],
        manifest: Mapping[str, Any],
        activate: bool,
        actor_username: str,
        actor_role: str,
        extra_audit: Mapping[str, Any] | None = None,
        manual_kind: str = "",
        skipped_keys: Sequence[str] = (),
    ) -> dict[str, Any]:
        # 1. 原件立即置只读（原件不可变红线）
        for p in file_map.values():
            _set_readonly(p)

        # 2. 逐表调用 R01 确定性解析内核
        parsed_ok: dict[str, Any] = {}
        file_orms: list[DatasetFileORM] = []
        failed_count = 0

        for report_key, file_path in sorted(file_map.items()):
            sha = compute_file_sha256(file_path)
            size_bytes = file_path.stat().st_size
            try:
                res = parse_report_file(
                    report_key,
                    file_path,
                    pii_salt=self.settings.pii_hash_salt,
                    target_region=self.settings.default_region_name,
                    area_code=area_code,
                )
                parsed_ok[report_key] = res
                file_orms.append(
                    DatasetFileORM(
                        version_id=version_id,
                        report_key=report_key,
                        filename=file_path.name,
                        sha256=sha,
                        size_bytes=size_bytes,
                        row_count=res.row_count,
                        parse_status="ok",
                        warnings_json=json.dumps(list(res.warnings), ensure_ascii=False),
                    )
                )
            except Exception as exc:
                failed_count += 1
                file_orms.append(
                    DatasetFileORM(
                        version_id=version_id,
                        report_key=report_key,
                        filename=file_path.name,
                        sha256=sha,
                        size_bytes=size_bytes,
                        row_count=0,
                        parse_status="failed",
                        warnings_json=json.dumps([str(exc)], ensure_ascii=False),
                    )
                )

        # 3. 执行四方精确勾稽与汇总行校验（核心 24 必选表单独计缺，不因可选扩展表 4409 误判缺表）
        recon = verify_batch_reconciliation(parsed_ok) if parsed_ok else {"all_passed": False}
        recon["parsed_ok_count"] = len(parsed_ok)
        recon["parsed_failed_count"] = failed_count
        recon["expected_report_count"] = EXPECTED_REPORT_COUNT
        recon["missing_report_keys"] = sorted(set(CORE_REPORT_KEYS) - set(file_map.keys()))
        recon["optional_missing_report_keys"] = sorted(set(OPTIONAL_REPORT_KEYS) - set(file_map.keys()))

        period_start, period_end = _extract_period_bounds(parsed_ok)
        ver_status = "ready" if len(parsed_ok) > 0 and failed_count == 0 else ("failed" if not parsed_ok else "ready")
        resolved_month = target_month[:7] if target_month else (period_start[:7] if period_start else "")
        resolved_title = (title or "").strip() or _format_default_snapshot_title(
            source_type=source_type,
            target_month=resolved_month,
            period_start=period_start,
            period_end=period_end,
            file_count=len(file_map),
            manual_kind=manual_kind,
        )

        dirs_to_cleanup: list[Path] = []
        with self._acquire_snapshot_write_lock():
            try:
                # 阶段 A：先以 is_active=False 落库版本与文件元数据，避免其他 Worker 在物化前切到未物化版本导致二次读盘
                with Session(self.engine) as session:
                    effective_activate = bool(activate and ver_status == "ready")
                    block_reason: str | None = None
                    if effective_activate:
                        block_reason = self._compute_auto_activate_block_reason(
                            session,
                            source_type=source_type,
                            parsed_ok_count=len(parsed_ok),
                            failed_count=failed_count,
                            manifest=manifest,
                            skipped_keys=skipped_keys,
                            parsed_ok_keys=tuple(parsed_ok.keys()),
                        )
                        if block_reason:
                            effective_activate = False
                            recon["auto_activate_blocked_reason"] = block_reason

                    ver_orm = DatasetVersionORM(
                        version_id=version_id,
                        title=resolved_title[:128],
                        source_type=source_type,
                        upstream_job_id=upstream_job_id,
                        target_month=resolved_month,
                        period_start=period_start,
                        period_end=period_end,
                        area_code=area_code,
                        status=ver_status,
                        is_active=False,
                        snapshot_dir=str(raw_dir),
                        manifest_json=json.dumps(manifest, ensure_ascii=False),
                        reconciliation_json=json.dumps(recon, ensure_ascii=False),
                        created_by=actor_username,
                    )
                    session.add(ver_orm)
                    for f_orm in file_orms:
                        session.add(f_orm)
                    session.commit()

                # 阶段 B：入库即物化（直接复用内存中已解析好的 24 表结果，消除二次解析 Excel 带来的 CPU/内存峰值）
                if self._etl_pipeline is not None and ver_status == "ready" and parsed_ok:
                    self._etl_pipeline.materialize_version(
                        version_id,
                        parsed_reports=parsed_ok,
                        force=False,
                    )

                # 阶段 C：物化完成后于写锁内原子切换 is_active=True、同批次升表/残缺草稿统一清理并落审计
                cleaned_draft_ids: list[str] = []
                upgraded_replaced_ids: list[str] = []
                inherited_active_from_upgrade = False
                core_ok_cnt = len(set(parsed_ok.keys()) & CORE_REPORT_KEYS)
                new_ok_cnt = len(parsed_ok)

                with Session(self.engine) as session:
                    ver_orm = session.execute(
                        select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                    ).scalar_one()

                    # 同批次补齐/升表自动清理：当同一 upstream_job_id 的新完整版本（>=24 核心表）解析表数严格大于同批次旧版
                    # （如 23->24 补齐残缺草稿，或 24->25 补采 4409 原地升表），彻底清理旧副本；
                    # 若被替换的旧版恰好是当前激活版，无缝继承激活态避免看板失去激活版本。
                    if upstream_job_id and ver_status == "ready" and core_ok_cnt >= EXPECTED_REPORT_COUNT:
                        same_job_others = session.execute(
                            select(DatasetVersionORM).where(
                                DatasetVersionORM.upstream_job_id == upstream_job_id,
                                DatasetVersionORM.version_id != version_id,
                            )
                        ).scalars().all()
                        for old_v in same_job_others:
                            old_ok_cnt = int(
                                session.execute(
                                    select(func.count())
                                    .select_from(DatasetFileORM)
                                    .where(
                                        DatasetFileORM.version_id == old_v.version_id,
                                        DatasetFileORM.parse_status == "ok",
                                    )
                                ).scalar_one()
                                or 0
                            )
                            is_incomplete_draft = (not old_v.is_active) and (old_ok_cnt < EXPECTED_REPORT_COUNT) and effective_activate
                            is_strict_upgrade = new_ok_cnt > old_ok_cnt
                            if is_strict_upgrade or is_incomplete_draft:
                                if old_v.is_active:
                                    inherited_active_from_upgrade = True
                                old_vid = old_v.version_id
                                _purge_version_db_rows(session, old_vid)
                                if old_ok_cnt < EXPECTED_REPORT_COUNT:
                                    cleaned_draft_ids.append(old_vid)
                                else:
                                    upgraded_replaced_ids.append(old_vid)
                                dirs_to_cleanup.append((self.snapshots_root / old_vid).resolve())

                    final_activate = bool(effective_activate or inherited_active_from_upgrade)
                    if final_activate:
                        session.execute(update(DatasetVersionORM).values(is_active=False))
                        ver_orm.is_active = True

                    self._audit(
                        session,
                        actor_username=actor_username,
                        actor_role=actor_role,
                        action="SNAPSHOT_CREATED",
                        target_type="dataset_version",
                        target_id=version_id,
                        detail={
                            "source_type": source_type,
                            "upstream_job_id": upstream_job_id,
                            "parsed_ok_count": new_ok_cnt,
                            "parsed_failed_count": failed_count,
                            "reconciliation_passed": bool(recon.get("all_passed")),
                            "effective_activate": final_activate,
                            "inherited_active_from_upgrade": inherited_active_from_upgrade,
                            "auto_activate_blocked_reason": block_reason or "",
                            "cleaned_incomplete_drafts": cleaned_draft_ids,
                            "upgraded_replaced_versions": upgraded_replaced_ids,
                            **(dict(extra_audit) if extra_audit else {}),
                        },
                    )
                    session.commit()
                    session.refresh(ver_orm)
                    db_files = session.execute(
                        select(DatasetFileORM)
                        .where(DatasetFileORM.version_id == version_id)
                        .order_by(DatasetFileORM.report_key.asc())
                    ).scalars().all()
                    version_dict = self._version_to_dict(ver_orm, db_files)

                for stale_dir in dirs_to_cleanup:
                    if self.snapshots_root in stale_dir.parents and stale_dir.exists():
                        _rmtree_readonly(stale_dir)

                # 全自动保留策略静默清理（仅完整 24/24 核心表自动采集激活后触发，异常捕获绝不影响主入库）
                if (
                    source_type == "weboperon"
                    and final_activate
                    and core_ok_cnt >= EXPECTED_REPORT_COUNT
                    and self.settings.snapshot_auto_cleanup_enabled
                ):
                    try:
                        self.execute_retention_cleanup(
                            dry_run=False,
                            actor_username=actor_username,
                            actor_role=actor_role,
                            trigger="auto",
                        )
                    except Exception:
                        pass

                return version_dict
            finally:
                parsed_ok.clear()
                del parsed_ok
                gc.collect()

    # ------------------------------------------------------------------
    # 版本查询、激活切换、安全删除与原件只读路径解析
    # ------------------------------------------------------------------
    def list_versions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """R10.7 · 批量 IN 查询全部版本文件清单，彻底消除 N+1 数据库查询。"""
        with Session(self.engine) as session:
            vers = session.execute(
                select(DatasetVersionORM).order_by(DatasetVersionORM.created_at.desc()).limit(max(1, min(limit, 200)))
            ).scalars().all()
            if not vers:
                return []
            vids = [v.version_id for v in vers]
            all_files = session.execute(
                select(DatasetFileORM)
                .where(DatasetFileORM.version_id.in_(vids))
                .order_by(DatasetFileORM.report_key.asc())
            ).scalars().all()
            files_by_ver: dict[str, list[DatasetFileORM]] = {}
            for f in all_files:
                files_by_ver.setdefault(f.version_id, []).append(f)
            return [self._version_to_dict(v, files_by_ver.get(v.version_id, [])) for v in vers]

    def get_version(self, version_id: str) -> dict[str, Any]:
        with Session(self.engine) as session:
            ver = session.execute(
                select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
            ).scalar_one_or_none()
            if ver is None:
                raise SnapshotNotFoundError(f"Dataset version not found: {version_id}")
            files = session.execute(
                select(DatasetFileORM)
                .where(DatasetFileORM.version_id == version_id)
                .order_by(DatasetFileORM.report_key.asc())
            ).scalars().all()
            return self._version_to_dict(ver, files)

    def activate_version(
        self,
        version_id: str,
        *,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> dict[str, Any]:
        with self._acquire_snapshot_write_lock():
            with Session(self.engine) as session:
                ver = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
                if ver is None:
                    raise SnapshotNotFoundError(f"Dataset version not found: {version_id}")
                if ver.status != "ready":
                    raise SnapshotConflictError(f"Cannot activate version in status {ver.status!r}")
                session.execute(update(DatasetVersionORM).values(is_active=False))
                ver.is_active = True
                self._audit(
                    session,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="SNAPSHOT_ACTIVATED",
                    target_type="dataset_version",
                    target_id=version_id,
                )
                session.commit()
                files = session.execute(
                    select(DatasetFileORM).where(DatasetFileORM.version_id == version_id)
                ).scalars().all()
                return self._version_to_dict(ver, files)

    def delete_version(
        self,
        version_id: str,
        *,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> dict[str, Any]:
        with self._acquire_snapshot_write_lock():
            with self._acquire_etl_lock_for_version(version_id):
                with Session(self.engine) as session:
                    ver = session.execute(
                        select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                    ).scalar_one_or_none()
                    if ver is None:
                        raise SnapshotNotFoundError(f"Dataset version not found: {version_id}")
                    if ver.is_active:
                        raise SnapshotConflictError("Cannot delete the currently active dataset version")
                    ver_dir = (self.snapshots_root / version_id).resolve()
                    _purge_version_db_rows(session, version_id)
                    self._audit(
                        session,
                        actor_username=actor_username,
                        actor_role=actor_role,
                        action="SNAPSHOT_DELETED",
                        target_type="dataset_version",
                        target_id=version_id,
                    )
                    session.commit()

                if self.snapshots_root in ver_dir.parents and ver_dir.exists():
                    _rmtree_readonly(ver_dir)
                return {"deleted": True, "version_id": version_id}

    # ------------------------------------------------------------------
    # 按月留锚点 + 当月滚动窗口：快照保留规划与安全清理（支持 dry_run 预览）
    # ------------------------------------------------------------------
    def plan_retention_cleanup(
        self,
        *,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """按「当月/激活月滚动窗口 + 历史月留锚点 + 残缺超期清理」策略规划待清理快照，绝不修改库或磁盘。

        四条防误删红线：
        1. 当前激活版本（is_active=True）绝不自动删除；
        2. 手工上传快照（source_type != "weboperon"）默认保护不纳入自动清理；
        3. 每个自然月最后仅存的 1 份完整 24/24 快照绝不自动删除；
        4. 当前自然月与当前激活快照所属自然月均享 keep_current_month 滚动窗口，其余历史月留最新 keep_history_month 份（按 period_end 优先降序选留锚点）。
        """
        ref_now = to_cn_datetime(now_dt) if now_dt is not None else now_cn()
        assert ref_now is not None
        current_month = ref_now.strftime("%Y-%m")
        keep_current = max(1, int(self.settings.snapshot_keep_current_month))
        keep_history = max(1, int(self.settings.snapshot_keep_history_month))
        incomplete_ttl_days = max(0, int(self.settings.snapshot_incomplete_ttl_days))

        with Session(self.engine) as session:
            vers = session.execute(
                select(DatasetVersionORM).order_by(
                    DatasetVersionORM.created_at.desc(),
                    DatasetVersionORM.version_id.desc(),
                )
            ).scalars().all()
            records: list[dict[str, Any]] = []
            for v in vers:
                files = session.execute(
                    select(DatasetFileORM).where(DatasetFileORM.version_id == v.version_id)
                ).scalars().all()
                ok_cnt = sum(1 for f in files if f.parse_status == "ok")
                created_cn = to_cn_datetime(v.created_at) or ref_now
                month_key = (
                    (v.target_month or "").strip()[:7]
                    or (v.period_start or "").strip()[:7]
                    or created_cn.strftime("%Y-%m")
                )
                ver_dir = (self.snapshots_root / v.version_id).resolve()
                size_bytes = _calc_version_disk_bytes(ver_dir, files)
                records.append(
                    {
                        "version_id": v.version_id,
                        "title": v.title or v.version_id,
                        "source_type": v.source_type,
                        "target_month": month_key,
                        "period_end": (v.period_end or "").strip(),
                        "status": v.status,
                        "is_active": bool(v.is_active),
                        "parsed_ok_count": ok_cnt,
                        "file_count": len(files),
                        "is_complete": v.status == "ready" and ok_cnt >= EXPECTED_REPORT_COUNT,
                        "created_cn": created_cn,
                        "created_at": format_cn_iso(created_cn),
                        "size_bytes": size_bytes,
                    }
                )

        # 同月完整锚点按 (period_end, created_cn, version_id) 降序选留，防止重拉旧中旬批次顶掉全月封账版
        records.sort(key=lambda r: (r["period_end"], r["created_cn"], r["version_id"]), reverse=True)

        # 跨月 1 号（元旦 T-1）保护：当前自然月与当前激活快照所属自然月均享受 keep_current_month 滚动窗口
        active_months = {r["target_month"] for r in records if r["is_active"]}
        rolling_months = {current_month} | active_months

        # 按自然月收集全部完整 24/24 快照（含手工与自动，用于红线③守底）与自动采集完整快照（用于红线④配额）
        complete_all_by_month: dict[str, list[str]] = {}
        complete_weboperon_by_month: dict[str, list[str]] = {}
        for r in records:
            if r["is_complete"]:
                complete_all_by_month.setdefault(r["target_month"], []).append(r["version_id"])
                if r["source_type"] == "weboperon":
                    complete_weboperon_by_month.setdefault(r["target_month"], []).append(r["version_id"])

        # 计算每个自然月受配额保护的自动采集完整版本集合（红线④）
        retained_anchor_ids: set[str] = set()
        for month_key, vids in complete_weboperon_by_month.items():
            quota = keep_current if month_key in rolling_months else keep_history
            for vid in vids[: max(1, quota)]:
                retained_anchor_ids.add(vid)

        # 红线③：每个自然月至少保留 1 份完整 24/24 快照
        remaining_complete_count: dict[str, int] = {m: len(vids) for m, vids in complete_all_by_month.items()}

        candidates: list[dict[str, Any]] = []
        active_count = 0
        manual_upload_count = 0
        month_anchor_count = 0
        recent_incomplete_count = 0

        for r in records:
            vid = r["version_id"]
            month_key = r["target_month"]
            # 红线①：当前激活版本绝不删除
            if r["is_active"]:
                active_count += 1
                continue
            # 红线②：手工上传快照绝不自动删除
            if r["source_type"] != "weboperon":
                manual_upload_count += 1
                continue

            if r["is_complete"]:
                if vid in retained_anchor_ids:
                    month_anchor_count += 1
                    continue
                # 红线③二次守底：绝不删掉某自然月最后仅存的 1 份完整快照
                if remaining_complete_count.get(month_key, 0) <= 1:
                    month_anchor_count += 1
                    continue
                remaining_complete_count[month_key] = remaining_complete_count.get(month_key, 1) - 1
                if month_key in rolling_months:
                    reason = f"当月完整快照超出滚动保留窗口（保留最新 {keep_current} 份）"
                else:
                    reason = f"历史月完整快照超出锚点保留数（每月保留最新 {keep_history} 份）"
                candidates.append(
                    {
                        "version_id": vid,
                        "title": r["title"],
                        "target_month": month_key,
                        "source_type": r["source_type"],
                        "parsed_ok_count": r["parsed_ok_count"],
                        "file_count": r["file_count"],
                        "size_bytes": r["size_bytes"],
                        "created_at": r["created_at"],
                        "reason": reason,
                    }
                )
            else:
                age_delta = ref_now - r["created_cn"]
                if age_delta >= timedelta(days=incomplete_ttl_days):
                    candidates.append(
                        {
                            "version_id": vid,
                            "title": r["title"],
                            "target_month": month_key,
                            "source_type": r["source_type"],
                            "parsed_ok_count": r["parsed_ok_count"],
                            "file_count": r["file_count"],
                            "size_bytes": r["size_bytes"],
                            "created_at": r["created_at"],
                            "reason": (
                                f"非激活残缺/失败快照已超保留期（超过 {incomplete_ttl_days} 天，"
                                f"仅 {r['parsed_ok_count']}/{EXPECTED_REPORT_COUNT} 表）"
                            ),
                        }
                    )
                else:
                    recent_incomplete_count += 1

        reclaimable_bytes = sum(int(c["size_bytes"]) for c in candidates)
        return {
            "dry_run": True,
            "current_month": current_month,
            "rolling_months": sorted(rolling_months),
            "policy": {
                "auto_cleanup_enabled": bool(self.settings.snapshot_auto_cleanup_enabled),
                "keep_current_month": keep_current,
                "keep_history_month": keep_history,
                "incomplete_ttl_days": incomplete_ttl_days,
            },
            "total_snapshots": len(records),
            "delete_count": len(candidates),
            "deleted_count": 0,
            "keep_count": len(records) - len(candidates),
            "reclaimable_bytes": reclaimable_bytes,
            "reclaimed_bytes": 0,
            "protected_summary": {
                "active_count": active_count,
                "manual_upload_count": manual_upload_count,
                "month_anchor_count": month_anchor_count,
                "recent_incomplete_count": recent_incomplete_count,
            },
            "candidates": candidates,
            "deleted_version_ids": [],
        }

    def execute_retention_cleanup(
        self,
        *,
        dry_run: bool = True,
        actor_username: str = "system",
        actor_role: str = "ADMIN",
        now_dt: datetime | None = None,
        trigger: str = "manual",
    ) -> dict[str, Any]:
        """执行（或 dry_run 预览）快照保留策略清理，在跨进程写锁与单版本 ETL 锁保护下原子清理 7 张关联表与磁盘目录并落审计。"""
        if dry_run:
            return self.plan_retention_cleanup(now_dt=now_dt)

        with self._acquire_snapshot_write_lock():
            plan = self.plan_retention_cleanup(now_dt=now_dt)
            candidates = list(plan["candidates"])
            deleted_ids: list[str] = []
            reclaimed_bytes = 0
            dirs_to_cleanup: list[Path] = []

            if candidates:
                for cand in candidates:
                    vid = str(cand["version_id"])
                    with self._acquire_etl_lock_for_version(vid):
                        with Session(self.engine) as session:
                            ver = session.execute(
                                select(DatasetVersionORM).where(DatasetVersionORM.version_id == vid)
                            ).scalar_one_or_none()
                            # 执行前二次防误删校验：绝不删激活版或手工上传包
                            if ver is None or ver.is_active or ver.source_type != "weboperon":
                                continue
                            ver_ok_cnt = int(
                                session.execute(
                                    select(func.count())
                                    .select_from(DatasetFileORM)
                                    .where(
                                        DatasetFileORM.version_id == vid,
                                        DatasetFileORM.parse_status == "ok",
                                    )
                                ).scalar_one()
                                or 0
                            )
                            # 红线③二次核验：若待删版本是完整 24/24，确保同自然月删后至少仍存 1 份完整快照
                            if ver.status == "ready" and ver_ok_cnt >= EXPECTED_REPORT_COUNT:
                                target_m = (
                                    (ver.target_month or "").strip()[:7]
                                    or (ver.period_start or "").strip()[:7]
                                )
                                same_month_vers = session.execute(
                                    select(DatasetVersionORM).where(DatasetVersionORM.status == "ready")
                                ).scalars().all()
                                complete_in_month = 0
                                for mv in same_month_vers:
                                    mm = (mv.target_month or "").strip()[:7] or (mv.period_start or "").strip()[:7]
                                    if mm != target_m:
                                        continue
                                    m_ok = int(
                                        session.execute(
                                            select(func.count())
                                            .select_from(DatasetFileORM)
                                            .where(
                                                DatasetFileORM.version_id == mv.version_id,
                                                DatasetFileORM.parse_status == "ok",
                                            )
                                        ).scalar_one()
                                        or 0
                                    )
                                    if m_ok >= EXPECTED_REPORT_COUNT:
                                        complete_in_month += 1
                                if complete_in_month <= 1:
                                    continue

                            _purge_version_db_rows(session, vid)
                            session.commit()
                            deleted_ids.append(vid)
                            reclaimed_bytes += int(cand["size_bytes"])
                            dirs_to_cleanup.append((self.snapshots_root / vid).resolve())

                if deleted_ids:
                    with Session(self.engine) as session:
                        self._audit(
                            session,
                            actor_username=actor_username,
                            actor_role=actor_role,
                            action="SNAPSHOT_RETENTION_CLEANUP",
                            target_type="dataset_version",
                            target_id=f"batch:{len(deleted_ids)}",
                            detail={
                                "trigger": trigger,
                                "current_month": plan["current_month"],
                                "policy": plan["policy"],
                                "deleted_count": len(deleted_ids),
                                "deleted_version_ids": deleted_ids,
                                "reclaimed_bytes": reclaimed_bytes,
                            },
                        )
                        session.commit()

                for ver_dir in dirs_to_cleanup:
                    if self.snapshots_root in ver_dir.parents and ver_dir.exists():
                        _rmtree_readonly(ver_dir)

            return {
                **plan,
                "dry_run": False,
                "deleted_count": len(deleted_ids),
                "reclaimed_bytes": reclaimed_bytes,
                "deleted_version_ids": deleted_ids,
            }

    def resolve_snapshot_file(self, version_id: str, report_key: str) -> tuple[str, Path]:
        with Session(self.engine) as session:
            ver = session.execute(
                select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
            ).scalar_one_or_none()
            if ver is None:
                raise SnapshotNotFoundError(f"Dataset version not found: {version_id}")
            f_orm = session.execute(
                select(DatasetFileORM).where(
                    DatasetFileORM.version_id == version_id,
                    DatasetFileORM.report_key == report_key,
                )
            ).scalar_one_or_none()
            if f_orm is None:
                raise SnapshotNotFoundError(f"Report {report_key!r} not found in version {version_id}")
            raw_dir = Path(ver.snapshot_dir).resolve()
            candidate = (raw_dir / _safe_basename(f_orm.filename)).resolve()
            if raw_dir not in candidate.parents or not candidate.is_file():
                raise SnapshotNotFoundError(f"Snapshot file missing on disk: {f_orm.filename}")
            return f_orm.filename, candidate

    def build_snapshot_zip(
        self,
        version_id: str,
        *,
        report_keys: Sequence[str] | None = None,
        actor_username: str = "system",
        actor_role: str = "VIEWER",
    ) -> tuple[str, bytes]:
        """将指定快照的全部或已选标准表原件打包为中文命名 ZIP（严禁改写原件）。"""
        catalog_order = {item.report_key: idx for idx, item in enumerate(REPORT_CATALOG)}
        requested_clean: list[str] = []
        seen_req: set[str] = set()
        if report_keys:
            for raw_k in report_keys:
                clean_k = str(raw_k or "").strip()
                if clean_k and clean_k not in seen_req:
                    seen_req.add(clean_k)
                    requested_clean.append(clean_k)

        with Session(self.engine) as session:
            ver = session.execute(
                select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
            ).scalar_one_or_none()
            if ver is None:
                raise SnapshotNotFoundError(f"未找到指定快照版本：{version_id}")

            file_orms = session.execute(
                select(DatasetFileORM).where(DatasetFileORM.version_id == version_id)
            ).scalars().all()
            file_map = {f.report_key: f for f in file_orms}
            raw_dir = Path(ver.snapshot_dir).resolve()

            selected_items: list[tuple[DatasetFileORM, Path]] = []
            if requested_clean:
                for rk in requested_clean:
                    f_orm = file_map.get(rk)
                    if f_orm is None:
                        continue
                    candidate = (raw_dir / _safe_basename(f_orm.filename)).resolve()
                    if raw_dir in candidate.parents and candidate.is_file():
                        selected_items.append((f_orm, candidate))
            else:
                ordered_orms = sorted(
                    file_orms,
                    key=lambda f: (catalog_order.get(f.report_key, 999), f.report_key),
                )
                for f_orm in ordered_orms:
                    candidate = (raw_dir / _safe_basename(f_orm.filename)).resolve()
                    if raw_dir in candidate.parents and candidate.is_file():
                        selected_items.append((f_orm, candidate))

            if not selected_items:
                raise SnapshotError("未找到可打包下载的原始报表文件，请确认所选报表已上传就绪。")

            month_raw = (ver.target_month or ver.period_start[:7] or ver.version_id).strip()
            month_tag = re.sub(r"[^0-9A-Za-z_\-]+", "_", month_raw).strip("_") or "快照"
            count = len(selected_items)
            if requested_clean:
                zip_name = f"零售原件_{month_tag}_已选{count}表.zip"
            else:
                zip_name = f"零售原件_{month_tag}_全量{count}表.zip"

            buf = io.BytesIO()
            used_arcnames: set[str] = set()
            with zipfile.ZipFile(buf, "w") as zf:
                for f_orm, abs_path in selected_items:
                    spec = REPORT_CATALOG_MAP.get(f_orm.report_key)
                    ext = abs_path.suffix.lower() or (spec.file_ext if spec else ".xlsx")
                    if spec is not None:
                        clean_base = re.sub(r'[:\\/*?"<>|]+', "_", spec.name).strip()
                        arcname = f"{clean_base}{ext}"
                    else:
                        arcname = _safe_basename(f_orm.filename)
                    if arcname in used_arcnames:
                        stem = Path(arcname).stem
                        arcname = f"{stem}_{f_orm.report_key}{ext}"
                    used_arcnames.add(arcname)
                    # .xlsx/.xlsm 内部已压缩，使用 ZIP_STORED 极速打包；.xls 使用压缩节省体积
                    comp = zipfile.ZIP_STORED if ext in (".xlsx", ".xlsm") else zipfile.ZIP_DEFLATED
                    zf.write(abs_path, arcname=arcname, compress_type=comp)

            self._audit(
                session,
                actor_username=actor_username,
                actor_role=actor_role,
                action="SNAPSHOT_ZIP_DOWNLOADED",
                target_type="dataset_version",
                target_id=version_id,
                detail={
                    "mode": "selected" if requested_clean else "all",
                    "file_count": count,
                    "report_keys": [f_orm.report_key for f_orm, _ in selected_items],
                },
            )
            session.commit()
            return zip_name, buf.getvalue()

    def list_audit_logs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with Session(self.engine) as session:
            rows = session.execute(
                select(AuditLogORM).order_by(AuditLogORM.id.desc()).limit(max(1, min(limit, 200)))
            ).scalars().all()
            return [
                {
                    "id": r.id,
                    "actor_username": r.actor_username,
                    "actor_role": r.actor_role,
                    "action": r.action,
                    "target_type": r.target_type,
                    "target_id": r.target_id,
                    "detail": json.loads(r.detail_json or "{}"),
                    "cost_rmb": str(r.cost_rmb) if r.cost_rmb is not None else None,
                    "created_at": format_cn_iso(r.created_at),
                }
                for r in rows
            ]

    def _version_to_dict(self, ver: DatasetVersionORM, files: Sequence[DatasetFileORM]) -> dict[str, Any]:
        recon = json.loads(ver.reconciliation_json or "{}")
        return {
            "version_id": ver.version_id,
            "title": ver.title,
            "source_type": ver.source_type,
            "upstream_job_id": ver.upstream_job_id,
            "target_month": ver.target_month,
            "period_start": ver.period_start,
            "period_end": ver.period_end,
            "area_code": ver.area_code,
            "status": ver.status,
            "is_active": bool(ver.is_active),
            "created_by": ver.created_by,
            "created_at": format_cn_iso(ver.created_at),
            "file_count": len(files),
            "parsed_ok_count": sum(1 for f in files if f.parse_status == "ok"),
            "parsed_failed_count": sum(1 for f in files if f.parse_status == "failed"),
            "reconciliation": recon,
            "files": [
                {
                    "report_key": f.report_key,
                    "filename": f.filename,
                    "sha256": f.sha256,
                    "size_bytes": f.size_bytes,
                    "row_count": f.row_count,
                    "parse_status": f.parse_status,
                    "warnings": json.loads(f.warnings_json or "[]"),
                }
                for f in files
            ],
        }

    # ------------------------------------------------------------------
    # R10.7 · 跨 Worker 后台异步批量同步历史月（复用 RuleProfileORM，零 Redis / 零改表）
    # ------------------------------------------------------------------
    @staticmethod
    def _default_batch_sync_state() -> dict[str, Any]:
        return {
            "task_id": "",
            "status": "idle",
            "total": 0,
            "completed_count": 0,
            "success_count": 0,
            "reused_count": 0,
            "failed_count": 0,
            "current_month": "",
            "current_job_id": "",
            "keep_active": True,
            "connection_name": "",
            "started_by": "",
            "started_at": "",
            "updated_at": "",
            "finished_at": "",
            "summary_text": "",
            "items": [],
        }

    def _is_pg_batch_sync_lock_held(self) -> bool:
        """在 PostgreSQL 下查询 pg_locks 确认集群中是否有任意 Worker 持有后台批量同步锁。"""
        if self.engine.dialect.name != "postgresql":
            return False
        cls_id = (BATCH_SYNC_PG_LOCK_KEY >> 32) & 0xFFFFFFFF
        obj_id = BATCH_SYNC_PG_LOCK_KEY & 0xFFFFFFFF
        try:
            with self.engine.connect() as conn:
                held = conn.execute(
                    text(
                        "SELECT EXISTS("
                        "SELECT 1 FROM pg_locks "
                        "WHERE locktype = 'advisory' AND granted AND objsubid = 1 "
                        "AND classid = :cls_id AND objid = :obj_id"
                        ")"
                    ),
                    {"cls_id": cls_id, "obj_id": obj_id},
                ).scalar()
                return bool(held)
        except Exception:
            return False

    def _load_batch_sync_state(self) -> dict[str, Any]:
        base = self._default_batch_sync_state()
        with Session(self.engine) as session:
            row = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == BATCH_SYNC_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            if row is None:
                return base
            try:
                raw = json.loads(row.config_json or "{}")
            except ValueError:
                return base
            if not isinstance(raw, dict):
                return base
            for k in base.keys():
                if k in raw:
                    base[k] = raw[k]
            if not base["updated_at"]:
                base["updated_at"] = format_cn_iso(row.updated_at)
            return base

    def _save_batch_sync_state(
        self,
        state: Mapping[str, Any],
        *,
        actor_username: str,
        actor_role: str = "ANALYST",
        audit_action: str | None = None,
        audit_detail: Mapping[str, Any] | None = None,
    ) -> None:
        payload_str = json.dumps(dict(state), ensure_ascii=False, sort_keys=True)
        with Session(self.engine) as session:
            existing = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == BATCH_SYNC_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            if existing is None:
                session.add(
                    RuleProfileORM(
                        rule_type=BATCH_SYNC_RULE_TYPE,
                        name=BATCH_SYNC_RULE_NAME,
                        config_json=payload_str,
                        is_active=True,
                        updated_by=actor_username,
                    )
                )
            else:
                existing.config_json = payload_str
                existing.updated_by = actor_username
                existing.updated_at = datetime.now(timezone.utc)
            if audit_action:
                self._audit(
                    session,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action=audit_action,
                    target_type="batch_sync",
                    target_id=str(state.get("task_id") or ""),
                    detail=audit_detail or {},
                )
            session.commit()

    def _is_batch_state_fresh_running(self, state: Mapping[str, Any]) -> bool:
        if state.get("status") != "running":
            return False
        updated_str = str(state.get("updated_at") or state.get("started_at") or "").strip()
        if not updated_str:
            return False
        try:
            dt = datetime.fromisoformat(updated_str)
            dt_cn = to_cn_datetime(dt)
            age = (now_cn() - dt_cn).total_seconds()
            return age < BATCH_SYNC_STALE_TIMEOUT_SECONDS
        except ValueError:
            return False

    def get_batch_sync_status(self) -> dict[str, Any]:
        """查询当前最新或运行中的批量同步任务进度（全 Worker 共享数据库持久化视图）。"""
        state = self._load_batch_sync_state()
        if state.get("status") == "running" and self.engine.dialect.name == "postgresql":
            local_lock = _get_batch_sync_lock(str(self.engine.url))
            if not local_lock.locked() and not self._is_pg_batch_sync_lock_held():
                # Worker 异常崩溃或重启后 PG 已自动释放咨询锁，标记为中断避免界面永久卡在 running
                state["status"] = "failed"
                state["current_month"] = ""
                state["current_job_id"] = ""
                state["summary_text"] = "上次后台批量同步任务因服务重启中断，请重新发起。"
                state["finished_at"] = state["finished_at"] or format_cn_iso(now_cn())
        return state

    def start_batch_sync(
        self,
        items: Sequence[Mapping[str, Any]],
        *,
        keep_active: bool = True,
        connection_name: str | None = None,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> dict[str, Any]:
        """启动后台批量同步线程（PG 咨询锁 + 进程锁防重入，每完成 1 个月即写回 RuleProfileORM）。"""
        clean_items: list[dict[str, str]] = []
        seen_jobs: set[str] = set()
        for raw in items:
            job_id = str(raw.get("job_id") or "").strip()
            target_month = str(raw.get("target_month") or "").strip()[:7]
            area_code = str(raw.get("area_code") or "").strip()
            if not job_id or job_id in seen_jobs:
                continue
            seen_jobs.add(job_id)
            clean_items.append(
                {
                    "job_id": job_id,
                    "target_month": target_month,
                    "area_code": area_code,
                }
            )
        if not clean_items:
            raise SnapshotError("请至少选择 1 个上游历史月份批次后再启动批量同步。")

        scope = str(self.engine.url)
        local_lock = _get_batch_sync_lock(scope)
        if not local_lock.acquire(blocking=False):
            cur = self._load_batch_sync_state()
            raise BatchSyncConflictError(
                "已有批量同步任务正在后台运行中，请等待当前任务完成。",
                task_id=str(cur.get("task_id") or ""),
            )

        pg_conn = None
        lock_handed_to_thread = False
        try:
            if self.engine.dialect.name == "postgresql":
                pg_conn = self.engine.connect()
                acquired = bool(
                    pg_conn.execute(
                        text("SELECT pg_try_advisory_lock(:k)"),
                        {"k": BATCH_SYNC_PG_LOCK_KEY},
                    ).scalar()
                )
                pg_conn.commit()
                if not acquired:
                    cur = self._load_batch_sync_state()
                    raise BatchSyncConflictError(
                        "已有批量同步任务在其他工作进程中运行，请等待当前任务完成。",
                        task_id=str(cur.get("task_id") or ""),
                    )
            else:
                cur = self._load_batch_sync_state()
                if self._is_batch_state_fresh_running(cur):
                    raise BatchSyncConflictError(
                        "已有批量同步任务正在后台运行中，请等待当前任务完成。",
                        task_id=str(cur.get("task_id") or ""),
                    )

            now_iso = format_cn_iso(now_cn())
            task_id = _new_version_id("bsync")
            total = len(clean_items)
            state: dict[str, Any] = {
                "task_id": task_id,
                "status": "running",
                "total": total,
                "completed_count": 0,
                "success_count": 0,
                "reused_count": 0,
                "failed_count": 0,
                "current_month": clean_items[0]["target_month"],
                "current_job_id": clean_items[0]["job_id"],
                "keep_active": bool(keep_active),
                "connection_name": (connection_name or "").strip(),
                "started_by": actor_username,
                "started_at": now_iso,
                "updated_at": now_iso,
                "finished_at": "",
                "summary_text": f"正在同步 1/{total}：{clean_items[0]['target_month'] or clean_items[0]['job_id']}...",
                "items": [
                    {
                        "job_id": it["job_id"],
                        "target_month": it["target_month"],
                        "area_code": it["area_code"],
                        "status": "pending",
                        "version_id": "",
                        "parsed_ok_count": 0,
                        "file_count": 0,
                        "is_active": False,
                        "elapsed_ms": 0,
                        "message": "等待同步",
                    }
                    for it in clean_items
                ],
            }
            self._save_batch_sync_state(
                state,
                actor_username=actor_username,
                actor_role=actor_role,
                audit_action="BATCH_SYNC_STARTED",
                audit_detail={
                    "task_id": task_id,
                    "total": total,
                    "keep_active": bool(keep_active),
                    "months": [it["target_month"] for it in clean_items],
                },
            )

            def _worker() -> None:
                ok_new = 0
                ok_reused = 0
                fail_cnt = 0
                try:
                    for idx, it in enumerate(clean_items):
                        item_entry = state["items"][idx]
                        month_lbl = it["target_month"] or it["job_id"]
                        state["current_month"] = it["target_month"]
                        state["current_job_id"] = it["job_id"]
                        state["summary_text"] = f"正在同步 {idx + 1}/{total}：{month_lbl}..."
                        state["updated_at"] = format_cn_iso(now_cn())
                        item_entry["status"] = "running"
                        item_entry["message"] = "同步入库中..."
                        try:
                            self._save_batch_sync_state(state, actor_username=actor_username, actor_role=actor_role)
                        except Exception:
                            pass

                        t0 = time.monotonic()
                        try:
                            outcome = self.sync_from_weboperon(
                                connection_name=connection_name or None,
                                job_id=it["job_id"],
                                target_month=it["target_month"] or None,
                                area_code=it["area_code"] or None,
                                activate=not keep_active,
                                actor_username=actor_username,
                                actor_role=actor_role,
                            )
                            elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                            ver = outcome.version
                            ok_cnt = int(ver.get("parsed_ok_count") or 0)
                            file_cnt = int(ver.get("file_count") or 0)
                            total_show = max(EXPECTED_REPORT_COUNT, file_cnt, ok_cnt)
                            item_entry["version_id"] = str(ver.get("version_id") or "")
                            item_entry["parsed_ok_count"] = ok_cnt
                            item_entry["file_count"] = file_cnt
                            item_entry["is_active"] = bool(ver.get("is_active"))
                            item_entry["elapsed_ms"] = elapsed_ms
                            if outcome.idempotent_reused:
                                ok_reused += 1
                                item_entry["status"] = "reused"
                                item_entry["message"] = f"已是最新（{ok_cnt}/{total_show} 表）"
                            else:
                                ok_new += 1
                                item_entry["status"] = "synced"
                                act_tag = " · 已激活" if ver.get("is_active") else ""
                                item_entry["message"] = f"已入库（{ok_cnt}/{total_show} 表{act_tag}）"
                        except Exception as exc:
                            elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                            fail_cnt += 1
                            msg = str(exc).strip() or "同步失败"
                            item_entry["status"] = "failed"
                            item_entry["elapsed_ms"] = elapsed_ms
                            item_entry["message"] = msg[:180]

                        state["completed_count"] = idx + 1
                        state["success_count"] = ok_new
                        state["reused_count"] = ok_reused
                        state["failed_count"] = fail_cnt
                        state["updated_at"] = format_cn_iso(now_cn())
                        try:
                            self._save_batch_sync_state(state, actor_username=actor_username, actor_role=actor_role)
                        except Exception:
                            pass

                    keep_tip = (
                        "（当前激活版本保持不变；若所选月份恰为激活版原地升表则自动无缝升级）"
                        if keep_active
                        else ""
                    )
                    state["current_month"] = ""
                    state["current_job_id"] = ""
                    state["status"] = "failed" if (fail_cnt == total and total > 0) else "completed"
                    state["summary_text"] = (
                        f"批量同步完成：新入库/升级 {ok_new} 个月，复用 {ok_reused} 个月，失败 {fail_cnt} 个月{keep_tip}。"
                    )
                    done_iso = format_cn_iso(now_cn())
                    state["finished_at"] = done_iso
                    state["updated_at"] = done_iso
                    try:
                        self._save_batch_sync_state(
                            state,
                            actor_username=actor_username,
                            actor_role=actor_role,
                            audit_action="BATCH_SYNC_COMPLETED",
                            audit_detail={
                                "task_id": task_id,
                                "status": state["status"],
                                "total": total,
                                "success_count": ok_new,
                                "reused_count": ok_reused,
                                "failed_count": fail_cnt,
                            },
                        )
                    except Exception:
                        pass
                finally:
                    if pg_conn is not None:
                        try:
                            pg_conn.execute(
                                text("SELECT pg_advisory_unlock(:k)"),
                                {"k": BATCH_SYNC_PG_LOCK_KEY},
                            )
                            pg_conn.commit()
                        except Exception:
                            pass
                        finally:
                            pg_conn.close()
                    local_lock.release()

            t = threading.Thread(target=_worker, name=f"ri-batch-sync-{task_id}", daemon=True)
            self._batch_sync_thread = t
            t.start()
            lock_handed_to_thread = True
            return dict(state)
        finally:
            if not lock_handed_to_thread:
                if pg_conn is not None:
                    try:
                        pg_conn.execute(
                            text("SELECT pg_advisory_unlock(:k)"),
                            {"k": BATCH_SYNC_PG_LOCK_KEY},
                        )
                        pg_conn.commit()
                    except Exception:
                        pass
                    finally:
                        pg_conn.close()
                local_lock.release()
