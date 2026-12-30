# -*- coding: utf-8 -*-
"""快照保留策略（「按月留锚点 + 当月滚动窗口 + 残缺超期」自动与手动 dry_run 预览清理）专项测试。"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import stat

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
    AuditLogORM,
    DatasetFileORM,
    DatasetVersionORM,
    DimStoreORM,
    FactMemberSegmentORM,
    FactStoreDailySalesORM,
    FactStoreMonthlyORM,
    init_database,
)
from core.report_catalog import CORE_REPORT_CATALOG, EXPECTED_REPORT_COUNT
from core.settings import AppSettings
from core.snapshot_service import _set_readonly
from core.time_utils import CN_TZ
from tests.test_r10_2_incomplete_sync_guard import (
    _build_manifest_and_zip,
    _login_hdr,
    _make_24_mock_files,
    _make_mock_parse_report_fn,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _seed_snapshot_with_facts_and_disk(
    engine,
    snapshots_root: Path,
    *,
    version_id: str,
    title: str,
    source_type: str,
    target_month: str,
    ok_count: int,
    is_active: bool,
    created_at_cn: datetime,
    status: str = "ready",
) -> Path:
    ver_dir = snapshots_root / version_id
    raw_dir = ver_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    file_orms: list[DatasetFileORM] = []
    for idx, item in enumerate(CORE_REPORT_CATALOG[:ok_count], start=1):
        fname = f"{idx:02d}_{item.report_key}.xlsx"
        payload = (f"content-{version_id}-{idx}-" + ("X" * 1024)).encode("utf-8")
        fpath = raw_dir / fname
        fpath.write_bytes(payload)
        _set_readonly(fpath)
        file_orms.append(
            DatasetFileORM(
                version_id=version_id,
                report_key=item.report_key,
                filename=fname,
                sha256=f"{idx:064x}",
                size_bytes=len(payload),
                row_count=10,
                parse_status="ok",
                warnings_json="[]",
            )
        )

    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=version_id,
                title=title,
                source_type=source_type,
                upstream_job_id=f"job_{version_id}" if source_type == "weboperon" else None,
                target_month=target_month,
                period_start=f"{target_month}-01",
                period_end=f"{target_month}-23",
                area_code="QY1201",
                status=status,
                is_active=is_active,
                snapshot_dir=str(raw_dir),
                manifest_json="{}",
                reconciliation_json='{"all_passed": true}',
                created_by="tester",
                created_at=created_at_cn,
            )
        )
        session.add_all(file_orms)
        session.add(
            DimStoreORM(
                version_id=version_id,
                store_name="沈阳中兴K",
                store_code="S001",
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
                store_name="沈阳中兴K",
                target_yuan="1000000.00",
                sales_yuan="900000.00",
            )
        )
        session.add(
            FactStoreDailySalesORM(
                version_id=version_id,
                period_type="current",
                sale_date=f"{target_month}-10",
                store_name="沈阳中兴K",
                channel_group="pos",
                sales_yuan="50000.00",
                sales_qty=5,
            )
        )
        session.add(
            FactMemberSegmentORM(
                version_id=version_id,
                store_name="沈阳中兴K",
                segment_type="card_tier",
                segment_key="金卡",
                member_cnt=100,
                buyer_cnt=30,
                contrib_yuan="200000.00",
            )
        )
        session.commit()
    return ver_dir


def test_retention_settings_defaults_and_deploy_env_templates() -> None:
    """校验代码默认关闭自动清理保单测确定性、环境变量解析夹紧以及生产 Compose/.env 模板默认启用。"""
    default_cfg = AppSettings.from_env({})
    assert default_cfg.snapshot_auto_cleanup_enabled is False
    assert default_cfg.snapshot_keep_current_month == 5
    assert default_cfg.snapshot_keep_history_month == 1
    assert default_cfg.snapshot_incomplete_ttl_days == 3

    parsed_cfg = AppSettings.from_env(
        {
            "SNAPSHOT_AUTO_CLEANUP_ENABLED": "1",
            "SNAPSHOT_KEEP_CURRENT_MONTH": "8",
            "SNAPSHOT_KEEP_HISTORY_MONTH": "2",
            "SNAPSHOT_INCOMPLETE_TTL_DAYS": "7",
        }
    )
    assert parsed_cfg.snapshot_auto_cleanup_enabled is True
    assert parsed_cfg.snapshot_keep_current_month == 8
    assert parsed_cfg.snapshot_keep_history_month == 2
    assert parsed_cfg.snapshot_incomplete_ttl_days == 7

    clamped = AppSettings.from_env(
        {
            "SNAPSHOT_KEEP_CURRENT_MONTH": "999",
            "SNAPSHOT_KEEP_HISTORY_MONTH": "0",
            "SNAPSHOT_INCOMPLETE_TTL_DAYS": "-5",
        }
    )
    assert clamped.snapshot_keep_current_month == 30
    assert clamped.snapshot_keep_history_month == 1
    assert clamped.snapshot_incomplete_ttl_days == 0

    compose_txt = (_REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for key in (
        "SNAPSHOT_AUTO_CLEANUP_ENABLED: ${SNAPSHOT_AUTO_CLEANUP_ENABLED:-1}",
        "SNAPSHOT_KEEP_CURRENT_MONTH: ${SNAPSHOT_KEEP_CURRENT_MONTH:-5}",
        "SNAPSHOT_KEEP_HISTORY_MONTH: ${SNAPSHOT_KEEP_HISTORY_MONTH:-1}",
        "SNAPSHOT_INCOMPLETE_TTL_DAYS: ${SNAPSHOT_INCOMPLETE_TTL_DAYS:-3}",
    ):
        assert key in compose_txt

    for tpl in (_REPO_ROOT / ".env.example", _REPO_ROOT / "deploy/.env.docker.example"):
        txt = tpl.read_text(encoding="utf-8")
        assert "SNAPSHOT_AUTO_CLEANUP_ENABLED=1" in txt
        assert "SNAPSHOT_KEEP_CURRENT_MONTH=5" in txt
        assert "SNAPSHOT_KEEP_HISTORY_MONTH=1" in txt
        assert "SNAPSHOT_INCOMPLETE_TTL_DAYS=3" in txt


def test_retention_plan_and_execute_all_redlines_facts_and_disk_cleanup(tmp_path: Path) -> None:
    """校验当月留 5、历史月留 1、激活版/手工上传/单月仅存 1 份绝不删、残缺超期清理、dry_run 零删除与真实执行清理 4 事实表及磁盘只读目录。"""
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "retention.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        snapshot_auto_cleanup_enabled=False,
        snapshot_keep_current_month=5,
        snapshot_keep_history_month=1,
        snapshot_incomplete_ttl_days=3,
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()
    ref_now = datetime(2026, 12, 29, 11, 0, tzinfo=CN_TZ)

    dirs: dict[str, Path] = {}

    # 1. 当月 2026-12 共 7 份完整 24/24 自动采集快照（最新 5 份 cur_1..cur_5 保留，cur_6 应清理，cur_7 故意设为当前激活版触发红线①绝不删）
    for i in range(1, 8):
        vid = f"sync_cur_{i}"
        dirs[vid] = _seed_snapshot_with_facts_and_disk(
            engine,
            snaps_root,
            version_id=vid,
            title=f"2026-12 自动采集 #{i}",
            source_type="weboperon",
            target_month="2026-12",
            ok_count=24,
            is_active=(i == 7),
            created_at_cn=ref_now - timedelta(hours=i * 6),
        )

    # 2. 历史月 2026-11 共 3 份非激活完整 24/24 自动采集快照：nov_1 最新锚点保留，nov_2 与 nov_3 应清理
    dirs["sync_nov_1"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_nov_1",
        title="2026-11 最新锚点",
        source_type="weboperon",
        target_month="2026-11",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 11, 30, 18, 0, tzinfo=CN_TZ),
    )
    dirs["sync_nov_2"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_nov_2",
        title="2026-11 冗余中间版",
        source_type="weboperon",
        target_month="2026-11",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 11, 20, 18, 0, tzinfo=CN_TZ),
    )
    dirs["sync_nov_3"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_nov_3",
        title="2026-11 冗余早期版",
        source_type="weboperon",
        target_month="2026-11",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 11, 10, 18, 0, tzinfo=CN_TZ),
    )

    # 3. 历史月 2026-10 仅存 1 份完整 24/24（红线③绝不删）
    dirs["sync_oct_only"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_oct_only",
        title="2026-10 唯一完整版",
        source_type="weboperon",
        target_month="2026-10",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 10, 31, 18, 0, tzinfo=CN_TZ),
    )

    # 4. 手工上传包（24/24 历史 + 超期残缺 4/24）：红线②绝不自动删
    dirs["zip_manual_nov"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="zip_manual_nov",
        title="2026-11 手工底表",
        source_type="upload",
        target_month="2026-11",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 11, 15, 10, 0, tzinfo=CN_TZ),
    )
    dirs["upl_manual_inc_old"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="upl_manual_inc_old",
        title="2026-11 手工单表补传",
        source_type="upload",
        target_month="2026-11",
        ok_count=4,
        is_active=False,
        created_at_cn=ref_now - timedelta(days=20),
    )

    # 5. 非激活残缺自动采集：超期 5 天应清理，近期 1 天应保留
    dirs["sync_inc_old"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_inc_old",
        title="2026-12 残缺草稿(5天前)",
        source_type="weboperon",
        target_month="2026-12",
        ok_count=23,
        is_active=False,
        created_at_cn=ref_now - timedelta(days=5),
    )
    dirs["sync_inc_recent"] = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_inc_recent",
        title="2026-12 残缺草稿(1天前)",
        source_type="weboperon",
        target_month="2026-12",
        ok_count=23,
        is_active=False,
        created_at_cn=ref_now - timedelta(days=1),
    )

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r103-retention-jwt-secret-key-32bytes!!",
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="Admin#2026", role="ADMIN")
    app.state.auth_service.ensure_user(username="viewer", display_name="只读", password="Viewer#2026", role="VIEWER")
    tc = TestClient(app)
    h_admin = _login_hdr(tc, "admin", "Admin#2026")
    h_viewer = _login_hdr(tc, "viewer", "Viewer#2026")

    # RBAC 与 extra='forbid'
    assert tc.post("/api/v1/snapshots/cleanup", json={"dry_run": True}, headers=h_viewer).status_code == 403
    assert tc.post("/api/v1/snapshots/cleanup", json={"dry_run": True, "extra": 1}, headers=h_admin).status_code == 422

    # 1. dry_run=True 预览：精准命中 4 个冗余版本，零删除
    expected_delete = {"sync_cur_6", "sync_nov_2", "sync_nov_3", "sync_inc_old"}
    plan = app.state.snapshot_service.plan_retention_cleanup(now_dt=ref_now)
    assert plan["dry_run"] is True
    assert plan["current_month"] == "2026-12"
    assert plan["total_snapshots"] == 15
    assert plan["delete_count"] == 4
    assert plan["deleted_count"] == 0
    assert plan["keep_count"] == 11
    assert plan["reclaimable_bytes"] > 0
    assert {c["version_id"] for c in plan["candidates"]} == expected_delete
    assert plan["protected_summary"] == {
        "active_count": 1,
        "manual_upload_count": 2,
        "month_anchor_count": 7,  # cur_1..cur_5 (5) + nov_1 (1) + oct_only (1)
        "recent_incomplete_count": 1,  # sync_inc_recent
    }

    # REST dry_run=True 同样零删除
    r_preview = tc.post("/api/v1/snapshots/cleanup", json={"dry_run": True}, headers=h_admin)
    assert r_preview.status_code == 200
    assert r_preview.json()["deleted_count"] == 0
    assert len(app.state.snapshot_service.list_versions()) == 15
    for vid, d in dirs.items():
        assert d.exists(), f"dry_run 不得删除目录: {vid}"

    # 2. 执行真实清理（dry_run=False）：同步删除 4 张事实表、文件表、版本表、只读磁盘目录，并写入审计日志
    exec_res = app.state.snapshot_service.execute_retention_cleanup(
        dry_run=False,
        actor_username="admin",
        actor_role="ADMIN",
        now_dt=ref_now,
        trigger="manual",
    )
    assert exec_res["dry_run"] is False
    assert exec_res["deleted_count"] == 4
    assert set(exec_res["deleted_version_ids"]) == expected_delete
    assert exec_res["reclaimed_bytes"] == plan["reclaimable_bytes"]

    # 校验所有被删版本在 6 张库表与磁盘目录中均已彻底清除
    with Session(engine) as session:
        for vid in expected_delete:
            assert not dirs[vid].exists(), f"磁盘目录未清理: {vid}"
            for orm_cls in (
                DatasetVersionORM,
                DatasetFileORM,
                DimStoreORM,
                FactStoreMonthlyORM,
                FactStoreDailySalesORM,
                FactMemberSegmentORM,
            ):
                cnt = int(
                    session.execute(
                        select(func.count()).select_from(orm_cls).where(orm_cls.version_id == vid)
                    ).scalar_one()
                    or 0
                )
                assert cnt == 0, f"{orm_cls.__tablename__} 仍残留已删版本 {vid}"

        # 校验受保护的 11 份快照库表与磁盘目录均完好无损
        kept_ids = set(dirs.keys()) - expected_delete
        assert len(kept_ids) == 11
        for vid in kept_ids:
            assert dirs[vid].exists(), f"受保护快照目录误删: {vid}"
            assert (
                session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == vid)).scalar_one_or_none()
                is not None
            )
            assert (
                int(
                    session.execute(
                        select(func.count()).select_from(FactStoreMonthlyORM).where(FactStoreMonthlyORM.version_id == vid)
                    ).scalar_one()
                    or 0
                )
                == 1
            )

        # 校验写入 SNAPSHOT_RETENTION_CLEANUP 审计日志
        audit_rows = session.execute(
            select(AuditLogORM).where(AuditLogORM.action == "SNAPSHOT_RETENTION_CLEANUP")
        ).scalars().all()
        assert len(audit_rows) == 1

    # 3. 再次通过 REST 执行 dry_run=False -> 已无冗余项
    r_again = tc.post("/api/v1/snapshots/cleanup", json={"dry_run": False}, headers=h_admin)
    assert r_again.status_code == 200
    assert r_again.json()["delete_count"] == 0
    assert r_again.json()["deleted_count"] == 0

    engine.dispose()


def test_auto_cleanup_triggers_silently_on_complete_24_weboperon_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验开启 snapshot_auto_cleanup_enabled=True 后，完整 24/24 自动采集入库物化完成后自动静默清理超出窗口的旧快照，且清理异常不影响主入库。"""
    fake_parse = _make_mock_parse_report_fn()
    monkeypatch.setattr("core.snapshot_service.parse_report_file", fake_parse)
    monkeypatch.setattr("core.etl_pipeline.parse_report_file", fake_parse)

    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "auto_clean.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        snapshot_auto_cleanup_enabled=True,
        snapshot_keep_current_month=2,
        snapshot_keep_history_month=1,
        snapshot_incomplete_ttl_days=3,
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    now_dt = datetime.now(CN_TZ)
    cur_month = now_dt.strftime("%Y-%m")

    # 预置当月 2 份完整 24/24 自动采集快照 + 1 份手工上传包
    d_oldest = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_auto_oldest",
        title="当月最旧完整版",
        source_type="weboperon",
        target_month=cur_month,
        ok_count=24,
        is_active=False,
        created_at_cn=now_dt - timedelta(hours=10),
    )
    d_mid = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="sync_auto_mid",
        title="当月次新完整版",
        source_type="weboperon",
        target_month=cur_month,
        ok_count=24,
        is_active=True,
        created_at_cn=now_dt - timedelta(hours=4),
    )
    d_manual = _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="zip_manual_keep",
        title="当月手工上传包",
        source_type="upload",
        target_month=cur_month,
        ok_count=24,
        is_active=False,
        created_at_cn=now_dt - timedelta(hours=20),
    )

    files_new = _make_24_mock_files("auto_trigger_new")
    m_new, z_new = _build_manifest_and_zip(job_id="bc_auto_cleanup_new", files_map=files_new)
    m_new["target_month"] = cur_month

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": m_new["job_id"], "target_month": cur_month, "area_code": "QY1201"})
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m_new['job_id']}/manifest":
            return httpx.Response(200, json=m_new)
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m_new['job_id']}/archive.zip":
            return httpx.Response(200, content=z_new, headers={"content-type": "application/zip"})
        return httpx.Response(404, json={"detail": req.url.path})

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r103-auto-clean-jwt-secret-key-32bytes!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    snap_svc = app.state.snapshot_service
    snap_svc.upsert_upstream_connection(
        name="wo-103",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        api_key="wo_ro_auto_clean_key",
        default_area_code="QY1201",
        is_default=True,
    )

    # 触发完整 24/24 自动同步 -> 新版激活且超过 keep_current_month=2 的 sync_auto_oldest 被自动静默清理
    outcome = snap_svc.sync_from_weboperon(target_month=cur_month, activate=True)
    new_vid = outcome.version["version_id"]
    assert outcome.version["is_active"] is True
    assert outcome.version["parsed_ok_count"] == EXPECTED_REPORT_COUNT

    remaining_vids = {v["version_id"] for v in snap_svc.list_versions()}
    assert new_vid in remaining_vids
    assert "sync_auto_mid" in remaining_vids
    assert "zip_manual_keep" in remaining_vids
    assert "sync_auto_oldest" not in remaining_vids
    assert not d_oldest.exists()
    assert d_mid.exists()
    assert d_manual.exists()

    # 校验自动清理发生意外异常时绝不影响主入库流程
    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated cleanup failure")

    monkeypatch.setattr(snap_svc, "execute_retention_cleanup", _boom)
    files_new2 = _make_24_mock_files("auto_trigger_new_2")
    m_new2, z_new2 = _build_manifest_and_zip(job_id="bc_auto_cleanup_new_2", files_map=files_new2)
    m_new2["target_month"] = cur_month
    m_new.clear()
    m_new.update(m_new2)
    z_new = z_new2  # noqa: F841 (closure reads m_new; update transport below)

    def _handler2(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": m_new2["job_id"], "target_month": cur_month, "area_code": "QY1201"})
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m_new2['job_id']}/manifest":
            return httpx.Response(200, json=m_new2)
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m_new2['job_id']}/archive.zip":
            return httpx.Response(200, content=z_new2, headers={"content-type": "application/zip"})
        return httpx.Response(404, json={"detail": req.url.path})

    snap_svc._transport_factory = lambda _u: httpx.MockTransport(_handler2)
    outcome2 = snap_svc.sync_from_weboperon(target_month=cur_month, activate=True)
    assert outcome2.version["is_active"] is True
    assert outcome2.version["parsed_ok_count"] == EXPECTED_REPORT_COUNT

    engine.dispose()


def test_frontend_cleanup_preview_modal_and_frozen_version() -> None:
    """静态核验数据管理页清理预览弹窗（禁点遮罩误关）与当前冻结版本号不变。"""
    assert APP_VERSION == "1.0.3"
    dc_txt = (_REPO_ROOT / "frontend/src/views/DataCenterView.vue").read_text(encoding="utf-8")
    assert "清理冗余快照" in dc_txt
    assert "handleOpenCleanupPreview" in dc_txt
    assert "handleConfirmCleanup" in dc_txt
    assert '<div v-if="cleanupModalOpen && cleanupPreview" class="modal-mask">' in dc_txt
    assert "cleanupSnapshots" in (_REPO_ROOT / "frontend/src/api.ts").read_text(encoding="utf-8")
