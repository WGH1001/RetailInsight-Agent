# -*- coding: utf-8 -*-
"""R10.6 · 数据管理体验升级专项回归测试。

覆盖清单：
1. `GET /api/v1/upstream/available-months`：过滤非完整终态批次、按 (target_month, area_code) 去重取最新 1 份、
   准确判定 `new` / `upgradable` / `synced` 与 `ADMIN`/`ANALYST` RBAC（`VIEWER` 403）
2. 同 `upstream_job_id` 从 24 表原地补采升至 25 表时彻底清理旧版（7 张库表 + 磁盘目录）且不留重复快照：
   - 历史非激活月 `activate=False` 升级 -> 清理旧 24 表、保留原当前激活版本不变
   - 当前激活版自身 `activate=False` 原地升至 25 表 -> 清理旧 24 表并无缝继承激活态
   - 全新历史月 `activate=False` 入库物化 -> 保留原当前激活版本不变
3. 前端静态契约核验：快照年份筛选、多维排序（激活置顶）、批量同步历史月弹窗（禁点遮罩）与 24/25 动态表数文案对齐、冻结版本号不变
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from backend.version import APP_VERSION
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import (
    AiReportORM,
    DatasetFileORM,
    DatasetVersionORM,
    DimStoreORM,
    FactMemberSegmentORM,
    FactStoreDailySalesORM,
    FactStoreMonthlyORM,
    init_database,
)
from core.parsers.bi_assets import parse_bi_4409
from core.report_catalog import CORE_REPORT_CATALOG, REPORT_CATALOG
from core.settings import AppSettings
from core.time_utils import CN_TZ
from tests.test_r10_2_incomplete_sync_guard import (
    _build_manifest_and_zip,
    _login_hdr,
    _make_24_mock_files,
    _make_mock_parse_report_fn,
)
from tests.test_r10_5_ytd_assets_and_coupon_4409 import _make_sample_4409_xlsx_bytes

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _seed_local_version(
    engine,
    snapshots_root: Path,
    *,
    version_id: str,
    target_month: str,
    area_code: str,
    upstream_job_id: str,
    include_4409: bool,
    is_active: bool,
    created_at_cn: datetime,
) -> Path:
    ver_dir = snapshots_root / version_id
    raw_dir = ver_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    catalog_slice = list(REPORT_CATALOG) if include_4409 else list(CORE_REPORT_CATALOG)

    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=version_id,
                title=f"{target_month} 快照",
                source_type="weboperon",
                upstream_job_id=upstream_job_id,
                target_month=target_month,
                period_start=f"{target_month}-01",
                period_end=f"{target_month}-28",
                area_code=area_code,
                status="ready",
                is_active=is_active,
                snapshot_dir=str(raw_dir),
                manifest_json="{}",
                reconciliation_json='{"all_passed": true}',
                created_by="tester",
                created_at=created_at_cn,
            )
        )
        for idx, item in enumerate(catalog_slice, start=1):
            fname = f"{idx:02d}_{item.report_key}{item.file_ext}"
            (raw_dir / fname).write_bytes(b"placeholder")
            session.add(
                DatasetFileORM(
                    version_id=version_id,
                    report_key=item.report_key,
                    filename=fname,
                    sha256=f"{idx:064x}",
                    size_bytes=11,
                    row_count=5,
                    parse_status="ok",
                    warnings_json="[]",
                )
            )
        session.add(
            DimStoreORM(
                version_id=version_id,
                store_name="沈阳测试A店K",
                store_code="SA01",
                supervisor="王宇",
                line_name="KR",
                brand_code="K",
                brand_name="K",
                biz_type="百货",
            )
        )
        session.add(
            FactStoreMonthlyORM(
                version_id=version_id,
                store_name="沈阳测试A店K",
                target_yuan="1000000.00",
                sales_yuan="800000.00",
            )
        )
        session.commit()
    return ver_dir


def test_upstream_available_months_dedup_states_and_rbac(tmp_path: Path) -> None:
    """校验 /api/v1/upstream/available-months 筛选完整终态批次、按月去重、new/upgradable/synced 状态判定与 RBAC。"""
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "avail.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    # 预置本地快照：
    # - 2026-12: 与上游最新 job_dec_25 一致且已有 25 表 -> synced
    # - 2026-11: 同 job_nov_upg 但本地仅 24 表，上游已升至 25 表 -> upgradable
    # - 2026-10: 本地为旧批次 job_oct_old (24表)，上游已有新批次 job_oct_new (24表) -> upgradable
    # - 2026-09: 本地无该月 -> new
    _seed_local_version(
        engine,
        snaps_root,
        version_id="ver_dec_25",
        target_month="2026-12",
        area_code="QY1201",
        upstream_job_id="job_dec_25",
        include_4409=True,
        is_active=True,
        created_at_cn=datetime(2026, 12, 29, 10, 0, tzinfo=CN_TZ),
    )
    _seed_local_version(
        engine,
        snaps_root,
        version_id="ver_nov_24",
        target_month="2026-11",
        area_code="QY1201",
        upstream_job_id="job_nov_upg",
        include_4409=False,
        is_active=False,
        created_at_cn=datetime(2026, 11, 30, 10, 0, tzinfo=CN_TZ),
    )
    _seed_local_version(
        engine,
        snaps_root,
        version_id="ver_oct_old",
        target_month="2026-10",
        area_code="QY1201",
        upstream_job_id="job_oct_old",
        include_4409=False,
        is_active=False,
        created_at_cn=datetime(2026, 10, 31, 10, 0, tzinfo=CN_TZ),
    )

    upstream_jobs = [
        # 未完成 / 残缺 / 空总数批次（全部应过滤）
        {"job_id": "job_running", "target_month": "2026-12", "area_code": "QY1201", "status": "running", "total": 25, "success": 12, "created_at": "2026-12-30T09:00:00+08:00"},
        {"job_id": "job_partial", "target_month": "2026-08", "area_code": "QY1201", "status": "partial_failed", "total": 25, "success": 24, "created_at": "2026-08-31T18:00:00+08:00"},
        {"job_id": "job_mismatch", "target_month": "2026-07", "area_code": "QY1201", "status": "completed", "total": 25, "success": 24, "created_at": "2026-07-31T18:00:00+08:00"},
        {"job_id": "job_zero", "target_month": "2026-06", "area_code": "QY1201", "status": "completed", "total": 0, "success": 0, "created_at": "2026-06-30T18:00:00+08:00"},
        # 2026-12 同一月两份完成批次 -> 去重应取较新的 job_dec_25
        {"job_id": "job_dec_older", "target_month": "2026-12", "area_code": "QY1201", "status": "completed", "total": 24, "success": 24, "finished_at": "2026-12-25T10:00:00+08:00"},
        {"job_id": "job_dec_25", "target_month": "2026-12", "area_code": "QY1201", "status": "completed", "summary": {"total": 25, "success": 25}, "finished_at": "2026-12-29T10:00:00+08:00"},
        # 2026-11 同 job_id 原地补采升到 25 表
        {"job_id": "job_nov_upg", "target_month": "2026-11", "area_code": "QY1201", "status": "completed", "total": 25, "success": 25, "finished_at": "2026-12-29T11:00:00+08:00"},
        # 2026-10 出现更新批次
        {"job_id": "job_oct_new", "target_month": "2026-10", "area_code": "QY1201", "status": "completed", "total": 24, "success": 24, "finished_at": "2026-12-29T12:00:00+08:00"},
        # 2026-09 本地尚无
        {"job_id": "job_sep_new", "target_month": "2026-09", "area_code": "QY1201", "status": "completed", "total": 25, "success": 25, "finished_at": "2026-12-29T13:00:00+08:00"},
    ]

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/bulk-collect/jobs":
            assert req.url.params.get("limit") == "100"
            return httpx.Response(200, json={"jobs": upstream_jobs})
        return httpx.Response(404)

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r106-avail-jwt-secret-key-at-least-32b!!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    app.state.auth_service.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")
    app.state.auth_service.ensure_user(username="viewer", display_name="只读", password="ViewerPass#2026", role="VIEWER")
    app.state.snapshot_service.upsert_upstream_connection(
        name="wo-103",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        api_key="wo_ro_r106_key",
        default_area_code="QY1201",
        is_default=True,
    )

    tc = TestClient(app)
    h_admin = _login_hdr(tc, "admin", "AdminPass#2026")
    h_analyst = _login_hdr(tc, "analyst", "AnalystPass#2026")
    h_viewer = _login_hdr(tc, "viewer", "ViewerPass#2026")

    # RBAC: VIEWER 403；ANALYST / ADMIN 200
    assert tc.get("/api/v1/upstream/available-months", headers=h_viewer).status_code == 403
    r_ana = tc.get("/api/v1/upstream/available-months", headers=h_analyst)
    assert r_ana.status_code == 200
    r_adm = tc.get("/api/v1/upstream/available-months", headers=h_admin)
    assert r_adm.status_code == 200

    body = r_adm.json()
    assert body["connection_name"] == "wo-103"
    months = body["months"]
    assert [m["target_month"] for m in months] == ["2026-12", "2026-11", "2026-10", "2026-09"]

    by_m = {m["target_month"]: m for m in months}
    assert by_m["2026-12"]["job_id"] == "job_dec_25"
    assert by_m["2026-12"]["upstream_report_count"] == 25
    assert by_m["2026-12"]["sync_state"] == "synced"
    assert by_m["2026-12"]["local_has_4409"] is True
    assert by_m["2026-12"]["local_is_active"] is True

    assert by_m["2026-11"]["job_id"] == "job_nov_upg"
    assert by_m["2026-11"]["upstream_report_count"] == 25
    assert by_m["2026-11"]["local_parsed_ok_count"] == 24
    assert by_m["2026-11"]["local_has_4409"] is False
    assert by_m["2026-11"]["sync_state"] == "upgradable"

    assert by_m["2026-10"]["job_id"] == "job_oct_new"
    assert by_m["2026-10"]["sync_state"] == "upgradable"

    assert by_m["2026-09"]["job_id"] == "job_sep_new"
    assert by_m["2026-09"]["sync_state"] == "new"
    assert by_m["2026-09"]["local_version_id"] is None

    engine.dispose()


def test_same_job_upgrade_24_to_25_cleans_old_version_and_preserves_or_inherits_active(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验同 job_id 从 24 表升至 25 表自动清理旧版（含 7 表与磁盘）、历史月 activate=False 不切激活版、激活版原地升表无缝继承激活态。"""
    base_fake = _make_mock_parse_report_fn()

    def _fake_parse(report_key: str, file_path: Path | str, **kwargs: Any):
        if report_key == "bi_4409_current":
            return parse_bi_4409(Path(file_path), target_region=kwargs.get("target_region", "东北区域"))
        return base_fake(report_key, file_path, **kwargs)

    monkeypatch.setattr("core.snapshot_service.parse_report_file", _fake_parse)
    monkeypatch.setattr("core.etl_pipeline.parse_report_file", _fake_parse)

    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "upg.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    # 1. 预置：2026-12（job_dec, 24表, 当前激活版）+ 2026-03（job_mar, 24表, 非激活历史月）
    dir_dec_old = _seed_local_version(
        engine,
        snaps_root,
        version_id="ver_dec_old_24",
        target_month="2026-12",
        area_code="QY1201",
        upstream_job_id="job_dec",
        include_4409=False,
        is_active=True,
        created_at_cn=datetime(2026, 12, 28, 10, 0, tzinfo=CN_TZ),
    )
    dir_mar_old = _seed_local_version(
        engine,
        snaps_root,
        version_id="ver_mar_old_24",
        target_month="2026-03",
        area_code="QY1201",
        upstream_job_id="job_mar",
        include_4409=False,
        is_active=False,
        created_at_cn=datetime(2026, 3, 31, 10, 0, tzinfo=CN_TZ),
    )
    # 给旧版挂一条 AiReportORM 验证替换清理零孤儿
    with Session(engine) as session:
        session.add(
            AiReportORM(
                version_id="ver_mar_old_24",
                rule_hash="rh",
                filter_hash="fh",
                summary_markdown="# old",
                anomalies_json="[]",
                facts_json="{}",
                created_by="admin",
            )
        )
        session.commit()

    # 构造上游 3 个 25 表批次：job_mar (升级)、job_jan (全新历史月)、job_dec (激活版原地升级)
    batches: dict[str, tuple[dict[str, Any], bytes]] = {}
    for jid, mth, salt in (
        ("job_mar", "2026-03", "mar25"),
        ("job_jan", "2026-01", "jan25"),
        ("job_dec", "2026-12", "dec25"),
    ):
        files_25 = _make_24_mock_files(salt)
        files_25["bi_4409_current"] = ("25_4409.xlsx", _make_sample_4409_xlsx_bytes())
        m, z = _build_manifest_and_zip(job_id=jid, files_map=files_25)
        m["target_month"] = mth
        batches[jid] = (m, z)

    def _handler(req: httpx.Request) -> httpx.Response:
        parts = req.url.path.strip("/").split("/")
        if len(parts) == 5 and parts[:3] == ["api", "v1", "bulk-collect"] and parts[3] == "jobs":
            pass
        for jid, (m, z) in batches.items():
            if req.url.path == f"/api/v1/bulk-collect/jobs/{jid}/manifest":
                return httpx.Response(200, json=m)
            if req.url.path == f"/api/v1/bulk-collect/jobs/{jid}/archive.zip":
                return httpx.Response(200, content=z, headers={"content-type": "application/zip"})
        return httpx.Response(404)

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r106-upg-jwt-secret-key-at-least-32b!!!!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    app.state.snapshot_service.upsert_upstream_connection(
        name="wo-103",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        api_key="wo_ro_upg_key",
        default_area_code="QY1201",
        is_default=True,
    )
    tc = TestClient(app)
    h_admin = _login_hdr(tc, "admin", "AdminPass#2026")

    # 场景 A: 历史月 job_mar 原地从 24 表升至 25 表，activate=False -> 清理旧 ver_mar_old_24，当前激活版仍为 ver_dec_old_24！
    r_mar = tc.post(
        "/api/v1/snapshots/sync",
        json={"job_id": "job_mar", "target_month": "2026-03", "area_code": "QY1201", "activate": False},
        headers=h_admin,
    )
    assert r_mar.status_code == 201, r_mar.text
    v_mar_new = r_mar.json()["version"]
    assert v_mar_new["parsed_ok_count"] == 25
    assert v_mar_new["is_active"] is False
    assert not dir_mar_old.exists(), "旧 24 表磁盘目录必须被彻底删除"
    with Session(engine) as session:
        for orm_cls in (
            DatasetVersionORM,
            DatasetFileORM,
            DimStoreORM,
            FactStoreMonthlyORM,
            FactStoreDailySalesORM,
            FactMemberSegmentORM,
            AiReportORM,
        ):
            assert (
                int(
                    session.execute(
                        select(func.count()).select_from(orm_cls).where(orm_cls.version_id == "ver_mar_old_24")
                    ).scalar_one()
                    or 0
                )
                == 0
            )
        # 当前激活版仍为 ver_dec_old_24
        active_vids = session.execute(
            select(DatasetVersionORM.version_id).where(DatasetVersionORM.is_active.is_(True))
        ).scalars().all()
        assert active_vids == ["ver_dec_old_24"]

    # 场景 B: 全新历史月 job_jan 以 activate=False 入库物化 -> 保持 ver_dec_old_24 激活不变
    r_jan = tc.post(
        "/api/v1/snapshots/sync",
        json={"job_id": "job_jan", "target_month": "2026-01", "area_code": "QY1201", "activate": False},
        headers=h_admin,
    )
    assert r_jan.status_code == 201, r_jan.text
    v_jan = r_jan.json()["version"]
    assert v_jan["parsed_ok_count"] == 25
    assert v_jan["is_active"] is False
    with Session(engine) as session:
        active_vids = session.execute(
            select(DatasetVersionORM.version_id).where(DatasetVersionORM.is_active.is_(True))
        ).scalars().all()
        assert active_vids == ["ver_dec_old_24"]

    # 场景 C: 当前激活版自身 job_dec 原地从 24 表升至 25 表（即便 activate=False）-> 清理旧版并无缝继承激活态！
    r_dec = tc.post(
        "/api/v1/snapshots/sync",
        json={"job_id": "job_dec", "target_month": "2026-12", "area_code": "QY1201", "activate": False},
        headers=h_admin,
    )
    assert r_dec.status_code == 201, r_dec.text
    v_dec_new = r_dec.json()["version"]
    assert v_dec_new["parsed_ok_count"] == 25
    assert v_dec_new["is_active"] is True
    assert not dir_dec_old.exists(), "被原地升级替代的旧 24 表激活版磁盘目录必须被清理"
    with Session(engine) as session:
        all_vids = session.execute(select(DatasetVersionORM.version_id)).scalars().all()
        assert "ver_dec_old_24" not in all_vids
        assert len(all_vids) == 3  # dec_25 + mar_25 + jan_25，零重复快照
        active_vids = session.execute(
            select(DatasetVersionORM.version_id).where(DatasetVersionORM.is_active.is_(True))
        ).scalars().all()
        assert active_vids == [v_dec_new["version_id"]]

    engine.dispose()


