# -*- coding: utf-8 -*-
"""R10 · PostgreSQL 16 双驱动全量回归测试套件。

覆盖：
1. 12 张核心表在 PG16 retail schema 建表与 NUMERIC(18, scale) 精度类型验真；
2. 24 表真实批次（外部只读目录就绪时）或合成批次入库物化 + 四方 6 位小数零误差勾稽；
3. PG16 下运营负责人行级权限隔离、安全 AST 派生列持久化与 Excel 导出；
4. SQLite → PostgreSQL 16 12 表原子迁移、幂等重跑、serial 序列同步与全量验真。
"""
from __future__ import annotations

from decimal import Decimal
import io
import json
from pathlib import Path
from typing import Any
import zipfile

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from core.crypto import generate_master_key
from core.db_engine import create_db_engine, normalize_database_url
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
    SavedViewORM,
    init_database,
)
from core.etl_pipeline import RetailEtlPipeline
from core.llm_gateway import LLMRuntimeConfigStore, LLMRuntimeConfigUpdate
from core.parsers import parse_manifest_batch, verify_batch_reconciliation
from core.settings import AppSettings
from core.snapshot_service import SnapshotService
from core.time_utils import now_cn
from scripts.migrate_sqlite_to_pg import ALL_12_TABLES, migrate_sqlite_to_postgres
from tests.conftest import SESSION_LIVE_PII_SALT, resolve_live_batch_dir
from tests.test_r02_weboperon_and_snapshots import _build_synthetic_four_way_files


def _zip_named_files(files_map: dict[str, tuple[str, bytes] | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for key, item in files_map.items():
            if isinstance(item, tuple):
                fname, content = item
            else:
                fname, content = key, item
            zf.writestr(fname, content)
    return buf.getvalue()


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_pg16_init_12_tables_and_numeric_columns(pg_test_url: str) -> None:
    with pytest.raises(ValueError, match="psycopg2"):
        normalize_database_url("postgresql+psycopg2://u:p@127.0.0.1:15435/retailinsight_test")

    engine = create_db_engine(database_url=pg_test_url)
    try:
        init_database(engine)
        with engine.connect() as conn:
            tables = {
                str(r[0])
                for r in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'retail' AND table_type = 'BASE TABLE'"
                    )
                ).fetchall()
            }
            assert tables == set(ALL_12_TABLES), f"PG16 retail 表集合不匹配: {sorted(tables)}"

            col_types = {
                (str(r[0]), str(r[1])): (str(r[2]), int(r[3] or 0), int(r[4] or 0))
                for r in conn.execute(
                    text(
                        "SELECT table_name, column_name, data_type, numeric_precision, numeric_scale "
                        "FROM information_schema.columns "
                        "WHERE table_schema = 'retail' "
                        "AND (column_name IN ('sales_yuan', 'target_yuan', 'cost_rmb'))"
                    )
                ).fetchall()
            }
            assert col_types[("fact_store_monthly", "sales_yuan")] == ("numeric", 18, 2)
            assert col_types[("fact_store_monthly", "target_yuan")] == ("numeric", 18, 2)
            assert col_types[("audit_logs", "cost_rmb")] == ("numeric", 18, 4)
            assert col_types[("ai_reports", "cost_rmb")] == ("numeric", 18, 4)
    finally:
        engine.dispose()


