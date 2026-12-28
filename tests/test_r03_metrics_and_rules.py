# -*- coding: utf-8 -*-
"""R03 · 离线合成单元测试（Decimal 精算、加权比率反平均、分母零安全、口径切换、规则覆写与 RBAC/行级权限）。"""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import create_backend_app
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import DatasetVersionORM, init_database
from core.etl_pipeline import RetailEtlPipeline
from core.metrics_engine import DashboardFilter, MetricsEngine
from core.parsers.models import ParsedReportResult
from core.rules_store import RuleProfileConfig, RuleStore, StoreOverrideRule
from core.settings import AppSettings
from sqlalchemy.orm import Session


def _make_synthetic_parsed() -> dict[str, ParsedReportResult]:
    """构造 3 家测试门店（含 L 品牌合并、撤店零分母、加权比率反平均、13 类 EC 邀约）。"""
    r_2101_store = ParsedReportResult(
        report_key="bi_2101_store_current",
        filename="2101_store.xlsx",
        sha256="a" * 64,
        row_count=3,
        records=(
            {
                "store_name": "沈阳测试A店K",
                "store_code": "S001",
                "supervisor": "王宇",
                "team_name": "东北KR组",
                "biz_type": "购物中心",
                "store_level": "甲",
                "combo_type": "K独立店",
                "target_wan": Decimal("100"),
                "sales_wan": Decimal("90"),
                "prior_wan": Decimal("80"),
                "target_yuan": Decimal("1000000.00"),
                "sales_yuan": Decimal("900000.00"),
                "prior_yuan": Decimal("800000.00"),
            },
            {
                "store_name": "长春测试B店L",
                "store_code": "S002",
                "supervisor": "徐晨波",
                "team_name": "东北N组",
                "biz_type": "百货店",
                "store_level": "乙",
                "combo_type": "L独立店",
                "target_wan": Decimal("10"),
                "sales_wan": Decimal("10"),
                "prior_wan": Decimal("20"),
                "target_yuan": Decimal("100000.00"),
                "sales_yuan": Decimal("100000.00"),
                "prior_yuan": Decimal("200000.00"),
            },
            {
                "store_name": "大连零分母C店-撤",
                "store_code": "S003",
                "supervisor": "王宇",
                "team_name": "",
                "biz_type": "其它",
                "store_level": "",
                "combo_type": "",
                "target_wan": Decimal("0"),
                "sales_wan": Decimal("0"),
                "prior_wan": Decimal("10"),
                "target_yuan": Decimal("0.00"),
                "sales_yuan": Decimal("0.00"),
                "prior_yuan": Decimal("100000.00"),
            },
        ),
        reconciliation={"sum_sales_wan": "100.000000"},
    )

    r_2106_cur = ParsedReportResult(
        report_key="bi_2106_current",
        filename="2106_cur.xlsx",
        sha256="b" * 64,
        row_count=4,
        records=(
            {"sale_date": "2026-12-01", "store_name": "沈阳测试A店K", "channel_group": "pos", "sales_qty": 200, "sales_yuan": Decimal("800000.00")},
            {"sale_date": "2026-12-01", "store_name": "沈阳测试A店K", "channel_group": "eeka_mall", "sales_qty": 20, "sales_yuan": Decimal("60000.00")},
            {"sale_date": "2026-12-02", "store_name": "沈阳测试A店K", "channel_group": "brand_mall", "sales_qty": 10, "sales_yuan": Decimal("40000.00")},
            {"sale_date": "2026-12-02", "store_name": "长春测试B店L", "channel_group": "pos", "sales_qty": 50, "sales_yuan": Decimal("100000.00")},
        ),
        reconciliation={"total_sales_wan": "100.000000"},
    )

    r_2106_pri = ParsedReportResult(
        report_key="bi_2106_prior",
        filename="2106_pri.xlsx",
        sha256="c" * 64,
        row_count=2,
        records=(
            {"sale_date": "2025-12-01", "store_name": "沈阳测试A店K", "channel_group": "eeka_mall", "sales_qty": 10, "sales_yuan": Decimal("50000.00")},
            {"sale_date": "2025-12-02", "store_name": "长春测试B店L", "channel_group": "pos", "sales_qty": 40, "sales_yuan": Decimal("150000.00")},
        ),
    )

    r_4204 = ParsedReportResult(
        report_key="bi_4204_current",
        filename="4204.xlsx",
        sha256="d" * 64,
        row_count=2,
        records=(
            {
                "store_name": "沈阳测试A店K",
                "target_yuan": Decimal("1000000.00"),
                "sales_yuan": Decimal("900000.00"),
                "prior_sales_yuan": Decimal("750000.00"),
                "orders_cnt": 200,
                "prior_orders_cnt": 150,
                "units_cnt": 450,
                "prior_units_cnt": 300,
                "big_order_cnt": 30,
                "prior_big_order_cnt": 20,
                "four_plus_rate": Decimal("0.20"),
                "prior_four_plus_rate": Decimal("0.10"),
                "new_cust_sales_yuan": Decimal("180000.00"),
                "prior_new_cust_sales_yuan": Decimal("150000.00"),
                "old_cust_sales_yuan": Decimal("720000.00"),
                "prior_old_cust_sales_yuan": Decimal("600000.00"),
            },
            {
                "store_name": "长春测试B店L",
                "target_yuan": Decimal("100000.00"),
                "sales_yuan": Decimal("100000.00"),
                "prior_sales_yuan": Decimal("150000.00"),
                "orders_cnt": 50,
                "prior_orders_cnt": 50,
                "units_cnt": 100,
                "prior_units_cnt": 100,
                "big_order_cnt": 5,
                "prior_big_order_cnt": 5,
                "four_plus_rate": Decimal("0.10"),
                "prior_four_plus_rate": Decimal("0.10"),
                "new_cust_sales_yuan": Decimal("20000.00"),
                "prior_new_cust_sales_yuan": Decimal("30000.00"),
                "old_cust_sales_yuan": Decimal("80000.00"),
                "prior_old_cust_sales_yuan": Decimal("120000.00"),
            },
        ),
    )

    r_4105 = ParsedReportResult(
        report_key="bi_4105_current",
        filename="4105.xlsx",
        sha256="e" * 64,
        row_count=2,
        records=(
            {"store_name": "沈阳测试A店K", "new_member_paid_cnt": 100, "wecom_added_cum_cnt": 80, "wecom_added_period_cnt": 60},
            {"store_name": "长春测试B店L", "new_member_paid_cnt": 20, "wecom_added_cum_cnt": 10, "wecom_added_period_cnt": 5},
        ),
    )

    r_ec_mom = ParsedReportResult(
        report_key="ec_moment_current",
        filename="ec_mom.xlsx",
        sha256="f" * 64,
        row_count=2,
        records=(
            {"store_name": "沈阳测试A店K", "is_eligible": True, "is_sent": True},
            {"store_name": "沈阳测试A店K", "is_eligible": True, "is_sent": False},
        ),
    )

    r_ec_task = ParsedReportResult(
        report_key="ec_task_store_current",
        filename="ec_task.xlsx",
        sha256="1" * 64,
        row_count=2,
        records=(
            {"store_name": "沈阳测试A店K", "task_name": "金卡_常规", "target_cnt": 100, "maintained_cnt": 80, "repurchase_amt_yuan": Decimal("10000")},
            {"store_name": "沈阳测试A店K", "task_name": "银卡_拓展邀约", "target_cnt": 100, "maintained_cnt": 20, "repurchase_amt_yuan": Decimal("5000")},
        ),
    )

    r_4104 = ParsedReportResult(
        report_key="bi_4104_current",
        filename="4104.xlsx",
        sha256="2" * 64,
        row_count=2,
        records=(
            {"store_name": "沈阳测试A店K", "card_tier": "黑金卡", "member_cnt": 50},
            {"store_name": "沈阳测试A店K", "card_tier": "金卡", "member_cnt": 150},
        ),
        extra_tables={"birthday": ({"store_name": "沈阳测试A店K", "is_birthday_month": True, "member_cnt": 40},)},
    )

    r_4113_cur = ParsedReportResult(
        report_key="bi_4113_current",
        filename="4113_cur.xlsx",
        sha256="3" * 64,
        row_count=2,
        records=(
            {"store_name": "沈阳测试A店K", "card_tier": "黑金卡", "sales_yuan": Decimal("300000.00")},
            {"store_name": "沈阳测试A店K", "card_tier": "金卡", "sales_yuan": Decimal("200000.00")},
        ),
    )
    r_4113_pri = ParsedReportResult(
        report_key="bi_4113_prior",
        filename="4113_pri.xlsx",
        sha256="4" * 64,
        row_count=1,
        records=({"store_name": "沈阳测试A店K", "card_tier": "黑金卡", "sales_yuan": Decimal("200000.00")},),
    )

    r_4302_cur = ParsedReportResult(
        report_key="bi_4302_current",
        filename="4302_cur.xlsx",
        sha256="5" * 64,
        row_count=1,
        records=(
            {
                "store_name": "沈阳测试A店K",
                "gold_plus_base": 200,
                "gold_plus_buy": 40,
                "gold_plus_amt_yuan": Decimal("400000.00"),
                "birthday_base": 25,
                "birthday_buy": 5,
                "birthday_amt_yuan": Decimal("50000.00"),
                "6A_base": 100,
                "6A_buy": 30,
                "6A_amt_yuan": Decimal("300000.00"),
                "6B_base": 50,
                "6B_buy": 5,
                "6B_amt_yuan": Decimal("40000.00"),
                "6C_base": 50,
                "6C_buy": 5,
                "6C_amt_yuan": Decimal("30000.00"),
                "invalid_400plus_base": 400,
                "invalid_400plus_buy": 2,
                "invalid_400plus_amt_yuan": Decimal("10000.00"),
            },
        ),
    )

    r_4404 = ParsedReportResult(
        report_key="bi_4404_current",
        filename="4404.xlsx",
        sha256="6" * 64,
        row_count=1,
        records=(
            {
                "store_name": "沈阳测试A店K",
                "discount_principal_yuan": Decimal("0.00"),
                "principal_yuan": Decimal("200000.00"),
                "prior_principal_yuan": Decimal("100000.00"),
            },
        ),
        extra_tables={
            "balance_by_member": (
                {"store_name": "沈阳测试A店K", "is_void": False, "principal_balance_yuan": Decimal("350000.00")},
            ),
            "cs_consumption": (
                {"store_name": "沈阳测试A店K", "principal_change_yuan": Decimal("-120000.00")},
            ),
        },
    )

    r_pos = ParsedReportResult(
        report_key="pos_recharge_current",
        filename="pos.xls",
        sha256="7" * 64,
        row_count=1,
        records=({"store_name": "沈阳测试A店K", "pickup_yuan": Decimal("180000.00")},),
    )

    r_4115 = ParsedReportResult(
        report_key="bi_4115_current",
        filename="4115.xlsx",
        sha256="8" * 64,
        row_count=1,
        records=({"store_name": "沈阳测试A店K", "points": 100000},),
        extra_tables={
            "points_deduct": (
                {"store_name": "沈阳测试A店K", "points": 75000, "is_consumption_use": True},
                {"store_name": "沈阳测试A店K", "points": 15000, "is_consumption_use": False},
            )
        },
    )

    r_4406 = ParsedReportResult(
        report_key="bi_4406_current",
        filename="4406.xlsx",
        sha256="9" * 64,
        row_count=1,
        records=(
            {
                "store_name": "沈阳测试A店K",
                "opening_stock": 100,
                "closing_stock": 80,
                "redeemed_cnt": 20,
                "gift_order_cnt": 15,
                "store_net_order_cnt": 150,
                "driven_sales_yuan": Decimal("150000.00"),
                "store_sales_yuan": Decimal("900000.00"),
            },
        ),
    )

    r_4407 = ParsedReportResult(
        report_key="bi_4407_current",
        filename="4407.xlsx",
        sha256="0" * 64,
        row_count=2,
        records=(
            {"store_name": "沈阳测试A店K", "has_gift": True, "has_purchase": True, "is_gold_plus": True, "driven_sales_yuan": Decimal("120000.00")},
            {"store_name": "沈阳测试A店K", "has_gift": True, "has_purchase": False, "is_gold_plus": False, "driven_sales_yuan": Decimal("0.00")},
        ),
    )

    return {
        "bi_2101_store_current": r_2101_store,
        "bi_2106_current": r_2106_cur,
        "bi_2106_prior": r_2106_pri,
        "bi_4204_current": r_4204,
        "bi_4105_current": r_4105,
        "ec_moment_current": r_ec_mom,
        "ec_task_store_current": r_ec_task,
        "bi_4104_current": r_4104,
        "bi_4113_current": r_4113_cur,
        "bi_4113_prior": r_4113_pri,
        "bi_4302_current": r_4302_cur,
        "bi_4404_current": r_4404,
        "pos_recharge_current": r_pos,
        "bi_4115_current": r_4115,
        "bi_4406_current": r_4406,
        "bi_4407_current": r_4407,
    }


