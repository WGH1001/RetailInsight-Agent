# -*- coding: utf-8 -*-
"""R08 · 安全 AST 派生指标、自助列显隐/列序持久化、Excel 同步导出与 4411 券核销 / 周环比进度测试。"""
from __future__ import annotations

from decimal import Decimal
import io
import json
from pathlib import Path
import re

from fastapi.testclient import TestClient
import openpyxl
import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from core.ast_formula import (
    FormulaValidationError,
    evaluate_formula_decimal,
    validate_formula_expression,
)
from core.crypto import generate_master_key
from core.db_models import FactMemberSegmentORM, FactStoreDailySalesORM
from tests.test_r03_metrics_and_rules import _seed_version

_PHONE_RE = re.compile(r"(?<![0-9a-fA-F])1[3-9]\d{9}(?![0-9a-fA-F])")


def test_r08_safe_ast_formula_decimal_precision_zero_div_and_security() -> None:
    """校验安全 AST 白名单四则 Decimal 精算、除零/缺值安全返回 None 及全部恶意注入拦截。"""
    # 1. 合法白名单四则与 Decimal 精度（0.1 + 0.2 绝不产生 0.30000000000000004）
    refs = validate_formula_expression("(sales_wan - prior_wan) / prior_wan * 100", "overview")
    assert refs == ["sales_wan", "prior_wan"]

    row = {"sales_wan": 120.5, "prior_wan": 100.0, "target_wan": 150.0, "yoy_pct": None}
    assert evaluate_formula_decimal("sales_wan - prior_wan", row, page="overview", digits=2) == 20.5
    assert evaluate_formula_decimal("-sales_wan + target_wan", row, page="overview", digits=2) == 29.5
    assert evaluate_formula_decimal("0.1 + 0.2", row, page="overview", digits=2) == 0.3

    # 2. 除零与 None 操作数安全返回 None，绝不抛异常
    assert evaluate_formula_decimal("sales_wan / 0", row, page="overview", digits=2) is None
    assert evaluate_formula_decimal("sales_wan / (target_wan - target_wan)", row, page="overview", digits=2) is None
    assert evaluate_formula_decimal("yoy_pct + 10", row, page="overview", digits=2) is None

    # 3. 严格拦截恶意注入、函数调用、属性/下标访问、幂运算 DoS、布尔/字符串、跨页/非法列名、超长与超深
    malicious_cases = [
        "__import__('os').system('whoami')",
        "eval('1+1')",
        "exec('x=1')",
        "abs(sales_wan)",
        "sales_wan.__class__",
        "sales_wan.real",
        "sales_wan[0]",
        "2 ** 1000000",
        "(lambda x: x)(sales_wan)",
        "[x for x in [1, 2]]",
        "True + sales_wan",
        "'abc'",
        "unknown_metric + 1",
        "recharge_wan + 1",  # 属于 member_assets，不在 overview 白名单内
        "1 + " * 100 + "1",  # 超长/节点过多
        "1 + " * 15 + "sales_wan",  # 二元运算 AST 深度超限
        "(" * 20 + "sales_wan" + ")" * 20,  # 括号嵌套过深
    ]
    for expr in malicious_cases:
        with pytest.raises(FormulaValidationError):
            validate_formula_expression(expr, "overview")