def test_r10_6_frontend_static_contracts_and_version_frozen() -> None:
    """静态核验数据管理页年份筛选/多维排序/激活置顶、批量同步历史月弹窗（禁点遮罩）及动态 24/25 表文案对齐。"""
    assert APP_VERSION == "1.0.4"
    pkg = json.loads((_REPO_ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "1.0.4"

    dc_vue = (_REPO_ROOT / "frontend/src/views/DataCenterView.vue").read_text(encoding="utf-8")
    # 1. 快照年份筛选、多维排序与激活置顶
    assert "snapshotYearFilter" in dc_vue
    assert "availableSnapshotYears" in dc_vue
    assert "snapshotSortMode" in dc_vue
    assert "displayedSnapshots" in dc_vue
    assert "全部年份" in dc_vue
    assert "月份倒序（激活置顶）" in dc_vue
    assert "入库时间倒序（激活置顶）" in dc_vue
    assert "月份正序（激活置顶）" in dc_vue

    # 2. 批量同步历史月弹窗（禁点外部遮罩误关）
    assert "批量同步历史月" in dc_vue
    assert '<div v-if="batchModalOpen" class="modal-mask">' in dc_vue
    assert "保持当前激活版本不变（仅入库历史月）" in dc_vue
    assert "全选待拉取 / 可升级" in dc_vue
    assert "handleOpenBatchSyncModal" in dc_vue
    assert "handleStartBatchSync" in dc_vue

    # 3. 24/25 动态表数文案对齐（消除 25/24 硬编码错位）
    assert "expectedTotalForVersion" in dc_vue
    assert "/ 24 成功" not in dc_vue
    assert "inspectedStats.piiCount }} / 24" not in dc_vue
    assert "reconcileDetail.version.parsed_ok_count }} / 24" not in dc_vue

    api_ts = (_REPO_ROOT / "frontend/src/api.ts").read_text(encoding="utf-8")
    assert "listUpstreamAvailableMonths" in api_ts
    assert "/api/v1/upstream/available-months" in api_ts
    assert "job_id?: string | null" in api_ts
