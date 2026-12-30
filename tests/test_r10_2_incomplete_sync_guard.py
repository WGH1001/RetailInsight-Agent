# -*- coding: utf-8 -*-
"""上游缺表防护（complete_only=true）、残缺快照拒激活护栏（A/B）、同批次草稿清理与自动同步语义专项测试。"""
from __future__ import annotations

from decimal import Decimal
import io
import json
from pathlib import Path
from typing import Any
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from backend.version import APP_VERSION
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import DatasetFileORM, DatasetVersionORM, init_database
from core.parsers.models import ParsedReportResult
from core.report_catalog import CORE_REPORT_CATALOG, EXPECTED_REPORT_COUNT
from core.settings import AppSettings
from core.weboperon_client import WebOperonClient
from tests.test_r02_weboperon_and_snapshots import (
    _build_synthetic_four_way_files,
    _sha256_bytes,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _login_hdr(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _make_24_mock_files(salt_tag: str = "v1") -> dict[str, tuple[str, bytes]]:
    out: dict[str, tuple[str, bytes]] = {}
    for idx, item in enumerate(CORE_REPORT_CATALOG, start=1):
        fname = f"{idx:02d}_{item.report_key}{item.file_ext}"
        raw = f"synthetic-{salt_tag}-{item.report_key}".encode("utf-8")
        out[item.report_key] = (fname, raw)
    return out


def _make_mock_parse_report_fn():
    def _fake_parse(
        report_key: str,
        file_path: Path | str,
        *,
        pii_salt: str = "",
        target_region: str = "东北区域",
        area_code: str = "QY1201",
    ) -> ParsedReportResult:
        p = Path(file_path)
        sha = _sha256_bytes(p.read_bytes())
        if report_key == "bi_2106_current":
            recs = (
                {
                    "sale_date": "2026-12-28",
                    "store_name": "沈阳中兴K",
                    "channel_group": "pos",
                    "sales_qty": 2,
                    "sales_yuan": Decimal("100000.00"),
                    "supervisor": "王宇",
                    "team_name": "KR组",
                    "biz_type": "百货",
                },
            )
        elif report_key == "bi_2101_store_current":
            recs = (
                {
                    "store_name": "沈阳中兴K",
                    "store_code": "S001",
                    "supervisor": "王宇",
                    "team_name": "KR组",
                    "biz_type": "百货",
                    "target_yuan": Decimal("120000.00"),
                    "sales_yuan": Decimal("100000.00"),
                    "prior_yuan": Decimal("90000.00"),
                },
            )
        elif report_key == "bi_4203_current":
            recs = (
                {
                    "region": target_region,
                    "sales_yuan": Decimal("100000.00"),
                    "big_order_cnt": 1,
                    "prior_big_order_cnt": 1,
                    "new_cust_sales_yuan": Decimal("30000.00"),
                    "prior_new_cust_sales_yuan": Decimal("25000.00"),
                    "old_cust_sales_yuan": Decimal("70000.00"),
                    "prior_old_cust_sales_yuan": Decimal("65000.00"),
                },
            )
        elif report_key == "bi_2101_area_current":
            recs = ({"region": target_region, "sales_yuan": Decimal("100000.00")},)
        elif report_key == "bi_4406_current":
            recs = (
                {
                    "store_name": "沈阳中兴K",
                    "store_sales_yuan": Decimal("100000.00"),
                    "redeemed_cnt": 10,
                    "gift_order_cnt": 8,
                    "store_net_order_cnt": 20,
                    "driven_sales_yuan": Decimal("50000.00"),
                    "opening_stock": 20,
                    "closing_stock": 10,
                },
            )
        else:
            recs = ()
        return ParsedReportResult(
            report_key=report_key,
            filename=p.name,
            sha256=sha,
            records=recs,
            row_count=len(recs),
        )

    return _fake_parse


def _build_manifest_and_zip(
    *,
    job_id: str,
    files_map: dict[str, tuple[str, bytes]],
    failed_keys: set[str] | None = None,
    status_override: str | None = None,
) -> tuple[dict[str, Any], bytes]:
    failed = failed_keys or set()
    reports: list[dict[str, Any]] = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for rk, (fname, raw) in files_map.items():
            if rk in failed:
                reports.append(
                    {
                        "report_key": rk,
                        "filename": "",
                        "status": "failed",
                        "sha256": "",
                    }
                )
            else:
                reports.append(
                    {
                        "report_key": rk,
                        "filename": fname,
                        "status": "success",
                        "sha256": _sha256_bytes(raw),
                        "size_bytes": len(raw),
                    }
                )
                zf.writestr(fname, raw)
        manifest = {
            "schema_version": "w35.manifest.v1",
            "job_id": job_id,
            "status": status_override or ("partial_failed" if failed else "completed"),
            "target_month": "2026-12",
            "area_code": "QY1201",
            "summary": {
                "total": len(files_map),
                "success": len(files_map) - len(failed),
                "failed": len(failed),
                "pending": 0,
            },
            "reports": reports,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    return manifest, buf.getvalue()


def test_weboperon_client_complete_only_query_param_and_sync_forwarding(tmp_path: Path) -> None:
    """校验 complete_only=true 默认透传、allow_incomplete 开关转发及 REST 接口 extra='forbid'。"""
    files_map = _build_synthetic_four_way_files()
    manifest, zip_bytes = _build_manifest_and_zip(job_id="bc_complete_only_01", files_map=files_map)
    seen_latest_params: list[dict[str, str]] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/bulk-collect/latest":
            seen_latest_params.append(dict(req.url.params))
            return httpx.Response(200, json={"job_id": manifest["job_id"], "target_month": "2026-12", "area_code": "QY1201"})
        if req.url.path == f"/api/v1/bulk-collect/jobs/{manifest['job_id']}/manifest":
            return httpx.Response(200, json=manifest)
        if req.url.path == f"/api/v1/bulk-collect/jobs/{manifest['job_id']}/archive.zip":
            return httpx.Response(200, content=zip_bytes, headers={"content-type": "application/zip"})
        return httpx.Response(404, json={"detail": req.url.path})

    # 1. WebOperonClient 默认 complete_only=True；显式 False 时传 complete_only=false
    with WebOperonClient(
        base_url="http://weboperon.internal",
        api_key="wo_ro_complete_only_test_key",
        transport=httpx.MockTransport(_handler),
    ) as client:
        client.get_latest_job(target_month="2026-12", area_code="QY1201")
        client.get_latest_job(target_month="2026-12", area_code="QY1201", complete_only=False)
        client.pull_batch_to_dir(tmp_path / "pulled_1", target_month="2026-12", area_code="QY1201")

    assert seen_latest_params[0]["complete_only"] == "true"
    assert seen_latest_params[1]["complete_only"] == "false"
    assert seen_latest_params[2]["complete_only"] == "true"

    # 2. REST /api/v1/snapshots/sync 默认透传 complete_only=true；allow_incomplete=true 透传 complete_only=false
    cfg = AppSettings(sqlite_db_path=str(tmp_path / "sync_param.db"), snapshots_dir=str(tmp_path / "snaps"))
    app = create_backend_app(
        settings=cfg,
        master_key=generate_master_key(),
        jwt_secret="r102-complete-only-jwt-secret-32bytes!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="Admin#2026", role="ADMIN")
    tc = TestClient(app)
    hdr = _login_hdr(tc, "admin", "Admin#2026")
    assert (
        tc.put(
            "/api/v1/upstream/connections",
            json={
                "name": "wo-103",
                "base_url": "http://10.0.2.103",
                "tenant_id": "tenant_a",
                "api_key": "wo_ro_complete_only_test_key",
                "default_area_code": "QY1201",
                "is_default": True,
            },
            headers=hdr,
        ).status_code
        == 200
    )

    seen_latest_params.clear()
    r1 = tc.post("/api/v1/snapshots/sync", json={"target_month": "2026-12"}, headers=hdr)
    assert r1.status_code == 201
    assert seen_latest_params[-1]["complete_only"] == "true"

    r2 = tc.post(
        "/api/v1/snapshots/sync",
        json={"target_month": "2026-12", "allow_incomplete": True},
        headers=hdr,
    )
    assert r2.status_code == 201
    assert seen_latest_params[-1]["complete_only"] == "false"

    # extra='forbid' 依然生效
    assert tc.post("/api/v1/snapshots/sync", json={"unexpected_flag": True}, headers=hdr).status_code == 422


def test_guard_a_blocks_upstream_partial_failed_and_autosync_reports_partial_blocked(tmp_path: Path) -> None:
    """护栏 A：上游 partial_failed / 含 skipped_keys 残缺批次严禁自动激活，幂等重跑也不得误激活，且自动同步记为 partial_blocked。"""
    files_map = _build_synthetic_four_way_files()
    manifest_partial, zip_partial = _build_manifest_and_zip(
        job_id="bc_partial_only_01",
        files_map=files_map,
        failed_keys={"bi_4406_current"},
        status_override="partial_failed",
    )

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": "bc_partial_only_01", "target_month": "2026-12", "area_code": "QY1201"})
        if req.url.path == "/api/v1/bulk-collect/jobs/bc_partial_only_01/manifest":
            return httpx.Response(200, json=manifest_partial)
        if req.url.path == "/api/v1/bulk-collect/jobs/bc_partial_only_01/archive.zip":
            return httpx.Response(200, content=zip_partial, headers={"content-type": "application/zip"})
        return httpx.Response(404, json={"detail": req.url.path})

    cfg = AppSettings(sqlite_db_path=str(tmp_path / "guard_a.db"), snapshots_dir=str(tmp_path / "snaps"))
    app = create_backend_app(
        settings=cfg,
        master_key=generate_master_key(),
        jwt_secret="r102-guard-a-jwt-secret-key-32bytes!!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="Admin#2026", role="ADMIN")
    tc = TestClient(app)
    hdr = _login_hdr(tc, "admin", "Admin#2026")
    tc.put(
        "/api/v1/upstream/connections",
        json={
            "name": "wo-103",
            "base_url": "http://10.0.2.103",
            "tenant_id": "tenant_a",
            "api_key": "wo_ro_guard_a_key",
            "default_area_code": "QY1201",
            "is_default": True,
        },
        headers=hdr,
    )

    # 1. 首次自动轮询拉到 partial_failed -> 拦截至非激活草稿，状态 partial_blocked
    r_run1 = tc.post("/api/v1/upstream/auto-sync/run-now", headers=hdr)
    assert r_run1.status_code == 200
    body1 = r_run1.json()
    assert body1["run"]["result"] == "partial_blocked"
    assert "检测到上游缺表批次（3/24）" in body1["run"]["summary"]
    assert "已保留当前完整激活版本" in body1["run"]["summary"]
    assert body1["status"]["state"]["last_result"] == "partial_blocked"
    assert body1["status"]["state"]["total_synced_new"] == 0

    ver_draft = app.state.snapshot_service.get_version(body1["run"]["version_id"])
    assert ver_draft["is_active"] is False
    assert ver_draft["parsed_ok_count"] == 3
    assert ver_draft["reconciliation"].get("auto_activate_blocked_reason")

    # 2. 二次轮询同一未补齐批次（命中幂等去重）-> 仍保持非激活且记为 partial_blocked，绝不得被误激活！
    r_run2 = tc.post("/api/v1/upstream/auto-sync/run-now", headers=hdr)
    assert r_run2.status_code == 200
    assert r_run2.json()["run"]["result"] == "partial_blocked"
    assert r_run2.json()["run"]["idempotent_reused"] is True
    assert app.state.snapshot_service.get_version(ver_draft["version_id"])["is_active"] is False


def test_guard_b_protects_24_active_version_and_cleans_same_job_draft_on_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """护栏 B + 同批次草稿清理：已有 24/24 健康激活版时，23/24 自动同步与手工残缺上传均被拦激活；同一 job_id 补齐至 24/24 后自动激活并清除旧 23/24 草稿。"""
    fake_parse = _make_mock_parse_report_fn()
    monkeypatch.setattr("core.snapshot_service.parse_report_file", fake_parse)
    monkeypatch.setattr("core.etl_pipeline.parse_report_file", fake_parse)

    files_day1 = _make_24_mock_files("day1")
    files_day2 = _make_24_mock_files("day2")
    assert len(files_day1) == EXPECTED_REPORT_COUNT == 24

    m_day1, z_day1 = _build_manifest_and_zip(job_id="bc_20261228_day1", files_map=files_day1)
    m_day2_partial, z_day2_partial = _build_manifest_and_zip(
        job_id="bc_20261229_day2",
        files_map=files_day2,
        failed_keys={"bi_4411_current"},
        status_override="partial_failed",
    )
    m_day2_full, z_day2_full = _build_manifest_and_zip(
        job_id="bc_20261229_day2",
        files_map=files_day2,
    )

    stage = {"mode": "day1"}
    latest_queries: list[dict[str, str]] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        cur_map = {
            "day1": (m_day1, z_day1),
            "day2_partial": (m_day2_partial, z_day2_partial),
            "day2_full": (m_day2_full, z_day2_full),
        }
        cur_m, cur_z = cur_map[stage["mode"]]
        jid = cur_m["job_id"]
        if req.url.path == "/api/v1/bulk-collect/latest":
            latest_queries.append(dict(req.url.params))
            return httpx.Response(200, json={"job_id": jid, "target_month": "2026-12", "area_code": "QY1201"})
        if req.url.path == f"/api/v1/bulk-collect/jobs/{jid}/manifest":
            return httpx.Response(200, json=cur_m)
        if req.url.path == f"/api/v1/bulk-collect/jobs/{jid}/archive.zip":
            return httpx.Response(200, content=cur_z, headers={"content-type": "application/zip"})
        return httpx.Response(404, json={"detail": req.url.path})

    cfg = AppSettings(sqlite_db_path=str(tmp_path / "guard_b.db"), snapshots_dir=str(tmp_path / "snaps"))
    app = create_backend_app(
        settings=cfg,
        master_key=generate_master_key(),
        jwt_secret="r102-guard-b-jwt-secret-key-32bytes!!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="Admin#2026", role="ADMIN")
    tc = TestClient(app)
    hdr = _login_hdr(tc, "admin", "Admin#2026")
    tc.put(
        "/api/v1/upstream/connections",
        json={
            "name": "wo-103",
            "base_url": "http://10.0.2.103",
            "tenant_id": "tenant_a",
            "api_key": "wo_ro_guard_b_key",
            "default_area_code": "QY1201",
            "is_default": True,
        },
        headers=hdr,
    )

    # 1. Day 1 完整 24/24 入库并自动激活
    r1 = tc.post("/api/v1/upstream/auto-sync/run-now", headers=hdr)
    assert r1.status_code == 200
    assert r1.json()["run"]["result"] == "new_snapshot"
    assert latest_queries[-1]["complete_only"] == "true"
    v_day1_id = r1.json()["run"]["version_id"]
    v_day1 = app.state.snapshot_service.get_version(v_day1_id)
    assert v_day1["parsed_ok_count"] == 24
    assert v_day1["is_active"] is True

    # 2. Day 2 偶发缺 1 表（23/24，旧版上游未过滤 complete_only）-> 拒激活并保留 Day 1 24/24 激活版
    stage["mode"] = "day2_partial"
    r2 = tc.post("/api/v1/upstream/auto-sync/run-now", headers=hdr)
    assert r2.status_code == 200
    assert r2.json()["run"]["result"] == "partial_blocked"
    assert "检测到上游缺表批次（23/24）" in r2.json()["run"]["summary"]
    v_day2_partial_id = r2.json()["run"]["version_id"]
    v_day2_partial_dir = Path(cfg.snapshots_dir) / v_day2_partial_id
    assert v_day2_partial_dir.exists()

    assert app.state.snapshot_service.get_version(v_day2_partial_id)["is_active"] is False
    assert app.state.snapshot_service.get_version(v_day2_partial_id)["parsed_ok_count"] == 23
    assert app.state.snapshot_service.get_version(v_day1_id)["is_active"] is True

    # 3. 手工上传仅含 4 表的残缺 ZIP（activate=true）-> 护栏 B 拦截激活，Day 1 24/24 仍保持激活
    partial_4 = _build_synthetic_four_way_files()
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_STORED) as zf:
        for _k, (fn, content) in partial_4.items():
            zf.writestr(fn, content)
    r_up = tc.post(
        "/api/v1/snapshots/upload-zip",
        files={"file": ("partial_4.zip", zbuf.getvalue(), "application/zip")},
        data={"target_month": "2026-12", "activate": "true"},
        headers=hdr,
    )
    assert r_up.status_code == 201
    v_up = r_up.json()["version"]
    assert v_up["parsed_ok_count"] == 4
    assert v_up["is_active"] is False
    assert "24/24" in str(v_up["reconciliation"].get("auto_activate_blocked_reason") or "")
    assert app.state.snapshot_service.get_version(v_day1_id)["is_active"] is True

    # 4. 同一 job_id (bc_20261229_day2) 上游补齐第 24 表后再次轮询 -> 自动激活 24/24 并自动删除旧 23/24 草稿及磁盘目录
    stage["mode"] = "day2_full"
    r3 = tc.post("/api/v1/upstream/auto-sync/run-now", headers=hdr)
    assert r3.status_code == 200
    assert r3.json()["run"]["result"] == "new_snapshot"
    v_day2_full_id = r3.json()["run"]["version_id"]

    v_day2_full = app.state.snapshot_service.get_version(v_day2_full_id)
    assert v_day2_full["parsed_ok_count"] == 24
    assert v_day2_full["is_active"] is True
    assert app.state.snapshot_service.get_version(v_day1_id)["is_active"] is False

    # 核验旧 23/24 草稿已被从数据库与磁盘彻底清理，而手工上传的残缺草稿（无同 job_id）不受误删
    all_vids = {v["version_id"] for v in app.state.snapshot_service.list_versions()}
    assert v_day2_partial_id not in all_vids
    assert not v_day2_partial_dir.exists()
    assert v_day1_id in all_vids
    assert v_day2_full_id in all_vids
    assert v_up["version_id"] in all_vids

    with Session(app.state.engine) as session:
        orphan_files = session.execute(
            select(DatasetFileORM).where(DatasetFileORM.version_id == v_day2_partial_id)
        ).scalars().all()
        assert orphan_files == []


def test_frontend_incomplete_banner_confirm_and_frozen_version() -> None:
    """静态核验前端数据管理页缺表黄色提醒横幅、残缺激活二次确认与 APP_VERSION=1.0.3。"""
    assert APP_VERSION == "1.0.3"
    dc_txt = (_REPO_ROOT / "frontend/src/views/DataCenterView.vue").read_text(encoding="utf-8")
    assert "partial_blocked" in dc_txt
    assert "isAutoActivateBlocked" in dc_txt
    assert "showWarn" in dc_txt
    assert "target.parsed_ok_count < 24" in dc_txt
    assert "window.confirm" in dc_txt

    css_txt = (_REPO_ROOT / "frontend/src/styles/main.css").read_text(encoding="utf-8")
    assert ".banner.warn" in css_txt
