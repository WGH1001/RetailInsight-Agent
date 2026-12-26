# -*- coding: utf-8 -*-
"""R10 · SQLite → PostgreSQL 16 幂等原子迁移与 12 表精确验真脚本。

特性：
1. 覆盖全部 12 张既定 ORM 表（PG16 归属 schema='retail'），保持显式主键 id 并在插入后同步全部 12 张表 serial 序列；
2. 原子事务写入，支持幂等重跑（ON CONFLICT DO NOTHING）或显式 --truncate-target 洁净重建；
3. 全程 Decimal 精确量化（绝不经 float），完整保留 AES-256-GCM 二进制密文与 nonce；
4. 迁移后自动执行 12 表全量验真：逐表行数、核心金额 Decimal 精确合计、加密凭证字节一致性（可选解密冒烟）及快照清单/勾稽一致性。
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Engine

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.crypto import decrypt_secret, decode_master_key  # noqa: E402
from core.db_engine import (  # noqa: E402
    create_db_engine,
    is_postgres_engine,
    is_postgres_url,
    mask_database_url,
)
from core.db_models import init_database  # noqa: E402
from core.time_utils import to_cn_datetime  # noqa: E402

ALL_12_TABLES: tuple[str, ...] = (
    "users",
    "upstream_connections",
    "audit_logs",
    "dataset_versions",
    "dataset_files",
    "dim_stores",
    "fact_store_monthly",
    "fact_store_daily_sales",
    "fact_member_segments",
    "rule_profiles",
    "saved_views",
    "ai_reports",
)

_QUANT_2 = Decimal("0.01")
_QUANT_4 = Decimal("0.0001")

# 各表列定义与冲突去重键（与 core/db_models.py 12 表严格 1:1 对齐）
_TABLE_SPECS: tuple[dict[str, Any], ...] = (
    {
        "table": "users",
        "columns": (
            "id",
            "username",
            "display_name",
            "role",
            "password_hash",
            "password_salt",
            "scope_supervisors_json",
            "preferences_json",
            "is_active",
            "created_at",
            "updated_at",
        ),
        "conflict": ("id",),
        "bool_cols": ("is_active",),
        "dt_cols": ("created_at", "updated_at"),
        "dec2_cols": (),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "upstream_connections",
        "columns": (
            "id",
            "name",
            "base_url",
            "tenant_id",
            "username",
            "password_ciphertext",
            "password_nonce",
            "default_area_code",
            "is_default",
            "is_enabled",
            "created_at",
            "updated_at",
        ),
        "conflict": ("id",),
        "bool_cols": ("is_default", "is_enabled"),
        "dt_cols": ("created_at", "updated_at"),
        "dec2_cols": (),
        "dec4_cols": (),
        "bin_cols": ("password_ciphertext", "password_nonce"),
    },
    {
        "table": "audit_logs",
        "columns": (
            "id",
            "actor_username",
            "actor_role",
            "action",
            "target_type",
            "target_id",
            "detail_json",
            "cost_rmb",
            "created_at",
        ),
        "conflict": ("id",),
        "bool_cols": (),
        "dt_cols": ("created_at",),
        "dec2_cols": (),
        "dec4_cols": ("cost_rmb",),
        "bin_cols": (),
    },
    {
        "table": "dataset_versions",
        "columns": (
            "id",
            "version_id",
            "title",
            "source_type",
            "upstream_job_id",
            "target_month",
            "period_start",
            "period_end",
            "area_code",
            "status",
            "is_active",
            "snapshot_dir",
            "manifest_json",
            "reconciliation_json",
            "created_by",
            "created_at",
        ),
        "conflict": ("id",),
        "bool_cols": ("is_active",),
        "dt_cols": ("created_at",),
        "dec2_cols": (),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "dataset_files",
        "columns": (
            "id",
            "version_id",
            "report_key",
            "filename",
            "sha256",
            "size_bytes",
            "row_count",
            "parse_status",
            "warnings_json",
            "created_at",
        ),
        "conflict": ("id",),
        "bool_cols": (),
        "dt_cols": ("created_at",),
        "dec2_cols": (),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "dim_stores",
        "columns": (
            "id",
            "version_id",
            "store_name",
            "store_code",
            "supervisor",
            "line_name",
            "brand_code",
            "brand_name",
            "biz_type",
            "store_level",
            "combo_type",
            "is_closed",
        ),
        "conflict": ("id",),
        "bool_cols": ("is_closed",),
        "dt_cols": (),
        "dec2_cols": (),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "fact_store_monthly",
        "columns": (
            "id",
            "version_id",
            "store_name",
            "target_yuan",
            "sales_yuan",
            "prior_2101_yuan",
            "prior_4204_yuan",
            "orders_cnt",
            "prior_orders_cnt",
            "units_cnt",
            "prior_units_cnt",
            "big_order_cnt",
            "prior_big_order_cnt",
            "four_plus_order_cnt",
            "prior_four_plus_order_cnt",
            "new_cust_sales_yuan",
            "prior_new_cust_sales_yuan",
            "old_cust_sales_yuan",
            "prior_old_cust_sales_yuan",
            "eeka_mall_sales_yuan",
            "eeka_mall_qty",
            "brand_mall_sales_yuan",
            "brand_mall_qty",
            "prior_mall_sales_yuan",
            "new_member_paid_cnt",
            "wecom_added_cum_cnt",
            "wecom_added_period_cnt",
            "ec_moment_target_cnt",
            "ec_moment_done_cnt",
            "ec_chat_target_cnt",
            "ec_chat_done_cnt",
            "ec_invite_target_cnt",
            "ec_invite_done_cnt",
            "recharge_principal_yuan",
            "recharge_prior_yuan",
            "pickup_pos_yuan",
            "pickup_cs_yuan",
            "stored_balance_yuan",
            "points_gain",
            "points_used",
            "points_total_deduct",
            "gift_opening_stock",
            "gift_closing_stock",
            "gift_redeemed_cnt",
            "gift_order_cnt",
            "gift_driven_sales_yuan",
        ),
        "conflict": ("id",),
        "bool_cols": (),
        "dt_cols": (),
        "dec2_cols": (
            "target_yuan",
            "sales_yuan",
            "prior_2101_yuan",
            "prior_4204_yuan",
            "new_cust_sales_yuan",
            "prior_new_cust_sales_yuan",
            "old_cust_sales_yuan",
            "prior_old_cust_sales_yuan",
            "eeka_mall_sales_yuan",
            "brand_mall_sales_yuan",
            "prior_mall_sales_yuan",
            "recharge_principal_yuan",
            "recharge_prior_yuan",
            "pickup_pos_yuan",
            "pickup_cs_yuan",
            "stored_balance_yuan",
            "gift_driven_sales_yuan",
        ),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "fact_store_daily_sales",
        "columns": (
            "id",
            "version_id",
            "period_type",
            "sale_date",
            "store_name",
            "channel_group",
            "sales_yuan",
            "sales_qty",
        ),
        "conflict": ("id",),
        "bool_cols": (),
        "dt_cols": (),
        "dec2_cols": ("sales_yuan",),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "fact_member_segments",
        "columns": (
            "id",
            "version_id",
            "store_name",
            "segment_type",
            "segment_key",
            "member_cnt",
            "buyer_cnt",
            "contrib_yuan",
            "prior_member_cnt",
            "prior_buyer_cnt",
            "prior_contrib_yuan",
        ),
        "conflict": ("id",),
        "bool_cols": (),
        "dt_cols": (),
        "dec2_cols": ("contrib_yuan", "prior_contrib_yuan"),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "rule_profiles",
        "columns": (
            "id",
            "rule_type",
            "name",
            "config_json",
            "is_active",
            "updated_by",
            "updated_at",
        ),
        "conflict": ("id",),
        "bool_cols": ("is_active",),
        "dt_cols": ("updated_at",),
        "dec2_cols": (),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "saved_views",
        "columns": (
            "id",
            "name",
            "page_key",
            "owner_username",
            "is_shared",
            "view_spec_json",
            "created_at",
        ),
        "conflict": ("id",),
        "bool_cols": ("is_shared",),
        "dt_cols": ("created_at",),
        "dec2_cols": (),
        "dec4_cols": (),
        "bin_cols": (),
    },
    {
        "table": "ai_reports",
        "columns": (
            "id",
            "version_id",
            "rule_hash",
            "filter_hash",
            "facts_json",
            "anomalies_json",
            "summary_markdown",
            "model_name",
            "prompt_tokens",
            "completion_tokens",
            "cost_rmb",
            "created_by",
            "created_at",
        ),
        "conflict": ("id",),
        "bool_cols": (),
        "dt_cols": ("created_at",),
        "dec2_cols": (),
        "dec4_cols": ("cost_rmb",),
        "bin_cols": (),
    },
)

_PARITY_DECIMAL_CHECKS: tuple[tuple[str, str, int], ...] = (
    ("fact_store_monthly", "target_yuan", 2),
    ("fact_store_monthly", "sales_yuan", 2),
    ("fact_store_monthly", "prior_2101_yuan", 2),
    ("fact_store_monthly", "eeka_mall_sales_yuan", 2),
    ("fact_store_monthly", "brand_mall_sales_yuan", 2),
    ("fact_store_monthly", "recharge_principal_yuan", 2),
    ("fact_store_monthly", "stored_balance_yuan", 2),
    ("fact_store_monthly", "gift_driven_sales_yuan", 2),
    ("fact_store_daily_sales", "sales_yuan", 2),
    ("fact_member_segments", "contrib_yuan", 2),
    ("fact_member_segments", "prior_contrib_yuan", 2),
    ("audit_logs", "cost_rmb", 4),
    ("ai_reports", "cost_rmb", 4),
)


@dataclass(frozen=True)
class TableMigrationStat:
    table: str
    sqlite_rows: int
    target_rows_before: int
    target_rows_after: int
    inserted: int


@dataclass(frozen=True)
class MigrationParityReport:
    all_passed: bool
    table_count_matches: dict[str, dict[str, int | bool]]
    decimal_sum_checks: dict[str, dict[str, str | bool]]
    encrypted_credentials_checked: int
    encrypted_credentials_matched: bool
    encrypted_credentials_decrypted: int
    snapshots_checked: int
    snapshots_matched: bool
    dataset_files_checked: int
    dataset_files_matched: bool
    mismatches: tuple[str, ...]


@dataclass(frozen=True)
class MigrationReport:
    dry_run: bool
    verify_only: bool
    sqlite_path: str
    masked_target_url: str
    target_dialect: str
    table_stats: tuple[TableMigrationStat, ...]
    parity: MigrationParityReport | None


def _fq_table(table: str, *, is_pg: bool) -> str:
    return f"retail.{table}" if is_pg else table


def _parse_dt(raw: Any, *, is_pg: bool) -> Any:
    if raw is None or str(raw).strip() == "":
        return None
    if isinstance(raw, datetime):
        dt = to_cn_datetime(raw)
    else:
        txt = str(raw).strip().replace(" ", "T")
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        parsed = datetime.fromisoformat(txt)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        dt = to_cn_datetime(parsed)
    return dt if is_pg else dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")


def _parse_dec(raw: Any, *, scale: int, is_pg: bool) -> Any:
    if raw is None or str(raw).strip() == "":
        return None
    quant = _QUANT_4 if scale == 4 else _QUANT_2
    val = Decimal(str(raw).strip()).quantize(quant, rounding=ROUND_HALF_UP)
    return val if is_pg else f"{val:.{scale}f}"


def _read_sqlite_rows(sqlite_path: Path, table: str) -> list[dict[str, Any]]:
    conn = sqlite3.connect(str(sqlite_path))
    conn.row_factory = sqlite3.Row
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if exists is None:
            return []
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _transform_row(raw: dict[str, Any], spec: dict[str, Any], *, is_pg: bool) -> dict[str, Any]:
    bool_cols = set(spec["bool_cols"])
    dt_cols = set(spec["dt_cols"])
    dec2_cols = set(spec["dec2_cols"])
    dec4_cols = set(spec["dec4_cols"])
    bin_cols = set(spec["bin_cols"])

    out: dict[str, Any] = {}
    for col in spec["columns"]:
        val = raw.get(col)
        if col in bool_cols:
            out[col] = bool(val) if val is not None else False
        elif col in dt_cols:
            out[col] = _parse_dt(val, is_pg=is_pg)
        elif col in dec2_cols:
            out[col] = _parse_dec(val, scale=2, is_pg=is_pg)
        elif col in dec4_cols:
            out[col] = _parse_dec(val, scale=4, is_pg=is_pg)
        elif col in bin_cols:
            if val is None:
                out[col] = b""
            elif isinstance(val, memoryview):
                out[col] = bytes(val)
            else:
                out[col] = bytes(val)
        else:
            out[col] = val
    return out


def _count_target(conn: Any, table: str, *, is_pg: bool) -> int:
    fq = _fq_table(table, is_pg=is_pg)
    return int(conn.execute(text(f"SELECT COUNT(*) FROM {fq}")).scalar_one())


def _sync_pg_sequence(conn: Any, table: str) -> None:
    fq = f"retail.{table}"
    conn.execute(
        text(
            f"""
            SELECT CASE
                WHEN (SELECT MAX(id) FROM {fq}) IS NULL
                    THEN setval(pg_get_serial_sequence('{fq}', 'id'), 1, false)
                ELSE setval(pg_get_serial_sequence('{fq}', 'id'), (SELECT MAX(id) FROM {fq}), true)
            END
            """
        )
    )


def _sum_decimal_sqlite(sqlite_path: Path, table: str, column: str, scale: int) -> Decimal:
    quant = _QUANT_4 if scale == 4 else _QUANT_2
    rows = _read_sqlite_rows(sqlite_path, table)
    total = Decimal("0")
    for r in rows:
        raw = r.get(column)
        if raw is not None and str(raw).strip() != "":
            total += Decimal(str(raw).strip())
    return total.quantize(quant, rounding=ROUND_HALF_UP)


def _sum_decimal_target(conn: Any, table: str, column: str, scale: int, *, is_pg: bool) -> Decimal:
    quant = _QUANT_4 if scale == 4 else _QUANT_2
    fq = _fq_table(table, is_pg=is_pg)
    rows = conn.execute(text(f"SELECT {column} FROM {fq} WHERE {column} IS NOT NULL")).scalars().all()
    total = Decimal("0")
    for raw in rows:
        txt = str(raw).strip()
        if txt:
            total += Decimal(txt)
    return total.quantize(quant, rounding=ROUND_HALF_UP)


def verify_migration_parity(
    sqlite_path: Path | str,
    target_engine: Engine,
    *,
    master_key: str | None = None,
) -> MigrationParityReport:
    """迁移后全量验真：12 表行数、Decimal 精确合计、加密凭证与快照清单一致性。"""
    src_path = Path(sqlite_path)
    is_pg = is_postgres_engine(target_engine)
    mismatches: list[str] = []
    table_count_matches: dict[str, dict[str, int | bool]] = {}
    decimal_sum_checks: dict[str, dict[str, str | bool]] = {}

    with target_engine.connect() as conn:
        # 1. 12 张表行数核对
        for table in ALL_12_TABLES:
            src_cnt = len(_read_sqlite_rows(src_path, table))
            dst_cnt = _count_target(conn, table, is_pg=is_pg)
            ok = src_cnt == dst_cnt
            table_count_matches[table] = {
                "sqlite_rows": src_cnt,
                "target_rows": dst_cnt,
                "match": ok,
            }
            if not ok:
                mismatches.append(f"表 {table} 行数不一致: sqlite={src_cnt}, target={dst_cnt}")

        # 2. 核心金额 Decimal 精确合计核对
        for table, column, scale in _PARITY_DECIMAL_CHECKS:
            key = f"{table}.{column}"
            src_sum = _sum_decimal_sqlite(src_path, table, column, scale)
            dst_sum = _sum_decimal_target(conn, table, column, scale, is_pg=is_pg)
            ok = src_sum == dst_sum
            decimal_sum_checks[key] = {
                "sqlite_sum": f"{src_sum:.{scale}f}",
                "target_sum": f"{dst_sum:.{scale}f}",
                "match": ok,
            }
            if not ok:
                mismatches.append(f"字段 {key} Decimal 合计不一致: sqlite={src_sum}, target={dst_sum}")

        # 3. 加密凭证核对（upstream_connections 二进制密文/nonce + llm_runtime_config 加密规则）
        src_conns = _read_sqlite_rows(src_path, "upstream_connections")
        fq_uc = _fq_table("upstream_connections", is_pg=is_pg)
        dst_conn_rows = conn.execute(
            text(
                f"SELECT name, base_url, tenant_id, username, password_ciphertext, password_nonce "
                f"FROM {fq_uc} ORDER BY name ASC"
            )
        ).mappings().all()
        dst_conn_map = {str(r["name"]): dict(r) for r in dst_conn_rows}

        cred_checked = 0
        cred_decrypted = 0
        cred_ok = True
        key_bytes = decode_master_key(master_key) if master_key else None

        for sc in src_conns:
            cred_checked += 1
            cname = str(sc["name"])
            dc = dst_conn_map.get(cname)
            if dc is None:
                cred_ok = False
                mismatches.append(f"目标库缺少上游连接凭证: {cname}")
                continue
            src_ct = bytes(sc["password_ciphertext"])
            src_nonce = bytes(sc["password_nonce"])
            dst_ct = bytes(dc["password_ciphertext"])
            dst_nonce = bytes(dc["password_nonce"])
            if src_ct != dst_ct or src_nonce != dst_nonce:
                cred_ok = False
                mismatches.append(f"上游连接 {cname} AES-256-GCM 密文或 nonce 不一致")
            elif key_bytes is not None:
                aad = f"retailinsight-upstream-v1|{cname}|{sc['tenant_id']}"
                try:
                    plain_src = decrypt_secret(src_ct, src_nonce, key_bytes=key_bytes, aad=aad)
                    plain_dst = decrypt_secret(dst_ct, dst_nonce, key_bytes=key_bytes, aad=aad)
                    if plain_src != plain_dst:
                        cred_ok = False
                        mismatches.append(f"上游连接 {cname} 解密结果不一致")
                    else:
                        cred_decrypted += 1
                except Exception as exc:
                    cred_ok = False
                    mismatches.append(f"上游连接 {cname} 解密验真失败: {exc}")

        src_llm_rules = [
            r for r in _read_sqlite_rows(src_path, "rule_profiles") if str(r.get("rule_type")) == "llm_runtime_config"
        ]
        fq_rp = _fq_table("rule_profiles", is_pg=is_pg)
        dst_llm_rows = conn.execute(
            text(f"SELECT id, config_json FROM {fq_rp} WHERE rule_type = 'llm_runtime_config' ORDER BY id ASC")
        ).mappings().all()
        dst_llm_map = {int(r["id"]): str(r["config_json"]) for r in dst_llm_rows}
        for lr in src_llm_rules:
            cred_checked += 1
            rid = int(lr["id"])
            dst_cfg_raw = dst_llm_map.get(rid)
            if dst_cfg_raw != str(lr["config_json"]):
                cred_ok = False
                mismatches.append(f"运行时模型配置 rule_profiles.id={rid} 密文 JSON 不一致")
            elif key_bytes is not None:
                try:
                    cfg_obj = json.loads(dst_cfg_raw or "{}")
                    enc_b64 = str(cfg_obj.get("api_key_enc_b64") or "").strip()
                    nonce_b64 = str(cfg_obj.get("api_key_nonce_b64") or "").strip()
                    if enc_b64 and nonce_b64:
                        ct = base64.b64decode(enc_b64.encode("ascii"))
                        nonce = base64.b64decode(nonce_b64.encode("ascii"))
                        plain_llm = decrypt_secret(
                            ct,
                            nonce,
                            key_bytes=key_bytes,
                            aad="retailinsight:llm_runtime_config:v1",
                        )
                        if plain_llm:
                            cred_decrypted += 1
                except Exception as exc:
                    cred_ok = False
                    mismatches.append(f"运行时模型配置 rule_profiles.id={rid} 解密验真失败: {exc}")

        # 4. 快照清单与文件 SHA-256 一致性核对
        src_vers = _read_sqlite_rows(src_path, "dataset_versions")
        fq_dv = _fq_table("dataset_versions", is_pg=is_pg)
        dst_ver_rows = conn.execute(
            text(
                f"SELECT version_id, target_month, status, is_active, manifest_json, reconciliation_json "
                f"FROM {fq_dv} ORDER BY version_id ASC"
            )
        ).mappings().all()
        dst_ver_map = {str(r["version_id"]): dict(r) for r in dst_ver_rows}
        snaps_ok = True
        for sv in src_vers:
            vid = str(sv["version_id"])
            dv = dst_ver_map.get(vid)
            if dv is None:
                snaps_ok = False
                mismatches.append(f"目标库缺少快照版本: {vid}")
                continue
            if (
                str(sv.get("manifest_json") or "") != str(dv.get("manifest_json") or "")
                or str(sv.get("reconciliation_json") or "") != str(dv.get("reconciliation_json") or "")
                or bool(sv.get("is_active")) != bool(dv.get("is_active"))
            ):
                snaps_ok = False
                mismatches.append(f"快照 {vid} manifest_json / reconciliation_json / is_active 不一致")

        src_files = _read_sqlite_rows(src_path, "dataset_files")
        fq_df = _fq_table("dataset_files", is_pg=is_pg)
        dst_file_rows = conn.execute(
            text(f"SELECT version_id, report_key, sha256, row_count, parse_status FROM {fq_df}")
        ).mappings().all()
        dst_file_map = {(str(r["version_id"]), str(r["report_key"])): dict(r) for r in dst_file_rows}
        files_ok = True
        for sf in src_files:
            fk = (str(sf["version_id"]), str(sf["report_key"]))
            df = dst_file_map.get(fk)
            if df is None or str(sf["sha256"]) != str(df["sha256"]) or int(sf["row_count"]) != int(df["row_count"]):
                files_ok = False
                mismatches.append(f"快照文件 {fk[0]}/{fk[1]} SHA-256 或行数不一致")

    return MigrationParityReport(
        all_passed=len(mismatches) == 0,
        table_count_matches=table_count_matches,
        decimal_sum_checks=decimal_sum_checks,
        encrypted_credentials_checked=cred_checked,
        encrypted_credentials_matched=cred_ok,
        encrypted_credentials_decrypted=cred_decrypted,
        snapshots_checked=len(src_vers),
        snapshots_matched=snaps_ok,
        dataset_files_checked=len(src_files),
        dataset_files_matched=files_ok,
        mismatches=tuple(mismatches),
    )


def migrate_sqlite_to_postgres(
    sqlite_path: Path | str,
    target_url: str,
    *,
    truncate_target: bool = False,
    dry_run: bool = False,
    verify_only: bool = False,
    master_key: str | None = None,
    allow_sqlite_target_for_test: bool = False,
) -> MigrationReport:
    """原子、幂等将本地 SQLite 12 表迁移至 PostgreSQL 16 并执行全量验真。"""
    src_path = Path(sqlite_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"SQLite 源文件不存在: {src_path}")

    if not allow_sqlite_target_for_test and not is_postgres_url(target_url):
        raise ValueError("目标连接串必须为 PostgreSQL 16 DSN（postgresql+psycopg://...）")

    target_engine = create_db_engine(database_url=target_url)
    try:
        is_pg = is_postgres_engine(target_engine)
        masked = mask_database_url(target_url)

        if not dry_run:
            init_database(target_engine)

        stats: list[TableMigrationStat] = []

        if dry_run or verify_only:
            with target_engine.connect() as conn:
                for spec in _TABLE_SPECS:
                    table = spec["table"]
                    src_rows = _read_sqlite_rows(src_path, table)
                    dst_cnt = 0
                    if not dry_run:
                        dst_cnt = _count_target(conn, table, is_pg=is_pg)
                    stats.append(
                        TableMigrationStat(
                            table=table,
                            sqlite_rows=len(src_rows),
                            target_rows_before=dst_cnt,
                            target_rows_after=dst_cnt,
                            inserted=0,
                        )
                    )
            parity = (
                verify_migration_parity(src_path, target_engine, master_key=master_key)
                if verify_only
                else None
            )
            return MigrationReport(
                dry_run=dry_run,
                verify_only=verify_only,
                sqlite_path=str(src_path),
                masked_target_url=masked,
                target_dialect=target_engine.dialect.name,
                table_stats=tuple(stats),
                parity=parity,
            )

        # 单事务原子迁移全部 12 表 + 同步全部 12 张表 serial 序列
        with target_engine.begin() as conn:
            if truncate_target:
                if is_pg:
                    fq_list = ", ".join(f"retail.{t}" for t in ALL_12_TABLES)
                    conn.execute(text(f"TRUNCATE TABLE {fq_list} RESTART IDENTITY CASCADE"))
                else:
                    for t in reversed(ALL_12_TABLES):
                        conn.execute(text(f"DELETE FROM {t}"))

            for spec in _TABLE_SPECS:
                table = spec["table"]
                columns: Sequence[str] = spec["columns"]
                conflict: Sequence[str] = spec["conflict"]
                src_rows = _read_sqlite_rows(src_path, table)
                before = _count_target(conn, table, is_pg=is_pg)

                if src_rows:
                    transformed = [_transform_row(r, spec, is_pg=is_pg) for r in src_rows]
                    fq = _fq_table(table, is_pg=is_pg)
                    col_sql = ", ".join(columns)
                    val_sql = ", ".join(f":{c}" for c in columns)
                    conflict_sql = ", ".join(conflict)
                    stmt = text(
                        f"INSERT INTO {fq} ({col_sql}) VALUES ({val_sql}) "
                        f"ON CONFLICT ({conflict_sql}) DO NOTHING"
                    )
                    batch_size = 500
                    for idx in range(0, len(transformed), batch_size):
                        conn.execute(stmt, transformed[idx : idx + batch_size])

                after = _count_target(conn, table, is_pg=is_pg)
                if is_pg:
                    _sync_pg_sequence(conn, table)

                stats.append(
                    TableMigrationStat(
                        table=table,
                        sqlite_rows=len(src_rows),
                        target_rows_before=before,
                        target_rows_after=after,
                        inserted=max(0, after - before),
                    )
                )

        parity = verify_migration_parity(src_path, target_engine, master_key=master_key)
        return MigrationReport(
            dry_run=False,
            verify_only=False,
            sqlite_path=str(src_path),
            masked_target_url=masked,
            target_dialect=target_engine.dialect.name,
            table_stats=tuple(stats),
            parity=parity,
        )
    finally:
        target_engine.dispose()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RetailInsight-Agent SQLite → PostgreSQL 16 幂等原子迁移与 12 表验真工具"
    )
    parser.add_argument(
        "--sqlite-path",
        default=os.environ.get("SQLITE_DB_PATH", "data/retailinsight.db"),
        help="源 SQLite 数据库文件路径（默认取 SQLITE_DB_PATH 或 data/retailinsight.db）",
    )
    parser.add_argument(
        "--pg-url",
        default=os.environ.get("DATABASE_URL", ""),
        help="目标 PostgreSQL 16 连接串（postgresql+psycopg://...，默认取 DATABASE_URL）",
    )
    parser.add_argument(
        "--truncate-target",
        action="store_true",
        help="迁移前清空目标库 12 张表并重置序列（危险操作，仅限首次全量迁移或测试重建）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅统计 SQLite 各表行数，不写目标库",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="跳过写入，仅执行 12 表行数/Decimal/凭证/快照全量一致性验真",
    )
    parser.add_argument(
        "--master-key",
        default=os.environ.get("VAULT_MASTER_KEY", ""),
        help="可选：提供 VAULT_MASTER_KEY 对迁移后的加密凭证执行解密冒烟校验",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="以 JSON 格式输出迁移与验真报告",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if not args.pg_url:
        print("[ERROR] 必须通过 --pg-url 或环境变量 DATABASE_URL 指定目标 PostgreSQL 16 连接串", file=sys.stderr)
        return 2

    report = migrate_sqlite_to_postgres(
        sqlite_path=args.sqlite_path,
        target_url=args.pg_url,
        truncate_target=args.truncate_target,
        dry_run=args.dry_run,
        verify_only=args.verify_only,
        master_key=args.master_key or None,
    )

    if args.as_json:
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    else:
        print(f"=== RetailInsight-Agent SQLite → PostgreSQL 16 迁移报告 ===")
        print(f"源库: {report.sqlite_path}")
        print(f"目标: {report.masked_target_url} ({report.target_dialect})")
        print(f"模式: dry_run={report.dry_run}, verify_only={report.verify_only}")
        print("-" * 72)
        print(f"{'表名':<26} {'SQLite行数':>10} {'迁移前':>10} {'迁移后':>10} {'新增':>10}")
        for st in report.table_stats:
            print(f"{st.table:<26} {st.sqlite_rows:>10} {st.target_rows_before:>10} {st.target_rows_after:>10} {st.inserted:>10}")
        if report.parity is not None:
            print("-" * 72)
            print(f"12 表验真结果: {'PASS（完全一致）' if report.parity.all_passed else 'FAIL（存在差异）'}")
            print(
                f"加密凭证核对: {report.parity.encrypted_credentials_checked} 项"
                f"（一致={report.parity.encrypted_credentials_matched}，解密验证={report.parity.encrypted_credentials_decrypted}）"
            )
            print(
                f"快照清单核对: {report.parity.snapshots_checked} 个版本（一致={report.parity.snapshots_matched}），"
                f"{report.parity.dataset_files_checked} 份文件（一致={report.parity.dataset_files_matched}）"
            )
            if report.parity.mismatches:
                for item in report.parity.mismatches:
                    print(f"  [MISMATCH] {item}")

    if report.parity is not None and not report.parity.all_passed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