def test_r08_layout_persistence_shared_rbac_derived_sort_and_excel_export(tmp_path: Path) -> None:
    """校验个人列显隐/列序、个人与共享派生列 RBAC、按派生列排序、Excel 同步导出与一键恢复默认。"""
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r08-unit-jwt-secret-key-at-least-32-bytes!",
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
    tok_analyst = client.post("/api/v1/auth/login", json={"username": "analyst", "password": "Password123!"}).json()["access_token"]
    tok_wang = client.post("/api/v1/auth/login", json={"username": "sup_wang", "password": "Password123!"}).json()["access_token"]
    h_analyst = {"Authorization": f"Bearer {tok_analyst}"}
    h_wang = {"Authorization": f"Bearer {tok_wang}"}

    # 1. 查询初始布局：校验 can_manage_shared 与变量目录
    r_init_a = client.get("/api/v1/report-layout", headers=h_analyst)
    assert r_init_a.status_code == 200
    assert r_init_a.json()["can_manage_shared"] is True
    assert any(c["key"] == "store_name" and c["locked"] is True for c in r_init_a.json()["builtin_columns"]["overview"])

    r_init_w = client.get("/api/v1/report-layout", headers=h_wang)
    assert r_init_w.status_code == 200
    assert r_init_w.json()["can_manage_shared"] is False

    # 2. 公式试算校验：合法公式返回样例且受 scope_supervisors 行级隔离；非法公式返回 422
    r_val_ok = client.post(
        "/api/v1/report-layout/validate-formula",
        json={"page": "overview", "expression": "sales_wan - prior_wan", "digits": 2, "version_id": ver_id},
        headers=h_wang,
    )
    assert r_val_ok.status_code == 200
    v_body = r_val_ok.json()
    assert v_body["valid"] is True
    assert v_body["referenced_columns"] == ["sales_wan", "prior_wan"]
    sample_stores = [s["store_name"] for s in v_body["samples"]]
    assert "沈阳测试A店K" in sample_stores
    assert "长春测试B店L" not in sample_stores  # 王宇不可越权试算徐晨波的门店

    r_val_bad = client.post(
        "/api/v1/report-layout/validate-formula",
        json={"page": "overview", "expression": "__import__('os').listdir('.')"},
        headers=h_analyst,
    )
    assert r_val_bad.status_code == 422

    # 输入模型严格 extra='forbid'
    r_extra = client.post(
        "/api/v1/report-layout/validate-formula",
        json={"page": "overview", "expression": "sales_wan", "injected": 1},
        headers=h_analyst,
    )
    assert r_extra.status_code == 422

    # 3. ANALYST 发布团队共享派生列；VIEWER 尝试发布共享列返回 403
    shared_col = {
        "key": "target_gap_wan",
        "label": "目标缺口",
        "expression": "target_wan - sales_wan",
        "unit": "万元",
        "digits": 2,
    }
    assert (
        client.put(
            "/api/v1/report-layout/shared",
            json={"page": "overview", "derived_columns": [shared_col]},
            headers=h_wang,
        ).status_code
        == 403
    )

    r_shared = client.put(
        "/api/v1/report-layout/shared",
        json={"page": "overview", "derived_columns": [shared_col]},
        headers=h_analyst,
    )
    assert r_shared.status_code == 200
    assert len(r_shared.json()["shared_derived"]["overview"]) == 1

    # 4. ANALYST 保存个人列显隐（尝试隐藏 store_name 自动被锁定忽略）、列序与个人派生列（含除零公式）
    r_upd = client.put(
        "/api/v1/report-layout",
        json={
            "page": "overview",
            "layout": {
                "hidden_columns": ["store_name", "brand", "biz_type"],
                "column_order": ["store_name", "sales_wan", "sales_delta_wan", "target_gap_wan", "supervisor"],
                "derived_columns": [
                    {
                        "key": "sales_delta_wan",
                        "label": "同比增减额",
                        "expression": "sales_wan - prior_wan",
                        "unit": "万元",
                        "digits": 2,
                    },
                    {
                        "key": "safe_zero_div",
                        "label": "安全除零列",
                        "expression": "sales_wan / (target_wan - target_wan)",
                        "unit": "%",
                        "digits": 2,
                    },
                ],
            },
        },
        headers=h_analyst,
    )
    assert r_upd.status_code == 200
    pers_ov = r_upd.json()["personal"]["overview"]
    assert "store_name" not in pers_ov["hidden_columns"]  # store_name 永久锁定不可隐藏
    assert set(pers_ov["hidden_columns"]) == {"brand", "biz_type"}
    eff_keys = [d["key"] for d in r_upd.json()["effective_derived"]["overview"]]
    assert eff_keys == ["target_gap_wan", "sales_delta_wan", "safe_zero_div"]

    # 5. 看板 API 自动计算全部共享+个人派生列，并支持按派生列升降序排序
    r_ov_asc = client.get(
        "/api/v1/dashboard/overview",
        params={"version_id": ver_id, "sort_by": "sales_delta_wan", "sort_asc": "true"},
        headers=h_analyst,
    )
    assert r_ov_asc.status_code == 200
    rows_asc = r_ov_asc.json()["store_rows"]
    assert len(rows_asc) == 2
    assert all("sales_delta_wan" in r and "target_gap_wan" in r for r in rows_asc)
    assert all(r["safe_zero_div"] is None for r in rows_asc)
    deltas = [r["sales_delta_wan"] for r in rows_asc]
    assert deltas == sorted(deltas)
    # 核验精确数值：沈阳测试A店K (sales=90, prior=80, target=100 -> delta=10, gap=10)
    row_a = next(r for r in rows_asc if r["store_name"] == "沈阳测试A店K")
    assert row_a["sales_delta_wan"] == 10.0
    assert row_a["target_gap_wan"] == 10.0

    # VIEWER 自动继承团队共享派生列 target_gap_wan（且仍受行级隔离）
    r_ov_w = client.get(f"/api/v1/dashboard/overview?version_id={ver_id}", headers=h_wang)
    assert r_ov_w.status_code == 200
    assert len(r_ov_w.json()["store_rows"]) == 1
    assert r_ov_w.json()["store_rows"][0]["target_gap_wan"] == 10.0

    # 6. Excel 导出同步生效自定义列显隐、列序与派生公式（零明文 PII）
    r_xlsx = client.get(f"/api/v1/dashboard/export-xlsx?page=overview&version_id={ver_id}", headers=h_analyst)
    assert r_xlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content), data_only=True)
    ws_detail = wb["单店明细"]
    hdrs = [ws_detail.cell(row=1, column=c).value for c in range(1, ws_detail.max_column + 1)]
    assert hdrs[0] == "店铺"
    assert "品牌" not in hdrs and "业态" not in hdrs
    assert "同比增减额(万元)" in hdrs
    assert "目标缺口(万元)" in hdrs
    assert "安全除零列(%)" in hdrs
    # 校验自定义列序：达成(万) -> 同比增减额(万元) -> 目标缺口(万元) -> 运营负责人
    assert hdrs.index("达成(万)") < hdrs.index("同比增减额(万元)") < hdrs.index("目标缺口(万元)") < hdrs.index("运营负责人")
    # 安全除零列在 Excel 中显示 "—"
    zero_col_idx = hdrs.index("安全除零列(%)") + 1
    assert ws_detail.cell(row=2, column=zero_col_idx).value == "—"
    # Sheet 3 口径表包含派生指标公式说明
    notes_txt = "\n".join(str(cell.value or "") for row in wb["指标口径与勾稽说明"].iter_rows() for cell in row)
    assert "sales_wan - prior_wan" in notes_txt
    assert "target_wan - sales_wan" in notes_txt
    wb.close()

    # 7. 一键恢复个人默认布局（保留团队共享派生列）
    r_reset = client.post("/api/v1/report-layout/reset", json={"page": "overview"}, headers=h_analyst)
    assert r_reset.status_code == 200
    assert r_reset.json()["personal"]["overview"]["hidden_columns"] == []
    assert r_reset.json()["personal"]["overview"]["derived_columns"] == []
    assert len(r_reset.json()["shared_derived"]["overview"]) == 1


