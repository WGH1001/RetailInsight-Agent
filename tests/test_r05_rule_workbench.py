# -*- coding: utf-8 -*-
"""R05 · 自助规则工作台后端单元测试（门店维度、实时试算对比、历史回滚、RBAC 与行级隔离）。"""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import create_backend_app
from core.crypto import generate_master_key
from tests.test_r03_metrics_and_rules import _seed_version


def test_rule_workbench_stores_preview_diff_history_rollback_and_rbac(tmp_path: Path) -> None:
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r05-unit-test-jwt-secret-key-32bytes!",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="Password123!", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="Password123!", role="ANALYST")
    auth.ensure_user(
        username="sup_wang",
        display_name="王宇",
        password="Password123!",
        role="VIEWER",
        scope_supervisors=("王宇",),
    )

    client = TestClient(app)

    def _hdr(u: str) -> dict[str, str]:
        r = client.post("/api/v1/auth/login", json={"username": u, "password": "Password123!"})
        assert r.status_code == 200
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    h_admin = _hdr("admin")
    h_analyst = _hdr("analyst")
    h_wang = _hdr("sup_wang")

    # 1. GET /api/v1/rules/stores 返回原始与生效维度及全部 EC 邀约任务；行级权限生效
    r_st = client.get(f"/api/v1/rules/stores?version_id={ver_id}", headers=h_admin)
    assert r_st.status_code == 200
    st_body = r_st.json()
    assert st_body["store_count"] == 3
    assert st_body["overridden_count"] == 0
    assert set(st_body["ec_all_task_names"]) == {"金卡_常规", "银卡_拓展邀约"}
    b_store = next(x for x in st_body["stores"] if x["store_name"] == "长春测试B店L")
    assert b_store["raw_brand"] == "L"
    assert b_store["effective_brand"] == "N"  # L -> N 自动生效

    r_st_wang = client.get(f"/api/v1/rules/stores?version_id={ver_id}", headers=h_wang)
    assert r_st_wang.status_code == 200
    assert all(x["effective_supervisor"] == "王宇" for x in r_st_wang.json()["stores"])

    # 2. POST /api/v1/rules/preview 实时试算对比（不污染线上生效规则！）
    active_rule = client.get("/api/v1/rules/active", headers=h_admin).json()["rule"]
    rule_id_v1 = active_rule["id"]
    draft = dict(active_rule["config"])
    draft["store_overrides"] = {"长春测试B店L": {"supervisor": "王宇", "brand_code": "K", "line_name": "KR"}}
    draft["caliber"] = {
        "prior_sales_source": "4204",
        "wecom_mode": "period_new",
        "birthday_source": "4302_active_dormant",
        "recharge_pickup_source": "cs_card",
        "points_digestion_mode": "total_deduct_over_gain",
        "ec_invite_task_names": [],  # 全部任务（目标 200 vs 核心 100）
    }

    r_prev = client.post(
        "/api/v1/rules/preview",
        json={"version_id": ver_id, "config": draft},
        headers=h_analyst,
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["overridden_store_count"] == 1
    assert prev["changed_metric_count"] >= 6
    m_map = {m["key"]: m for m in prev["metrics"]}
    assert m_map["prior_sales_wan"]["before"] == 110.0
    assert m_map["prior_sales_wan"]["after"] == 90.0
    assert m_map["prior_sales_wan"]["delta"] == -20.0
    assert m_map["wecom_rate_pct"]["before"] == 75.0
    assert m_map["wecom_rate_pct"]["after"] == 54.17
    assert m_map["invite_target_cnt"]["before"] == 100
    assert m_map["invite_target_cnt"]["after"] == 200
    assert m_map["birthday_cnt"]["before"] == 40
    assert m_map["birthday_cnt"]["after"] == 25
    assert m_map["pickup_wan"]["before"] == 18.0
    assert m_map["pickup_wan"]["after"] == 12.0
    assert m_map["points_digestion_pct"]["before"] == 75.0
    assert m_map["points_digestion_pct"]["after"] == 90.0

    # 确认试算后线上生效规则未被污染
    assert client.get("/api/v1/dashboard/overview", headers=h_admin).json()["kpis"]["prior_sales"]["prior_wan"] == 110.0

    # 3. 保存新规则并验证规则历史与一键回滚（含 RBAC）
    r_save = client.put(
        "/api/v1/rules/active",
        json={"name": "测试试算转正方案", "config": draft},
        headers=h_analyst,
    )
    assert r_save.status_code == 200
    rule_id_v2 = r_save.json()["rule"]["id"]
    assert rule_id_v2 != rule_id_v1
    assert client.get("/api/v1/dashboard/overview", headers=h_admin).json()["kpis"]["prior_sales"]["prior_wan"] == 90.0

    r_hist = client.get("/api/v1/rules/history", headers=h_wang)
    assert r_hist.status_code == 200
    assert len(r_hist.json()["history"]) >= 2

    # VIEWER 不可回滚（403），ANALYST 可一键回滚到 v1
    assert client.post(f"/api/v1/rules/{rule_id_v1}/activate", headers=h_wang).status_code == 403
    r_rb = client.post(f"/api/v1/rules/{rule_id_v1}/activate", headers=h_analyst)
    assert r_rb.status_code == 200
    assert r_rb.json()["rule"]["id"] == rule_id_v1
    assert client.get("/api/v1/dashboard/overview", headers=h_admin).json()["kpis"]["prior_sales"]["prior_wan"] == 110.0

    # 回滚不存在的 rule_id 返回 404
    assert client.post("/api/v1/rules/999999/activate", headers=h_admin).status_code == 404
