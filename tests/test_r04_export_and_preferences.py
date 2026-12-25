# -*- coding: utf-8 -*-
"""R04 · 看板带口径 Excel 导出、用户换肤偏好持久化与 SPA/入口健康测试。"""
from __future__ import annotations

import io
from pathlib import Path
import re

from fastapi.testclient import TestClient
import openpyxl

from backend.app import create_backend_app
from core.crypto import generate_master_key
from tests.test_r03_metrics_and_rules import _seed_version

_PHONE_RE = re.compile(r"(?<![0-9a-fA-F])1[3-9]\d{9}(?![0-9a-fA-F])")


def test_dashboard_export_xlsx_all_four_pages_and_row_scope(tmp_path: Path) -> None:
    cfg, engine, _ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r04-unit-test-jwt-secret-key-32bytes!",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="Password123!", role="ADMIN")
    auth.ensure_user(
        username="sup_wang",
        display_name="王宇",
        password="Password123!",
        role="VIEWER",
        scope_supervisors=("王宇",),
    )

    client = TestClient(app)
    tok_admin = client.post("/api/v1/auth/login", json={"username": "admin", "password": "Password123!"}).json()[
        "access_token"
    ]
    tok_wang = client.post("/api/v1/auth/login", json={"username": "sup_wang", "password": "Password123!"}).json()[
        "access_token"
    ]
    h_admin = {"Authorization": f"Bearer {tok_admin}"}
    h_wang = {"Authorization": f"Bearer {tok_wang}"}

    # 未登录 401
    assert client.get("/api/v1/dashboard/export-xlsx?page=overview").status_code == 401

    # 4 页全部成功导出为合法 .xlsx，且均包含三张工作表（含口径说明）与零明文 PII
    for page in ("overview", "online_sales", "member_structure", "member_assets"):
        resp = client.get(f"/api/v1/dashboard/export-xlsx?page={page}", headers=h_admin)
        assert resp.status_code == 200
        assert "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" in resp.headers["content-type"]
        assert "attachment;" in resp.headers["content-disposition"]
        wb = openpyxl.load_workbook(io.BytesIO(resp.content), data_only=True)
        assert wb.sheetnames == ["单店明细", "汇总与结构", "指标口径与勾稽说明"]
        # 明细表至少有表头 + 2 家非零门店
        ws_detail = wb["单店明细"]
        assert ws_detail.max_row >= 3
        # 口径表必须包含版本与隐私红线说明
        notes_text = "\n".join(
            str(cell.value or "")
            for row in wb["指标口径与勾稽说明"].iter_rows()
            for cell in row
        )
        assert "ver_synth_001" in notes_text
        assert "零明文" in notes_text
        # 全工作簿零明文手机号
        all_text = "\n".join(
            str(cell.value or "")
            for ws in wb.worksheets
            for row in ws.iter_rows()
            for cell in row
        )
        assert not _PHONE_RE.search(all_text)
        wb.close()

    # 运营负责人行级数据隔离在 Excel 导出同样生效（王宇只能导出自己的店，不含徐晨波的「长春测试B店L」）
    r_w = client.get("/api/v1/dashboard/export-xlsx?page=overview", headers=h_wang)
    assert r_w.status_code == 200
    wb_w = openpyxl.load_workbook(io.BytesIO(r_w.content), data_only=True)
    stores_col = [wb_w["单店明细"].cell(row=i, column=1).value for i in range(2, wb_w["单店明细"].max_row + 1)]
    wb_w.close()
    assert "沈阳测试A店K" in stores_col
    assert "长春测试B店L" not in stores_col


def test_user_theme_preferences_persistence(tmp_path: Path) -> None:
    cfg, engine, _ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r04-unit-test-jwt-secret-key-32bytes!",
    )
    app.state.auth_service.ensure_user(username="u1", display_name="用户1", password="Password123!", role="VIEWER")
    client = TestClient(app)
    tok = client.post("/api/v1/auth/login", json={"username": "u1", "password": "Password123!"}).json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    r0 = client.get("/api/v1/auth/preferences", headers=hdr)
    assert r0.status_code == 200
    assert r0.json()["preferences"] == {}

    r1 = client.put("/api/v1/auth/preferences", json={"theme": "sand"}, headers=hdr)
    assert r1.status_code == 200
    assert r1.json()["preferences"]["theme"] == "sand"

    r2 = client.get("/api/v1/auth/preferences", headers=hdr)
    assert r2.status_code == 200
    assert r2.json()["preferences"]["theme"] == "sand"

    # 若 frontend/dist 已构建，验证 SPA 托管正常且 /api/* 未知路径仍返回 404
    dist_idx = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
    if dist_idx.is_file():
        r_spa = client.get("/")
        assert r_spa.status_code == 200
        assert "RetailInsight" in r_spa.text
        assert client.get("/api/v1/does-not-exist").status_code == 404