def _seed_version(tmp_path: Path) -> tuple[AppSettings, object, str]:
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "r03.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    ver_id = "ver_synth_001"
    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=ver_id,
                title="合成测试快照",
                source_type="upload",
                target_month="2026-12",
                period_start="2026-12-01",
                period_end="2026-12-02",
                area_code="QY1201",
                status="ready",
                is_active=True,
                snapshot_dir=str(tmp_path / "snaps" / ver_id / "raw"),
                reconciliation_json=json.dumps({"all_passed": True}, ensure_ascii=False),
            )
        )
        session.commit()
    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    mat = etl.materialize_version(ver_id, parsed_reports=_make_synthetic_parsed(), force=True)
    assert mat.store_count == 3
    assert mat.daily_row_count == 6
    return cfg, engine, ver_id


def test_weighted_ratios_zero_denominator_brand_merge_and_caliber_switches(tmp_path: Path) -> None:
    cfg, engine, ver_id = _seed_version(tmp_path)
    rule_store = RuleStore(engine=engine)
    metrics = MetricsEngine(engine=engine, settings=cfg, rule_store=rule_store)

    # 1. 第 1 页：加权完成率反平均校验（(90+10)/(100+10)=90.91%，非 (90%+100%)/2=95%）
    ov = metrics.get_overview(DashboardFilter(version_id=ver_id, hide_closed_zero=False))
    assert ov["kpis"]["sales"]["achieved_wan_exact"] == "100.000000"
    assert ov["kpis"]["completion"]["rate_pct"] == 90.91
    # 2101 同期 = 80+20+10 = 110 万；同比 = (100-110)/110 = -9.09%
    assert ov["kpis"]["prior_sales"]["source"] == "2101"
    assert ov["kpis"]["prior_sales"]["prior_wan"] == 110.0
    assert ov["kpis"]["sales"]["yoy_pct"] == -9.09
    # 品牌 L 并入 N；品牌排名按完成率降序（N 100% 排在 K 90% 之前）
    brand_ranks = ov["rankings"]["brand"]
    assert [b["key"] for b in brand_ranks] == ["N", "K"]
    assert brand_ranks[0]["completion_rate_pct"] == 100.0
    assert brand_ranks[1]["completion_rate_pct"] == 90.0
    # 零分母撤店：所有比率必须为 None
    zero_row = next(r for r in ov["store_rows"] if r["store_name"] == "大连零分母C店-撤")
    assert zero_row["completion_rate_pct"] is None
    assert zero_row["atv_yuan"] is None
    assert zero_row["four_plus_rate_pct"] is None

    # 2. 切换口径：4204 同期（75+15=90万）+ 企微期间新加 + 全部 EC 邀约任务 + CS 提货 + 4104 全量生日 + 单店督导覆写
    alt_rule = RuleProfileConfig(
        store_overrides={"长春测试B店L": StoreOverrideRule(supervisor="王宇")},
        caliber={
            "prior_sales_source": "4204",
            "wecom_mode": "period_new",
            "birthday_source": "4104_all",
            "recharge_pickup_source": "cs_card",
            "points_digestion_mode": "total_deduct_over_gain",
            "ec_invite_task_names": [],  # 空列表 = 全部任务（100+100=200目标，80+20=100维护 -> 50%）
        },
    )
    ov_alt = metrics.get_overview(DashboardFilter(version_id=ver_id, rule_override=alt_rule))
    assert ov_alt["kpis"]["prior_sales"]["source"] == "4204"
    assert ov_alt["kpis"]["prior_sales"]["prior_wan"] == 90.0
    assert ov_alt["kpis"]["sales"]["yoy_pct"] == 11.11
    # 覆写后全部 3 店均归属王宇
    assert [s["key"] for s in ov_alt["rankings"]["supervisor"]] == ["王宇"]

    # 3. 第 2 页：默认核心 6 类（80/100=80%）vs 全量（100/200=50%）；双商城拆分占比
    on_def = metrics.get_online_sales(DashboardFilter(version_id=ver_id))
    assert on_def["kpis"]["mall_sales"]["total_wan"] == 10.0
    assert on_def["kpis"]["mall_sales"]["share_of_total_sales_pct"] == 10.0
    assert on_def["kpis"]["mall_sales"]["yoy_pct"] == 100.0  # 10万 vs 5万
    assert on_def["kpis"]["wecom"]["cumulative_rate_pct"] == 75.0  # (80+10)/(100+20)
    assert on_def["kpis"]["wecom"]["period_rate_pct"] == 54.17  # (60+5)/120
    assert on_def["kpis"]["invite_maintenance"]["rate_pct"] == 80.0

    on_alt = metrics.get_online_sales(DashboardFilter(version_id=ver_id, rule_override=alt_rule))
    assert on_alt["kpis"]["wecom"]["active_rate_pct"] == 54.17
    assert on_alt["kpis"]["invite_maintenance"]["rate_pct"] == 50.0

    # 4. 第 3 页：全量会员、金卡生日透明留空 None、生日口径默认 4302 有效休眠（25）可切 4104 全量（40）
    ms_def = metrics.get_member_structure(DashboardFilter(version_id=ver_id))
    assert ms_def["kpis"]["total_members"]["count"] == 200
    assert ms_def["kpis"]["birthday"]["source"] == "4302_active_dormant"
    assert ms_def["kpis"]["birthday"]["count"] == 25
    assert ms_def["kpis"]["birthday"]["gold_birthday_count"] is None
    assert len(ms_def["duration_distribution"]) == 4

    ms_alt = metrics.get_member_structure(DashboardFilter(version_id=ver_id, rule_override=alt_rule))
    assert ms_alt["kpis"]["birthday"]["source"] == "4104_all"
    assert ms_alt["kpis"]["birthday"]["count"] == 40

    # 5. 第 4 页：积分消化率（75% 默认 vs 90% 全扣减）、POS(18万) vs CS(12万) 提货、礼品核销与金卡+参考标注
    ma_def = metrics.get_member_assets(DashboardFilter(version_id=ver_id))
    assert ma_def["kpis"]["pickup"]["amount_wan"] == 18.0
    assert ma_def["kpis"]["points_digestion"]["rate_pct"] == 75.0
    assert ma_def["gift_redemption"]["conversion_rate_pct"] == 50.0  # 1/2
    assert ma_def["gold_birthday_gift"]["is_reference_caliber"] is True
    assert ma_def["gold_birthday_gift"]["conversion_rate_pct"] == 100.0  # 1/1

    ma_alt = metrics.get_member_assets(DashboardFilter(version_id=ver_id, rule_override=alt_rule))
    assert ma_alt["kpis"]["pickup"]["amount_wan"] == 12.0
    assert ma_alt["kpis"]["points_digestion"]["rate_pct"] == 90.0