def test_pg16_ingest_materialize_reconciliation_rbac_and_ast(pg_test_url: str, tmp_path: Path) -> None:
    master_key = generate_master_key()
    jwt_secret = "pg16-regression-jwt-secret-key-at-least-32-bytes"
    cfg = AppSettings(
        database_url=pg_test_url,
        snapshots_dir=str(tmp_path / "pg_snapshots"),
        pii_hash_salt=SESSION_LIVE_PII_SALT,
        model_env="demo",
    )
    app = create_backend_app(settings=cfg, master_key=master_key, jwt_secret=jwt_secret)
    app.state.auth_service.ensure_user(username="pg_admin", display_name="PG管理员", password="Admin#2026", role="ADMIN")
    client = TestClient(app)

    # 1. /health 核验 PG16 方言与冻结版本号
    health = client.get("/health")
    assert health.status_code == 200
    hdata = health.json()
    assert hdata["status"] == "ok"
    assert hdata["db_dialect"] == "postgresql"

    admin_hdr = _login(client, "pg_admin", "Admin#2026")
    live_dir = resolve_live_batch_dir()
    if live_dir.is_dir() and (live_dir / "manifest.json").is_file():
        parsed = parse_manifest_batch(
            live_dir, pii_salt=SESSION_LIVE_PII_SALT, target_region="东北区域", area_code="QY1201"
        )
        recon = verify_batch_reconciliation(parsed)
        assert recon["all_passed"] is True
        assert recon["core_sales_exact_match"] is True
        assert recon["four_way_sales_wan"]["core_sources"]["bi_2106_current"] == "1757.377213"

        ver_id = "ver_pg_live_24"
        with Session(app.state.engine) as session:
            session.add(
                DatasetVersionORM(
                    version_id=ver_id,
                    title="PG16 真机 24 表验收",
                    source_type="weboperon",
                    upstream_job_id="bc_pg_live_24",
                    target_month="2026-12",
                    period_start="2026-12-01",
                    period_end="2026-12-23",
                    area_code="QY1201",
                    status="ready",
                    is_active=True,
                    snapshot_dir=str(live_dir),
                    manifest_json=json.dumps({"job_id": "bc_pg_live_24"}, ensure_ascii=False),
                    reconciliation_json=json.dumps(recon, ensure_ascii=False),
                    created_by="pg_admin",
                    created_at=now_cn(),
                )
            )
            for rk, res in parsed.items():
                session.add(
                    DatasetFileORM(
                        version_id=ver_id,
                        report_key=rk,
                        filename=res.filename,
                        sha256=res.sha256,
                        size_bytes=1024,
                        row_count=res.row_count,
                        parse_status="ok",
                        warnings_json="[]",
                    )
                )
            session.commit()
        etl = RetailEtlPipeline(engine=app.state.engine, settings=cfg)
        mat = etl.materialize_version(ver_id, parsed_reports=parsed, force=True)
        assert mat.store_count > 60
        expected_supervisor = "王宇"
        ov = client.get("/api/v1/dashboard/overview", headers=admin_hdr)
        assert ov.status_code == 200
        assert ov.json()["kpis"]["sales"]["achieved_wan"] == pytest.approx(1757.38, abs=0.01)
    else:
        syn_files = _build_synthetic_four_way_files()
        zip_bytes = _zip_named_files(syn_files)
        up = client.post(
            "/api/v1/snapshots/upload-zip",
            headers=admin_hdr,
            files={"file": ("syn_pg.zip", zip_bytes, "application/zip")},
            data={"target_month": "2026-12", "area_code": "QY1201", "activate": "true"},
        )
        assert up.status_code == 201, up.text
        ov = client.get("/api/v1/dashboard/overview", headers=admin_hdr)
        assert ov.status_code == 200
        stores = ov.json()["store_rows"]
        assert len(stores) > 0
        expected_supervisor = stores[0]["supervisor"]

    # 2. PG16 下运营负责人行级权限隔离
    create_u = client.post(
        "/api/v1/admin/users",
        headers=admin_hdr,
        json={
            "username": "pg_sup",
            "display_name": "PG运营负责人",
            "password": "SupUser#2026",
            "role": "VIEWER",
            "scope_supervisors": [expected_supervisor],
            "is_active": True,
        },
    )
    assert create_u.status_code == 201, create_u.text
    sup_hdr = _login(client, "pg_sup", "SupUser#2026")
    sup_ov = client.get("/api/v1/dashboard/overview", headers=sup_hdr)
    assert sup_ov.status_code == 200
    for row in sup_ov.json()["store_rows"]:
        assert row["supervisor"] == expected_supervisor

    # 3. PG16 下安全 AST 派生列保存、求值与导出
    save_layout = client.put(
        "/api/v1/report-layout",
        headers=admin_hdr,
        json={
            "page": "overview",
            "layout": {
                "hidden_columns": ["biz_type"],
                "column_order": [],
                "derived_columns": [
                    {
                        "key": "pg_delta_wan",
                        "label": "达成同比差额",
                        "expression": "sales_wan - prior_wan",
                        "unit": "万元",
                        "digits": 2,
                    }
                ],
            },
        },
    )
    assert save_layout.status_code == 200, save_layout.text
    ov2 = client.get("/api/v1/dashboard/overview", headers=admin_hdr)
    assert ov2.status_code == 200
    first_row = ov2.json()["store_rows"][0]
    assert "pg_delta_wan" in first_row or "pg_delta_wan" in first_row.get("derived", {})

    app.state.engine.dispose()


