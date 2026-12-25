# -*- coding: utf-8 -*-
"""R07 · AI 自然语言驱动分析视图（NL → ViewPatchSpec）与常用视角持久化双轨测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import zipfile

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
import pytest

from backend.app import create_backend_app
from core.crypto import generate_master_key
from core.llm_gateway import LLMGateway
from core.nl_view_service import ViewHighlightRule, ViewPatchSpec
from core.settings import AppSettings
from tests.test_r03_metrics_and_rules import _seed_version


def test_view_patch_spec_strict_schema_and_column_whitelists() -> None:
    """验证 ViewPatchSpec extra='forbid'、页面枚举、跨页排序列与高亮字段严格白名单拦截。"""
    # 合法补丁通过
    ok = ViewPatchSpec(
        target_page="online_sales",
        supervisor="王宇",
        sort_by="eeka_mall_sales_wan",
        sort_asc=False,
        highlight=ViewHighlightRule(field="wecom_rate_pct", op="lt", value=50.0, label="企微偏低", tone="warn"),
        top_n=10,
        explanation="切到线上销售按EEKA商城降序",
    )
    assert ok.target_page == "online_sales"

    # 非法额外字段拦截
    with pytest.raises(ValidationError):
        ViewPatchSpec.model_validate({"target_page": "overview", "sql": "SELECT * FROM users"})

    # 非法页面枚举（拒绝 online，必须为 online_sales）
    with pytest.raises(ValidationError):
        ViewPatchSpec.model_validate({"target_page": "online"})

    # 任意字符串 / SQL 注入排序列名拦截
    with pytest.raises(ValidationError):
        ViewPatchSpec.model_validate({"target_page": "overview", "sort_by": "sales_wan; DROP TABLE dim_stores"})

    # 跨页非法排序列（overview 页不允许使用 member_assets 的 recharge_wan）
    with pytest.raises(ValidationError):
        ViewPatchSpec.model_validate({"target_page": "overview", "sort_by": "recharge_wan"})

    # 跨页非法高亮字段（overview 页不允许高亮 wecom_rate_pct）
    with pytest.raises(ValidationError):
        ViewPatchSpec.model_validate(
            {
                "target_page": "overview",
                "highlight": {"field": "wecom_rate_pct", "op": "lt", "value": 50},
            }
        )


def test_nl_view_deterministic_llm_repair_scope_guard_and_saved_views_e2e(tmp_path: Path) -> None:
    """端到端验证无 Key 确定性解析、品牌合并、LLM 自愈与计账、负责人防越权与常用视角 CRUD/隔离/北京时间。"""
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        llm_gateway=LLMGateway(settings=cfg, env_overrides={}),
        master_key=generate_master_key(),
        jwt_secret="r07-unit-jwt-secret-key-at-least-32-bytes!",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")
    auth.ensure_user(
        username="sup_wang",
        display_name="王宇(只读)",
        password="WangPass#2026",
        role="VIEWER",
        scope_supervisors=["王宇"],
    )
    auth.ensure_user(
        username="sup_xu",
        display_name="徐晨波(只读)",
        password="XuPass#2026",
        role="VIEWER",
        scope_supervisors=["徐晨波"],
    )
    auth.ensure_user(
        username="scoped_analyst",
        display_name="王宇(分析师)",
        password="ScopedPass#2026",
        role="ANALYST",
        scope_supervisors=["王宇"],
    )

    client = TestClient(app)

    def _hdr(u: str, p: str) -> dict[str, str]:
        r = client.post("/api/v1/auth/login", json={"username": u, "password": p})
        assert r.status_code == 200
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    h_admin = _hdr("admin", "AdminPass#2026")
    h_analyst = _hdr("analyst", "AnalystPass#2026")
    h_wang = _hdr("sup_wang", "WangPass#2026")
    h_xu = _hdr("sup_xu", "XuPass#2026")
    h_scoped_analyst = _hdr("scoped_analyst", "ScopedPass#2026")

    # 1. 无 Key 场景 -> 优雅降级为确定性中文指令解析
    r1 = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "只看王宇负责的门店按完成率升序", "current_page": "overview", "version_id": ver_id},
        headers=h_analyst,
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["parse_mode"] == "deterministic_fallback"
    assert b1["effective_page"] == "overview"
    assert b1["patch"]["reset_filters"] is True
    assert b1["patch"]["supervisor"] == "王宇"
    assert b1["patch"]["sort_by"] == "completion_rate_pct"
    assert b1["patch"]["sort_asc"] is True
    assert b1["cost_rmb"] == "0.0000"

    # 切页 + 业态别名（百货店 -> 归一化业态 百货）+ 排序
    r2 = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "切到线上销售看百货店双商城业绩降序", "current_page": "overview", "version_id": ver_id},
        headers=h_analyst,
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["effective_page"] == "online_sales"
    assert b2["patch"]["biz_type"] == "百货"
    assert b2["patch"]["sort_by"] == "eeka_mall_sales_wan"
    assert b2["patch"]["sort_asc"] is False

    # 高亮 + 品牌合并（L -> N）+ TopN
    r3 = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "高亮完成率低于60%的L品牌门店前10家", "current_page": "overview", "version_id": ver_id},
        headers=h_analyst,
    )
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["patch"]["brand"] == "N"
    assert b3["patch"]["top_n"] == 10
    assert b3["patch"]["highlight"]["field"] == "completion_rate_pct"
    assert b3["patch"]["highlight"]["op"] == "lt"
    assert b3["patch"]["highlight"]["value"] == 60.0

    # 恢复默认视角
    r_reset = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "恢复默认视角", "current_page": "online_sales", "version_id": ver_id},
        headers=h_analyst,
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["patch"]["reset_filters"] is True

    # R07.1 回归 1：负向语义 + 前10家必须按同比升序（不可被“前”反排为降序）
    r_neg = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "看同比负增长门店前10家", "current_page": "overview", "version_id": ver_id},
        headers=h_analyst,
    )
    assert r_neg.status_code == 200
    b_neg = r_neg.json()
    assert b_neg["patch"]["sort_by"] == "yoy_pct"
    assert b_neg["patch"]["sort_asc"] is True
    assert b_neg["patch"]["top_n"] == 10
    assert b_neg["patch"]["highlight"]["field"] == "yoy_pct"
    assert b_neg["patch"]["highlight"]["op"] == "lt"

    # R07.1 回归 2：显式「按销售达成降序」优先于前文“同比”，产出 sales_wan 降序且保留负增长高亮
    r_neg_exp = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "看同比负增长门店前10家按销售达成降序", "current_page": "overview", "version_id": ver_id},
        headers=h_analyst,
    )
    assert r_neg_exp.status_code == 200
    b_neg_exp = r_neg_exp.json()
    assert b_neg_exp["patch"]["sort_by"] == "sales_wan"
    assert b_neg_exp["patch"]["sort_asc"] is False
    assert b_neg_exp["patch"]["top_n"] == 10
    assert b_neg_exp["patch"]["highlight"]["field"] == "yoy_pct"

    # 2. 行级防越权（确定性模式）：受限账号 sup_wang 尝试看徐晨波 -> 强制拦截并给中文提示
    r_esc_det = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "只看徐晨波负责的门店按完成率升序", "current_page": "overview", "version_id": ver_id},
        headers=h_wang,
    )
    assert r_esc_det.status_code == 200
    esc_body = r_esc_det.json()
    assert esc_body["scope_blocked"] is True
    assert esc_body["patch"]["supervisor"] == "王宇"
    assert any("越权" in w and "徐晨波" in w for w in esc_body["warnings"])

    # 3. Mock LLM 结构化自愈 + 费用计账 + LLM 场景下同样防越权
    llm_calls = 0

    def _mock_nl_llm(req: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        llm_calls += 1
        req_body = json.loads(req.content.decode("utf-8"))
        # 确认发送给 LLM 的 Prompt 不含任何明细门店金额或 PII
        req_txt = json.dumps(req_body, ensure_ascii=False)
        assert "沈阳测试A店K" not in req_txt
        assert "139" not in req_txt
        if llm_calls == 1:
            # 故意返回跨页非法列名，触发 chat_structured_with_repair 自愈
            bad = {"target_page": "overview", "sort_by": "recharge_wan", "explanation": "坏列名"}
            return httpx.Response(
                200,
                json={
                    "model": "DeepSeek-V4.1-Flash-1214",
                    "choices": [{"message": {"content": json.dumps(bad, ensure_ascii=False)}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
                },
            )
        if llm_calls == 2:
            fixed = {
                "target_page": "overview",
                "reset_filters": True,
                "brand": "K",
                "sort_by": "completion_rate_pct",
                "sort_asc": True,
                "highlight": {
                    "field": "completion_rate_pct",
                    "op": "lt",
                    "value": 95,
                    "label": "完成率低于95%",
                    "tone": "warn",
                },
                "top_n": 5,
                "explanation": "筛选K品牌并高亮完成率低于95%的前5家门店",
            }
            return httpx.Response(
                200,
                json={
                    "model": "DeepSeek-V4.1-Flash-1214",
                    "choices": [{"message": {"content": json.dumps(fixed, ensure_ascii=False)}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 700, "completion_tokens": 200, "total_tokens": 900},
                },
            )
        # 第 3 次：模拟 LLM 返回越权 supervisor="徐晨波"，验证后端二次防越权强制拦截
        escalated = {
            "target_page": "overview",
            "reset_filters": True,
            "supervisor": "徐晨波",
            "sort_by": "sales_wan",
            "sort_asc": False,
            "explanation": "尝试切换至徐晨波",
        }
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4.1-Flash-1214",
                "choices": [{"message": {"content": json.dumps(escalated, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
            },
        )

    app.state.nl_view_service.llm_gateway = LLMGateway(
        settings=AppSettings(model_env="prod", strict_inner_model_only=True, private_api_key="sk-r07-inner-secret"),
        transport=httpx.MockTransport(_mock_nl_llm),
    )

    r_llm = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "看K品牌完成率低于95%前5家店", "current_page": "overview", "version_id": ver_id},
        headers=h_analyst,
    )
    assert r_llm.status_code == 200
    b_llm = r_llm.json()
    assert llm_calls == 2
    assert b_llm["parse_mode"] == "llm"
    assert b_llm["patch"]["brand"] == "K"
    assert b_llm["patch"]["top_n"] == 5
    assert b_llm["prompt_tokens"] == 1200
    assert b_llm["completion_tokens"] == 300
    assert b_llm["cost_rmb"] == "0.0048"

    # R07.1 成本控制回归：VIEWER 调用 /view-patch 自动走免费确定性解析，绝不触发付费 LLM 调用
    r_viewer_free = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "帮我看徐晨波的店", "current_page": "overview", "version_id": ver_id},
        headers=h_wang,
    )
    assert r_viewer_free.status_code == 200
    assert llm_calls == 2  # LLM 调用计数未增长
    assert r_viewer_free.json()["parse_mode"] == "deterministic"
    assert r_viewer_free.json()["cost_rmb"] == "0.0000"
    assert r_viewer_free.json()["scope_blocked"] is True
    assert r_viewer_free.json()["patch"]["supervisor"] == "王宇"

    # 受限 ANALYST 走 LLM 路径时，若 LLM 返回越权负责人仍被后端防越权强制拦截
    r_llm_esc = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "帮我看徐晨波的店", "current_page": "overview", "version_id": ver_id},
        headers=h_scoped_analyst,
    )
    assert r_llm_esc.status_code == 200
    assert llm_calls == 3
    assert r_llm_esc.json()["parse_mode"] == "llm"
    assert r_llm_esc.json()["scope_blocked"] is True
    assert r_llm_esc.json()["patch"]["supervisor"] == "王宇"

    # 审计日志含 NL_VIEW_PATCH、费用与东八区时间，零明文密钥
    logs = client.get("/api/v1/audit/logs?limit=20", headers=h_admin).json()["logs"]
    nl_logs = [lg for lg in logs if lg["action"] == "NL_VIEW_PATCH"]
    assert len(nl_logs) >= 2
    assert nl_logs[0]["created_at"].endswith("+08:00")
    assert "sk-r07-inner-secret" not in json.dumps(logs, ensure_ascii=False)

    # 4. 常用视角 CRUD、共享权限、跨用户删除隔离与北京时间序列化
    # VIEWER 不能发布共享视角 -> 403
    r_forbid_share = client.post(
        "/api/v1/views",
        json={
            "name": "试图共享视角",
            "page_key": "overview",
            "is_shared": True,
            "view_spec": {"supervisor": "王宇", "sort_by": "completion_rate_pct", "sort_asc": True},
        },
        headers=h_wang,
    )
    assert r_forbid_share.status_code == 403

    # VIEWER 可以保存个人视角 -> 201 + 北京时间
    r_wang_view = client.post(
        "/api/v1/views",
        json={
            "name": "王宇滞后店日常跟进",
            "page_key": "overview",
            "is_shared": False,
            "view_spec": {
                "supervisor": "王宇",
                "sort_by": "completion_rate_pct",
                "sort_asc": True,
                "highlight": {"field": "completion_rate_pct", "op": "lt", "value": 90, "label": "低于90%", "tone": "warn"},
                "top_n": 10,
            },
        },
        headers=h_wang,
    )
    assert r_wang_view.status_code == 201
    wang_view = r_wang_view.json()["view"]
    assert wang_view["is_shared"] is False
    assert wang_view["created_at"].endswith("+08:00")

    # ANALYST 发布共享视角 -> 201
    r_shared = client.post(
        "/api/v1/views",
        json={
            "name": "全区双商城重点店",
            "page_key": "online_sales",
            "is_shared": True,
            "view_spec": {"sort_by": "eeka_mall_sales_wan", "sort_asc": False, "top_n": 15},
        },
        headers=h_analyst,
    )
    assert r_shared.status_code == 201
    shared_view = r_shared.json()["view"]
    assert shared_view["is_shared"] is True

    # 隔离验证：sup_xu 看不到 sup_wang 的个人视角，但能看到团队共享视角
    xu_views = client.get("/api/v1/views", headers=h_xu).json()["views"]
    xu_ids = [v["id"] for v in xu_views]
    assert shared_view["id"] in xu_ids
    assert wang_view["id"] not in xu_ids

    # 跨用户越权修改/删除他人个人视角与共享视角均返回 403
    assert client.delete(f"/api/v1/views/{wang_view['id']}", headers=h_xu).status_code == 403
    assert client.put(f"/api/v1/views/{wang_view['id']}", json={"name": "篡改名"}, headers=h_xu).status_code == 403
    assert client.delete(f"/api/v1/views/{shared_view['id']}", headers=h_wang).status_code == 403

    # R07.1 行级范围校验：受限账号（仅王宇）禁止保存或修改指向越权负责人（徐晨波）的常用视角 -> 403
    r_forbid_scope_create = client.post(
        "/api/v1/views",
        json={
            "name": "越权保存徐晨波视角",
            "page_key": "overview",
            "is_shared": False,
            "view_spec": {"supervisor": "徐晨波", "sort_by": "completion_rate_pct", "sort_asc": True},
        },
        headers=h_wang,
    )
    assert r_forbid_scope_create.status_code == 403
    assert "王宇" in r_forbid_scope_create.json()["detail"]

    r_forbid_scope_upd = client.put(
        f"/api/v1/views/{wang_view['id']}",
        json={"view_spec": {"supervisor": "徐晨波", "sort_by": "completion_rate_pct", "sort_asc": True}},
        headers=h_wang,
    )
    assert r_forbid_scope_upd.status_code == 403
    assert "徐晨波" in r_forbid_scope_upd.json()["detail"]

    # 本人可更新并删除自己的个人视角；ADMIN 可管理团队共享视角
    r_upd_own = client.put(
        f"/api/v1/views/{wang_view['id']}",
        json={"name": "王宇滞后店跟进V2"},
        headers=h_wang,
    )
    assert r_upd_own.status_code == 200
    assert r_upd_own.json()["view"]["name"] == "王宇滞后店跟进V2"
    assert client.delete(f"/api/v1/views/{wang_view['id']}", headers=h_wang).status_code == 200

    r_admin_upd = client.put(
        f"/api/v1/views/{shared_view['id']}",
        json={"is_shared": False},
        headers=h_admin,
    )
    assert r_admin_upd.status_code == 200
    assert r_admin_upd.json()["view"]["is_shared"] is False


def test_r07_live_24_reports_nl_view_end_to_end(tmp_path: Path) -> None:
    """真机 24 表端到端：自然语言指令解析后直驱看板 API 重算，验证筛选与排序精准一致且零 PII。"""
    default_live = Path(r"E:\agent\5.数据分析\零售经营数据采集_2026-12_QY1201_20261224114904_2a0238")
    live_dir = Path(os.environ.get("RETAILINSIGHT_LIVE_BATCH_DIR", str(default_live)))
    if not (live_dir / "manifest.json").exists():
        pytest.skip("Live 24-report directory not present")

    settings = AppSettings(
        sqlite_db_path=str(tmp_path / "r07_live.db"),
        snapshots_dir=str(tmp_path / "snapshots"),
        pii_hash_salt="r07-live-salt",
        model_env="demo",
    )
    app = create_backend_app(
        settings=settings,
        llm_gateway=LLMGateway(settings=settings, env_overrides={}),
        master_key=generate_master_key(),
        jwt_secret="r07-live-jwt-secret-key-at-least-32-bytes!",
    )
    manifest = json.loads((live_dir / "manifest.json").read_text(encoding="utf-8"))
    zpath = tmp_path / "live24.zip"
    with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(live_dir / "manifest.json", "manifest.json")
        for item in manifest["reports"]:
            if item["status"] == "success":
                f = live_dir / item["filename"]
                if f.exists():
                    zf.write(f, item["filename"])

    ver = app.state.snapshot_service.ingest_uploaded_zip(
        zip_bytes=zpath.read_bytes(),
        filename="live24.zip",
        target_month="2026-12",
        area_code="QY1201",
        activate=True,
    )
    app.state.auth_service.ensure_user(
        username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST"
    )
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/login", json={"username": "analyst", "password": "AnalystPass#2026"}
    ).json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    # 1. 自然语言指令解析
    r_patch = client.post(
        "/api/v1/ai/view-patch",
        json={
            "query": "只看王宇负责的门店按完成率升序高亮完成率低于60%",
            "current_page": "overview",
            "version_id": ver["version_id"],
        },
        headers=hdr,
    )
    assert r_patch.status_code == 200
    pb = r_patch.json()
    assert pb["patch"]["supervisor"] == "王宇"
    assert pb["patch"]["sort_by"] == "completion_rate_pct"
    assert pb["patch"]["sort_asc"] is True
    assert pb["patch"]["highlight"]["value"] == 60.0

    # 2. 将解析后的 ViewPatchSpec 直接应用到确定性看板 API 重算
    r_ov = client.get(
        "/api/v1/dashboard/overview",
        params={
            "version_id": ver["version_id"],
            "supervisor": pb["patch"]["supervisor"],
            "sort_by": pb["patch"]["sort_by"],
            "sort_asc": str(pb["patch"]["sort_asc"]).lower(),
        },
        headers=hdr,
    )
    assert r_ov.status_code == 200
    rows = r_ov.json()["store_rows"]
    assert len(rows) >= 5
    assert all(r["supervisor"] == "王宇" for r in rows)
    rates = [r["completion_rate_pct"] for r in rows if r["completion_rate_pct"] is not None]
    assert rates == sorted(rates)
    # 严禁任何明文手机号出现在 NL 响应或视图数据中
    assert not re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", json.dumps(pb, ensure_ascii=False))