def test_dashboard_rest_apis_rbac_and_supervisor_row_scope(tmp_path: Path) -> None:
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r03-unit-test-jwt-secret-key-32bytes!!",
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

    def _login(u: str) -> dict[str, str]:
        r = client.post("/api/v1/auth/login", json={"username": u, "password": "Password123!"})
        assert r.status_code == 200
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    h_admin = _login("admin")
    h_analyst = _login("analyst")
    h_wang = _login("sup_wang")

    # 未登录 401
    assert client.get("/api/v1/dashboard/overview").status_code == 401

    # 管理员查看全区：达成 100 万，2 个非零门店
    r_ov = client.get("/api/v1/dashboard/overview", headers=h_admin)
    assert r_ov.status_code == 200
    assert r_ov.json()["kpis"]["sales"]["achieved_wan"] == 100.0

    # 行级运营负责人隔离：王宇仅能看到自己的店（90 万），无法下钻徐晨波的店（404）
    r_w_flt = client.get("/api/v1/dashboard/filters", headers=h_wang)
    assert r_w_flt.status_code == 200
    assert r_w_flt.json()["options"]["supervisors"] == ["王宇"]

    r_w_ov = client.get("/api/v1/dashboard/overview", headers=h_wang)
    assert r_w_ov.status_code == 200
    assert r_w_ov.json()["kpis"]["sales"]["achieved_wan"] == 90.0

    assert client.get("/api/v1/dashboard/stores/沈阳测试A店K", headers=h_wang).status_code == 200
    assert client.get("/api/v1/dashboard/stores/长春测试B店L", headers=h_wang).status_code == 404

    # 其余 3 页路由全部 200
    assert client.get("/api/v1/dashboard/online-sales", headers=h_admin).status_code == 200
    assert client.get("/api/v1/dashboard/member-structure", headers=h_admin).status_code == 200
    assert client.get("/api/v1/dashboard/member-assets", headers=h_admin).status_code == 200

    # 规则读写与 RBAC：VIEWER 不可写（403），ANALYST 可更新但不可 reset（403），ADMIN 可 reset
    r_rule = client.get("/api/v1/rules/active", headers=h_wang)
    assert r_rule.status_code == 200
    rule_cfg = r_rule.json()["rule"]["config"]
    rule_cfg["caliber"]["prior_sales_source"] = "4204"

    assert client.put("/api/v1/rules/active", json={"config": rule_cfg}, headers=h_wang).status_code == 403
    r_upd = client.put(
        "/api/v1/rules/active",
        json={"name": "切4204同期", "config": rule_cfg},
        headers=h_analyst,
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["rule"]["config"]["caliber"]["prior_sales_source"] == "4204"
    # 更新后直接生效于看板 API
    assert client.get("/api/v1/dashboard/overview", headers=h_admin).json()["kpis"]["prior_sales"]["prior_wan"] == 90.0

    assert client.post("/api/v1/rules/reset", headers=h_analyst).status_code == 403
    r_rst = client.post("/api/v1/rules/reset", headers=h_admin)
    assert r_rst.status_code == 200
    assert r_rst.json()["rule"]["config"]["caliber"]["prior_sales_source"] == "2101"