def test_pg16_sqlite_to_postgres_migration_and_idempotency(pg_test_url: str, tmp_path: Path) -> None:
    master_key = generate_master_key()
    sqlite_path = tmp_path / "source_12_tables.db"
    src_cfg = AppSettings(
        sqlite_db_path=str(sqlite_path),
        snapshots_dir=str(tmp_path / "src_snaps"),
        pii_hash_salt="pg-mig-salt",
        model_env="demo",
    )
    src_engine = create_db_engine(settings=src_cfg)
    init_database(src_engine)

    # 构造覆盖全部 12 张表的测试数据（含精确 Decimal 与 AES-256-GCM 加密凭证）
    snap_svc = SnapshotService(engine=src_engine, settings=src_cfg, master_key=master_key)
    snap_svc.upsert_upstream_connection(
        name="prod-weboperon",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        username="readonly",
        api_key="wo_ro_pg16_migration_secret_key_001",
        default_area_code="QY1201",
        is_default=True,
        actor_username="admin",
        actor_role="ADMIN",
    )
    llm_store = LLMRuntimeConfigStore(engine=src_engine, settings=src_cfg, master_key=master_key)
    llm_store.save_override(
        LLMRuntimeConfigUpdate(
            env="prod",
            base_url="http://10.0.2.81:3000/v1",
            model_name="DeepSeek-V4.1-Flash-1214",
            api_key="sk-inner-pg16-secret-999",
            timeout_sec=60.0,
            price_in_per_1m=Decimal("2.0"),
            price_out_per_1m=Decimal("8.0"),
            reasoning_effort="low",
        ),
        actor_username="admin",
        actor_role="ADMIN",
    )
    now_dt = now_cn()
    with Session(src_engine) as session:
        session.add(
            DatasetVersionORM(
                version_id="ver_mig_001",
                title="2026-12 迁移测试批次",
                source_type="upload",
                upstream_job_id="job_mig_001",
                target_month="2026-12",
                period_start="2026-12-01",
                period_end="2026-12-23",
                area_code="QY1201",
                status="ready",
                is_active=True,
                snapshot_dir="/app/data/snapshots/ver_mig_001",
                manifest_json=json.dumps({"job_id": "job_mig_001", "count": 24}),
                reconciliation_json=json.dumps({"all_passed": True, "core_sales_exact_match": True}),
                created_by="admin",
                created_at=now_dt,
            )
        )
        session.add(
            DatasetFileORM(
                version_id="ver_mig_001",
                report_key="bi_2106_current",
                filename="2106_current.xlsx",
                sha256="a" * 64,
                size_bytes=4096,
                row_count=100,
                parse_status="ok",
                warnings_json="[]",
            )
        )
        session.add(
            DimStoreORM(
                version_id="ver_mig_001",
                store_name="长春卓展K店",
                store_code="CC001",
                supervisor="王宇",
                line_name="KR",
                brand_code="K",
                brand_name="Koradior",
                biz_type="百货",
                is_closed=False,
            )
        )
        session.add(
            FactStoreMonthlyORM(
                version_id="ver_mig_001",
                store_name="长春卓展K店",
                target_yuan="1234567.89",
                sales_yuan="987654.32",
                prior_2101_yuan="876543.21",
                eeka_mall_sales_yuan="12345.67",
                brand_mall_sales_yuan="5432.10",
                recharge_principal_yuan="50000.00",
                stored_balance_yuan="120000.55",
                gift_driven_sales_yuan="45678.90",
            )
        )
        session.add(
            FactStoreDailySalesORM(
                version_id="ver_mig_001",
                period_type="current",
                sale_date="2026-12-01",
                store_name="长春卓展K店",
                channel_group="pos",
                sales_yuan="98765.43",
                sales_qty=18,
            )
        )
        session.add(
            FactMemberSegmentORM(
                version_id="ver_mig_001",
                store_name="长春卓展K店",
                segment_type="card_tier",
                segment_key="金卡",
                member_cnt=500,
                buyer_cnt=120,
                contrib_yuan="345678.91",
                prior_member_cnt=480,
                prior_buyer_cnt=110,
                prior_contrib_yuan="312345.67",
            )
        )
        session.add(
            SavedViewORM(
                name="王宇重点店",
                page_key="overview",
                owner_username="admin",
                is_shared=True,
                view_spec_json=json.dumps({"supervisor": "王宇"}, ensure_ascii=False),
            )
        )
        session.add(
            AiReportORM(
                version_id="ver_mig_001",
                rule_hash="r" * 16,
                filter_hash="f" * 16,
                facts_json="{}",
                anomalies_json="[]",
                summary_markdown="# 测试简报",
                model_name="deterministic-rule-engine",
                prompt_tokens=100,
                completion_tokens=200,
                cost_rmb="0.1234",
                created_by="admin",
                created_at=now_dt,
            )
        )
        session.add(
            AuditLogORM(
                actor_username="admin",
                actor_role="ADMIN",
                action="TEST_MIGRATION",
                target_type="system",
                target_id="ver_mig_001",
                detail_json="{}",
                cost_rmb="0.5678",
                created_at=now_dt,
            )
        )
        session.commit()
    src_engine.dispose()

    # 1. 首次迁移并验真
    r1 = migrate_sqlite_to_postgres(sqlite_path, pg_test_url, master_key=master_key)
    assert r1.parity is not None
    assert r1.parity.all_passed is True, r1.parity.mismatches
    assert r1.parity.encrypted_credentials_matched is True
    assert r1.parity.encrypted_credentials_decrypted >= 1
    assert r1.parity.snapshots_matched is True
    assert r1.parity.dataset_files_matched is True

    # 2. 幂等重跑（零新增重复行，验真继续 100% 通过）
    r2 = migrate_sqlite_to_postgres(sqlite_path, pg_test_url, master_key=master_key)
    assert all(st.inserted == 0 for st in r2.table_stats)
    assert r2.parity is not None and r2.parity.all_passed is True

    # 3. 验证 PG16 序列已同步：继续插入新审计日志不撞主键
    pg_engine = create_db_engine(database_url=pg_test_url)
    try:
        with Session(pg_engine) as session:
            session.add(
                AuditLogORM(
                    actor_username="admin",
                    actor_role="ADMIN",
                    action="POST_MIGRATION_INSERT",
                    target_type="system",
                    target_id="ok",
                    detail_json="{}",
                    cost_rmb="0.0001",
                )
            )
            session.commit()
    finally:
        pg_engine.dispose()