def test_r08_weekly_wow_and_coupon_4411_deterministic_with_scope_isolation(tmp_path: Path) -> None:
    """校验周环比进度与 4411 券核销卡片 100% 确定性精算、分母为 0 安全及行级运营负责人隔离。"""
    cfg, engine, ver_id = _seed_version(tmp_path)

    # 写入跨越 3 个自然周（15 天：2026-12-01 ~ 2026-12-15）的日销售与 4411 券核销切片
    with Session(engine) as session:
        session.execute(delete(FactStoreDailySalesORM).where(FactStoreDailySalesORM.version_id == ver_id))
        # 沈阳测试A店K (王宇)：每天 10000 元 (1万)，前 7 天(12/02~12/08)=7万，近 7 天(12/09~12/15)=14万 (每天2万) -> 环比 +100%
        # 长春测试B店L (徐晨波)：每天 5000 元 (0.5万)，用于验证行级隔离
        for day in range(1, 16):
            dt = f"2026-12-{day:02d}"
            a_pos = Decimal("20000.00") if day >= 9 else Decimal("10000.00")
            session.add(
                FactStoreDailySalesORM(
                    version_id=ver_id,
                    period_type="current",
                    sale_date=dt,
                    store_name="沈阳测试A店K",
                    channel_group="pos",
                    sales_yuan=str(a_pos),
                    sales_qty=5,
                )
            )
            session.add(
                FactStoreDailySalesORM(
                    version_id=ver_id,
                    period_type="current",
                    sale_date=dt,
                    store_name="长春测试B店L",
                    channel_group="eeka_mall",
                    sales_yuan="5000.00",
                    sales_qty=2,
                )
            )

        session.add_all(
            [
                FactMemberSegmentORM(
                    version_id=ver_id,
                    store_name="沈阳测试A店K",
                    segment_type="coupon_4411",
                    segment_key="生日券",
                    member_cnt=40,
                    buyer_cnt=200000,  # 2000.00元 = 0.20万
                    contrib_yuan="20000.00",  # 2.00万 -> 撬动 10.00 倍
                    prior_member_cnt=20,
                    prior_buyer_cnt=100000,
                    prior_contrib_yuan="10000.00",  # 同比 +100%
                ),
                FactMemberSegmentORM(
                    version_id=ver_id,
                    store_name="长春测试B店L",
                    segment_type="coupon_4411",
                    segment_key="积分现金券",
                    member_cnt=60,
                    buyer_cnt=0,  # 测试用券金额为 0 时撬动倍数安全返回 None
                    contrib_yuan="30000.00",
                    prior_member_cnt=0,
                    prior_buyer_cnt=0,
                    prior_contrib_yuan="0.00",
                ),
            ]
        )
        session.commit()

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r08-cards-jwt-secret-key-at-least-32-bytes!",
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
    tok_admin = client.post("/api/v1/auth/login", json={"username": "admin", "password": "Password123!"}).json()["access_token"]
    tok_wang = client.post("/api/v1/auth/login", json={"username": "sup_wang", "password": "Password123!"}).json()["access_token"]
    h_admin = {"Authorization": f"Bearer {tok_admin}"}
    h_wang = {"Authorization": f"Bearer {tok_wang}"}

    # 1. 王宇视角：仅聚合沈阳测试A店K -> 近7天(12/09~12/15)=14万 vs 前7天(12/02~12/08)=7万 -> wow_pct=+100%
    p1_w = client.get(f"/api/v1/dashboard/overview?version_id={ver_id}", headers=h_wang).json()
    wow_w = p1_w["weekly_wow"]
    assert wow_w["has_data"] is True
    assert wow_w["recent_7d"]["recent_range"] == "12/09~12/15"
    assert wow_w["recent_7d"]["prev_range"] == "12/02~12/08"
    assert wow_w["recent_7d"]["recent_sales_wan"] == 14.0
    assert wow_w["recent_7d"]["prev_sales_wan"] == 7.0
    assert wow_w["recent_7d"]["wow_pct"] == 100.0
    assert len(wow_w["weeks"]) == 3
    assert wow_w["weeks"][0]["wow_pct"] is None

    # 全区视角包含长春测试B店L（每天 +0.5万，近7天=17.5万，前7天=10.5万）
    p1_a = client.get(f"/api/v1/dashboard/overview?version_id={ver_id}", headers=h_admin).json()
    assert p1_a["weekly_wow"]["recent_7d"]["recent_sales_wan"] == 17.5
    assert p1_a["weekly_wow"]["recent_7d"]["prev_sales_wan"] == 10.5

    # 2. 4411 券核销：全区含 2 类券（100张，带动 5.0万），积分现金券用券为 0 时撬动倍数为 None
    p4_a = client.get(f"/api/v1/dashboard/member-assets?version_id={ver_id}", headers=h_admin).json()
    cr_a = p4_a["coupon_redemption"]
    assert cr_a["has_data"] is True
    assert cr_a["total_redeemed_cnt"] == 100
    assert cr_a["total_driven_sales_wan"] == 5.0
    assert cr_a["active_store_cnt"] == 2
    cat_map_a = {c["category"]: c for c in cr_a["categories"]}
    assert cat_map_a["生日券"]["leverage_ratio"] == 10.0
    assert cat_map_a["生日券"]["driven_yoy_pct"] == 100.0
    assert cat_map_a["积分现金券"]["leverage_ratio"] is None
    assert cat_map_a["积分现金券"]["driven_yoy_pct"] is None

    # 王宇视角：行级隔离仅见沈阳测试A店K的生日券（40张、2.0万），绝不泄露徐晨波的积分现金券
    p4_w = client.get(f"/api/v1/dashboard/member-assets?version_id={ver_id}", headers=h_wang).json()
    cr_w = p4_w["coupon_redemption"]
    assert cr_w["total_redeemed_cnt"] == 40
    assert cr_w["total_driven_sales_wan"] == 2.0
    assert [c["category"] for c in cr_w["categories"]] == ["生日券"]


def test_r08_live_24_reports_weekly_wow_coupon_4411_and_backfill(live_24_db_copy) -> None:
    """真机 24 表端到端：核验周环比进度、4411 券核销（3988张 / 278.14万 / 7类别）、旧快照按需补刷与派生列导出。"""
    cfg, engine, ver_id, _template = live_24_db_copy
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r08-live-jwt-secret-key-at-least-32-bytes!",
    )
    app.state.auth_service.ensure_user(
        username="analyst", display_name="分析师", password="Password123!", role="ANALYST"
    )
    client = TestClient(app)
    tok = client.post("/api/v1/auth/login", json={"username": "analyst", "password": "Password123!"}).json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    # 1. 第 1 页周环比进度：2026-12-01~23 覆盖 4 个自然周，近 7 天 12/17~12/23 vs 前 7 天 12/10~12/16
    p1 = client.get(f"/api/v1/dashboard/overview?version_id={ver_id}", headers=hdr).json()
    wow = p1["weekly_wow"]
    assert wow["has_data"] is True
    assert wow["recent_7d"]["recent_range"] == "12/17~12/23"
    assert wow["recent_7d"]["prev_range"] == "12/10~12/16"
    assert wow["recent_7d"]["recent_days"] == 7
    assert wow["recent_7d"]["prev_days"] == 7
    assert wow["recent_7d"]["wow_pct"] is not None
    assert len(wow["weeks"]) == 4
    weeks_sum = sum(Decimal(str(w["sales_wan"])) for w in wow["weeks"])
    assert abs(weeks_sum - Decimal("1757.38")) <= Decimal("0.05")

    # 2. 第 4 页 4411 券核销：3,988 张、278.14 万元带动、7 个券类别
    p4 = client.get(f"/api/v1/dashboard/member-assets?version_id={ver_id}", headers=hdr).json()
    cr = p4["coupon_redemption"]
    assert cr["has_data"] is True
    assert cr["total_redeemed_cnt"] == 3988
    assert cr["total_driven_sales_wan"] == 278.14
    assert len(cr["categories"]) == 7
    assert cr["leverage_ratio"] is not None and cr["leverage_ratio"] > 0
    assert not _PHONE_RE.search(json.dumps(cr, ensure_ascii=False))

    # 3. 模拟 R08 之前旧快照（清空 coupon_4411 切片后请求第 4 页，应自动按需补刷回 3,988 张）
    with Session(engine) as session:
        session.execute(
            delete(FactMemberSegmentORM).where(
                FactMemberSegmentORM.version_id == ver_id,
                FactMemberSegmentORM.segment_type == "coupon_4411",
            )
        )
        session.commit()
    p4_backfilled = client.get(f"/api/v1/dashboard/member-assets?version_id={ver_id}", headers=hdr).json()
    assert p4_backfilled["coupon_redemption"]["total_redeemed_cnt"] == 3988
    assert p4_backfilled["coupon_redemption"]["total_driven_sales_wan"] == 278.14

    # 4. 在真机第 4 页配置派生列「储值净流入」并导出 Excel，校验派生列与 4411 汇总均正确落表且零 PII
    r_lay = client.put(
        "/api/v1/report-layout",
        json={
            "page": "member_assets",
            "layout": {
                "hidden_columns": [],
                "column_order": [],
                "derived_columns": [
                    {
                        "key": "recharge_net_wan",
                        "label": "储值净流入",
                        "expression": "recharge_wan - pickup_wan",
                        "unit": "万元",
                        "digits": 2,
                    }
                ],
            },
        },
        headers=hdr,
    )
    assert r_lay.status_code == 200
    r_xlsx = client.get(f"/api/v1/dashboard/export-xlsx?page=member_assets&version_id={ver_id}", headers=hdr)
    assert r_xlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content), data_only=True)
    ws_detail = wb["单店明细"]
    detail_hdrs = [ws_detail.cell(row=1, column=c).value for c in range(1, ws_detail.max_column + 1)]
    assert "储值净流入(万元)" in detail_hdrs
    summary_txt = "\n".join(str(cell.value or "") for row in wb["汇总与结构"].iter_rows() for cell in row)
    assert "券核销统计与类别分布（4411）" in summary_txt
    assert "生日券" in summary_txt
    all_txt = "\n".join(
        str(cell.value or "") for ws in wb.worksheets for row in ws.iter_rows() for cell in row
    )
    assert not _PHONE_RE.search(all_txt)
    wb.close()
