# -*- coding: utf-8 -*-
"""R10.5 · 会员资产页「年度累计充值/提货（YTD）」与「4409 券发放核销效率」模块专项回归测试。

覆盖清单：
1. `bi_4409_current` 目录可选标记、文件名识别、双行表头解析（含核销率干扰列/当前vs累计优先级/汇总行剥离/区域过滤）与 Decimal 汇总核对
2. `coupon_4409` / `coupon_4409_amt` 复用 FactMemberSegmentORM 零改表物化、按需补刷防重复扫盘、除零安全返回 None 与按门店/运营负责人行级隔离
3. 年度累计充值金额与提货消费金额（YTD）：跨年隔离（不混入上年 12 月）、忽略未来月份、忽略非激活残缺草稿、支持 POS/CS 口径切换、支持顶栏筛选与 `scope_supervisors` 行级隔离
4. 旧 24 表历史快照无 `bi_4409_current` 时零报错向后兼容（`has_data=False`、24 表完整度护栏与 23 核心 + 1 可选 4409 仍被拦截）
5. 第 4 页 Excel 导出融合 YTD 汇总与 4409 明细表、前端静态契约与冻结版本号守卫
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import io
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx
import openpyxl
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from backend.version import APP_VERSION
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import (
    DatasetFileORM,
    DatasetVersionORM,
    DimStoreORM,
    FactMemberSegmentORM,
    FactStoreMonthlyORM,
    init_database,
)
from core.etl_pipeline import RetailEtlPipeline
from core.metrics_engine import DashboardFilter, MetricsEngine
from core.parsers import parse_report_file
from core.parsers.bi_assets import parse_bi_4409
from core.report_catalog import CORE_REPORT_CATALOG, EXPECTED_REPORT_COUNT, REPORT_CATALOG, get_report_spec
from core.rules_store import CaliberSwitches, RuleProfileConfig, RuleStore
from core.settings import AppSettings
from core.snapshot_service import infer_report_key_from_filename
from core.time_utils import CN_TZ
from tests.test_r02_weboperon_and_snapshots import _xlsx_bytes
from tests.test_r03_metrics_and_rules import _seed_version
from tests.test_r10_2_incomplete_sync_guard import (
    _build_manifest_and_zip,
    _login_hdr,
    _make_24_mock_files,
    _make_mock_parse_report_fn,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_sample_4409_xlsx_bytes() -> bytes:
    """构造贴近 FineReport 导出的 4409 双行表头（含合并分组头、干扰核销率/累计列、外区行、末行合计）。"""
    rows = [
        # Row 0: 分组头
        [
            "开发区域",
            "开发门店",
            "运营状态",
            "券类别",
            "券名称",
            "当期",
            None,
            None,
            None,
            None,
            None,
            None,
            "同期",
            None,
            None,
            None,
            None,
            None,
            "同比",
            None,
        ],
        # Row 1: 指标头（含核销率与累计列干扰，检验 parser 精准锁定 (当前) 列并跳过同比列）
        [
            None,
            None,
            None,
            None,
            None,
            "发券数量",
            "发券金额(万)",
            "核销数量(当前)",
            "核销数量(累计)",
            "核销率",
            "用券金额(当前-万)",
            "带动销售额(万)",
            "发券数量",
            "发券金额(万)",
            "核销数量(当前)",
            "核销率",
            "用券金额(当前-万)",
            "带动销售额(万)",
            "发券数量",
            "带动销售额(万)",
        ],
        # 东北区域 · 王宇门店（2 条同类别合并 + 1 条发券为 0 测试除零安全）
        ["东北区域", "沈阳测试A店K", "正常", "满减券", "满3000减300", 120, 3.60, 36, 40, "30.0%", 1.08, 25.50, 100, 3.00, 20, "20.0%", 0.60, 15.00, "20%", "70%"],
        ["东北区域", "沈阳测试A店K", "正常", "满减券", "满5000减500", 80, 4.00, 24, 28, "30.0%", 1.20, 14.50, 60, 3.00, 12, "20.0%", 0.60, 10.00, "33%", "45%"],
        ["东北区域", "沈阳测试A店K", "正常", "零发券测试券", "占位活动", 0, 0, 0, 0, "0%", 0, 0, 0, 0, 0, "0%", 0, 0, "0%", "0%"],
        # 东北区域 · 徐晨波门店（另一券类别）
        ["东北区域", "长春测试B店L", "正常", "生日券", "VIP生日礼券", 50, 2.50, 25, 30, "50.0%", 1.25, 18.00, 40, 2.00, 10, "25.0%", 0.50, 9.00, "25%", "100%"],
        # 外区行（应被 target_region='东北区域' 过滤掉）
        ["华东区域", "上海测试店", "正常", "满减券", "华东券", 999, 99.0, 500, 500, "50%", 50.0, 500.0, 800, 80.0, 400, "50%", 40.0, 400.0, "25%", "25%"],
        # 末行汇总（必须剥离，严禁混入明细翻倍）
        ["合计", "", "", "", "", 250, 10.10, 85, 98, "34.0%", 3.53, 58.00, 200, 8.00, 42, "21.0%", 1.70, 34.00, "25%", "70.6%"],
    ]
    return _xlsx_bytes({"sheet1": rows})


def _seed_month_snapshot(
    engine,
    snapshots_root: Path,
    *,
    version_id: str,
    target_month: str,
    ok_count: int,
    is_active: bool,
    created_at_cn: datetime,
    store_a_recharge_yuan: str,
    store_a_pos_yuan: str,
    store_a_cs_yuan: str,
    store_b_recharge_yuan: str,
    store_b_pos_yuan: str,
    store_b_cs_yuan: str,
    period_end: str | None = None,
) -> None:
    raw_dir = snapshots_root / version_id / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=version_id,
                title=f"{target_month} 快照",
                source_type="weboperon",
                upstream_job_id=f"job_{version_id}",
                target_month=target_month,
                period_start=f"{target_month}-01",
                period_end=period_end or f"{target_month}-28",
                area_code="QY1201",
                status="ready",
                is_active=is_active,
                snapshot_dir=str(raw_dir),
                manifest_json="{}",
                reconciliation_json=json.dumps(
                    {"all_passed": True, "coupon_4411_checked": True, "coupon_4409_checked": True},
                    ensure_ascii=False,
                ),
                created_by="tester",
                created_at=created_at_cn,
            )
        )
        for idx, item in enumerate(CORE_REPORT_CATALOG[:ok_count], start=1):
            session.add(
                DatasetFileORM(
                    version_id=version_id,
                    report_key=item.report_key,
                    filename=f"{idx:02d}_{item.report_key}{item.file_ext}",
                    sha256=f"{idx:064x}",
                    size_bytes=256,
                    row_count=2,
                    parse_status="ok",
                    warnings_json="[]",
                )
            )
        session.add_all(
            [
                DimStoreORM(
                    version_id=version_id,
                    store_name="沈阳测试A店K",
                    store_code="SA01",
                    supervisor="王宇",
                    line_name="KR",
                    brand_code="K",
                    brand_name="K",
                    biz_type="百货",
                ),
                DimStoreORM(
                    version_id=version_id,
                    store_name="长春测试B店L",
                    store_code="SB01",
                    supervisor="徐晨波",
                    line_name="N",
                    brand_code="L",
                    brand_name="L",
                    biz_type="奥莱",
                ),
                FactStoreMonthlyORM(
                    version_id=version_id,
                    store_name="沈阳测试A店K",
                    target_yuan="1000000.00",
                    sales_yuan="800000.00",
                    recharge_principal_yuan=store_a_recharge_yuan,
                    pickup_pos_yuan=store_a_pos_yuan,
                    pickup_cs_yuan=store_a_cs_yuan,
                    stored_balance_yuan="500000.00",
                ),
                FactStoreMonthlyORM(
                    version_id=version_id,
                    store_name="长春测试B店L",
                    target_yuan="900000.00",
                    sales_yuan="700000.00",
                    recharge_principal_yuan=store_b_recharge_yuan,
                    pickup_pos_yuan=store_b_pos_yuan,
                    pickup_cs_yuan=store_b_cs_yuan,
                    stored_balance_yuan="300000.00",
                ),
            ]
        )
        session.commit()


def test_parse_bi_4409_dual_header_region_filter_summary_stripping_and_filename_infer(tmp_path: Path) -> None:
    """校验 4409 目录可选标记、文件名推断、双行表头精准提取(当前)列、过滤外区与剥离末行汇总、Decimal 零误差。"""
    spec = get_report_spec("bi_4409_current")
    assert spec.optional is True
    assert spec.system == "bi_finereport"
    assert spec.contains_pii is False
    assert EXPECTED_REPORT_COUNT == 24
    assert len(CORE_REPORT_CATALOG) == 24
    assert len(REPORT_CATALOG) == 25

    assert infer_report_key_from_filename("4409_券使用_开发门店及券类别_2026-12_QY1201.xlsx") == "bi_4409_current"
    assert infer_report_key_from_filename("12_4409_coupon.xlsx") == "bi_4409_current"

    p4409 = tmp_path / "4409_券使用_开发门店及券类别_2026-12.xlsx"
    p4409.write_bytes(_make_sample_4409_xlsx_bytes())

    res = parse_report_file("bi_4409_current", p4409, target_region="东北区域")
    assert res.report_key == "bi_4409_current"
    assert res.row_count == 4  # 3 条沈阳 + 1 条长春（外区与合计均已剔除）
    assert len(res.summary_rows) == 1
    assert res.summary_rows[0]["label"] == "合计"

    # 校验明细汇总与末行合计精确一致（未发生翻倍且锁定了核销数量(当前)=85 而非累计 98）
    assert res.reconciliation["total_issued_cnt"] == 250
    assert res.reconciliation["summary_issued_cnt"] == 250
    assert res.reconciliation["total_redeemed_cnt"] == 85
    assert res.reconciliation["summary_redeemed_cnt"] == 85
    assert Decimal(res.reconciliation["total_issued_amount_wan"]) == Decimal("10.10")
    assert Decimal(res.reconciliation["total_coupon_amount_wan"]) == Decimal("3.53")
    assert Decimal(res.reconciliation["total_driven_sales_wan"]) == Decimal("58.00")
    assert Decimal(res.reconciliation["summary_driven_sales_wan"]) == Decimal("58.00")
    assert res.reconciliation["prior_total_issued_cnt"] == 200
    assert res.reconciliation["prior_total_redeemed_cnt"] == 42
    assert Decimal(res.reconciliation["prior_total_driven_sales_wan"]) == Decimal("34.00")

    # 直接调用 parse_bi_4409 单条核对
    r0 = res.records[0]
    assert r0["store_name"] == "沈阳测试A店K"
    assert r0["coupon_category"] == "满减券"
    assert r0["issued_cnt"] == 120
    assert r0["redeemed_cnt"] == 36
    assert r0["coupon_amount_wan"] == Decimal("1.08")
    assert r0["driven_sales_wan"] == Decimal("25.50")


def test_coupon_4409_materialization_zero_denom_scope_isolation_and_legacy_compat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验 4409 零改表物化、除零返回 None、受限运营负责人行级隔离、Excel 导出及旧 24 表历史快照无 4409 向后兼容。"""
    cfg, engine, ver_legacy = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r105-4409-jwt-secret-key-at-least-32b!!",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    auth.ensure_user(
        username="sup_wangyu",
        display_name="王宇",
        password="WangPass#2026",
        role="VIEWER",
        scope_supervisors=["王宇"],
    )
    tc = TestClient(app)
    h_admin = _login_hdr(tc, "admin", "AdminPass#2026")
    h_wang = _login_hdr(tc, "sup_wangyu", "WangPass#2026")

    # 1. 旧 24 表历史快照（无 bi_4409_current）：零报错，has_data=False，并写 coupon_4409_checked=True 防重复扫盘
    r_legacy = tc.get(f"/api/v1/dashboard/member-assets?version_id={ver_legacy}", headers=h_admin)
    assert r_legacy.status_code == 200
    ci_legacy = r_legacy.json()["coupon_issuance"]
    assert ci_legacy["has_data"] is False
    assert ci_legacy["issued_cnt"] == 0
    assert ci_legacy["redemption_rate_pct"] is None
    assert ci_legacy["categories"] == []
    with Session(engine) as session:
        vr = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == ver_legacy)).scalar_one()
        assert json.loads(vr.reconciliation_json or "{}").get("coupon_4409_checked") is True

    # 2. 为该版本落盘 4409 原件并清除 checked 标记 -> 触发按需物化并写入 coupon_4409 / coupon_4409_amt
    with Session(engine) as session:
        vr = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == ver_legacy)).scalar_one()
        raw_dir = Path(vr.snapshot_dir)
        raw_dir.mkdir(parents=True, exist_ok=True)
        p4409 = raw_dir / "25_4409_券使用_开发门店及券类别.xlsx"
        p4409.write_bytes(_make_sample_4409_xlsx_bytes())
        session.add(
            DatasetFileORM(
                version_id=ver_legacy,
                report_key="bi_4409_current",
                filename=p4409.name,
                sha256="b" * 64,
                size_bytes=p4409.stat().st_size,
                row_count=4,
                parse_status="ok",
                warnings_json="[]",
            )
        )
        rec = json.loads(vr.reconciliation_json or "{}")
        rec.pop("coupon_4409_checked", None)
        vr.reconciliation_json = json.dumps(rec, ensure_ascii=False)
        session.commit()

    # 再补 1 条「发券=0、核销=0、带动=0」的特殊券测试除零保护（发券=0 但有同期发券 -> 落库后当期核销率必须为 None）
    with Session(engine) as session:
        session.add(
            FactMemberSegmentORM(
                version_id=ver_legacy,
                store_name="沈阳测试A店K",
                segment_type="coupon_4409",
                segment_key="零发券测试券",
                member_cnt=0,
                buyer_cnt=0,
                contrib_yuan="0.00",
                prior_member_cnt=10,
                prior_buyer_cnt=2,
                prior_contrib_yuan="10000.00",
            )
        )
        session.commit()

    # 强制调用 ensure_coupon_4409_materialized 需先把上述手工行移除后再验证完整解析落库
    with Session(engine) as session:
        session.query(FactMemberSegmentORM).filter(
            FactMemberSegmentORM.version_id == ver_legacy,
            FactMemberSegmentORM.segment_type == "coupon_4409",
        ).delete()
        session.commit()

    r_full = tc.get(f"/api/v1/dashboard/member-assets?version_id={ver_legacy}", headers=h_admin)
    assert r_full.status_code == 200
    ci_full = r_full.json()["coupon_issuance"]
    assert ci_full["has_data"] is True
    assert ci_full["active_store_cnt"] == 2
    assert ci_full["issued_cnt"] == 250
    assert ci_full["redeemed_cnt"] == 85
    # 汇总后再算总核销率：85 / 250 * 100 = 34.00%（严禁单店 30% 与 50% 算术平均成 40%！）
    assert ci_full["redemption_rate_pct"] == 34.0
    assert ci_full["prior_issued_cnt"] == 200
    assert ci_full["prior_redeemed_cnt"] == 42
    assert ci_full["prior_redemption_rate_pct"] == 21.0
    assert ci_full["redemption_rate_diff_pp"] == 13.0
    assert ci_full["issued_amount_wan"] == 10.1
    assert ci_full["coupon_amount_wan"] == 3.53
    assert ci_full["driven_sales_wan"] == 58.0
    assert ci_full["prior_driven_sales_wan"] == 34.0
    assert ci_full["driven_yoy_pct"] == 70.59  # (58 - 34) / 34 * 100 = 70.588 -> 70.59

    # 验证「零发券测试券」除零返回 None（通过插入一条有同期无当期的券类别校验）
    with Session(engine) as session:
        session.add(
            FactMemberSegmentORM(
                version_id=ver_legacy,
                store_name="沈阳测试A店K",
                segment_type="coupon_4409",
                segment_key="零发券测试券",
                member_cnt=0,
                buyer_cnt=0,
                contrib_yuan="0.00",
                prior_member_cnt=10,
                prior_buyer_cnt=2,
                prior_contrib_yuan="10000.00",
            )
        )
        session.commit()
    app.state.metrics_engine.clear_cache()
    ci_zero = tc.get(f"/api/v1/dashboard/member-assets?version_id={ver_legacy}", headers=h_admin).json()["coupon_issuance"]
    zero_cat = next(c for c in ci_zero["categories"] if c["category"] == "零发券测试券")
    assert zero_cat["issued_cnt"] == 0
    assert zero_cat["redemption_rate_pct"] is None

    # 3. 受限运营负责人（王宇）行级隔离：仅可见沈阳测试A店K 的满减券（发券 200、核销 60、核销率 30.00%、带动 40.00 万），看不到徐晨波的生日券！
    r_wang = tc.get(f"/api/v1/dashboard/member-assets?version_id={ver_legacy}", headers=h_wang)
    assert r_wang.status_code == 200
    ci_wang = r_wang.json()["coupon_issuance"]
    assert ci_wang["has_data"] is True
    assert ci_wang["active_store_cnt"] == 1
    assert ci_wang["issued_cnt"] == 200
    assert ci_wang["redeemed_cnt"] == 60
    assert ci_wang["redemption_rate_pct"] == 30.0
    assert ci_wang["coupon_amount_wan"] == 2.28
    assert ci_wang["driven_sales_wan"] == 40.0
    assert [c["category"] for c in ci_wang["categories"] if c["issued_cnt"] > 0] == ["满减券"]

    # 4. 第 4 页 Excel 导出包含 YTD 与 4409 汇总表
    r_xlsx = tc.get(f"/api/v1/dashboard/export-xlsx?page=member_assets&version_id={ver_legacy}", headers=h_admin)
    assert r_xlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content), data_only=True)
    ws_sum = wb["汇总与结构"]
    sum_txt = "\n".join(str(c) for row in ws_sum.iter_rows(values_only=True) for c in row if c is not None)
    wb.close()
    assert "年度累计" in sum_txt
    assert "券发放与核销效率（4409" in sum_txt
    assert "满减券" in sum_txt

    # 5. 二次调用不得重读磁盘（coupon_4409_checked=True 已生效）
    def _boom(*_a: Any, **_kw: Any):
        raise AssertionError("已物化后不应再次解析磁盘 4409")

    monkeypatch.setattr("core.etl_pipeline.parse_report_file", _boom)
    assert app.state.etl_pipeline.ensure_coupon_4409_materialized(ver_legacy) == 0

    engine.dispose()


def test_ytd_recharge_pickup_cross_month_filters_caliber_and_row_scope(tmp_path: Path) -> None:
    """校验年度累计充值/提货：同年 01~MM 累加、剔除上年/未来月/残缺草稿、当前月直取所查版本、支持 POS/CS 口径切换与行级隔离。"""
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "ytd.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    # 上年 2025-12（完整 24 表，绝不可混入 2026 年度累计！）
    _seed_month_snapshot(
        engine,
        snaps_root,
        version_id="v_2025_12",
        target_month="2025-12",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2025, 12, 31, 18, 0, tzinfo=CN_TZ),
        store_a_recharge_yuan="9990000.00",
        store_a_pos_yuan="8880000.00",
        store_a_cs_yuan="7770000.00",
        store_b_recharge_yuan="6660000.00",
        store_b_pos_yuan="5550000.00",
        store_b_cs_yuan="4440000.00",
    )
    # 2026-01 完整 24 表（A: 充值 10万 / POS 4万 / CS 3万；B: 充值 20万 / POS 5万 / CS 6万）
    _seed_month_snapshot(
        engine,
        snaps_root,
        version_id="v_2026_01",
        target_month="2026-01",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 1, 31, 18, 0, tzinfo=CN_TZ),
        store_a_recharge_yuan="100000.00",
        store_a_pos_yuan="40000.00",
        store_a_cs_yuan="30000.00",
        store_b_recharge_yuan="200000.00",
        store_b_pos_yuan="50000.00",
        store_b_cs_yuan="60000.00",
    )
    # 2026-02 仅有一份非激活残缺草稿（20/24）-> 应被忽略不污染 YTD！
    _seed_month_snapshot(
        engine,
        snaps_root,
        version_id="v_2026_02_inc",
        target_month="2026-02",
        ok_count=20,
        is_active=False,
        created_at_cn=datetime(2026, 2, 20, 18, 0, tzinfo=CN_TZ),
        store_a_recharge_yuan="500000.00",
        store_a_pos_yuan="500000.00",
        store_a_cs_yuan="500000.00",
        store_b_recharge_yuan="500000.00",
        store_b_pos_yuan="500000.00",
        store_b_cs_yuan="500000.00",
    )
    # 2026-03 完整 24 表（A: 充值 15万 / POS 6万 / CS 5万；B: 充值 25万 / POS 7万 / CS 8万）
    _seed_month_snapshot(
        engine,
        snaps_root,
        version_id="v_2026_03",
        target_month="2026-03",
        ok_count=24,
        is_active=True,
        created_at_cn=datetime(2026, 3, 25, 18, 0, tzinfo=CN_TZ),
        store_a_recharge_yuan="150000.00",
        store_a_pos_yuan="60000.00",
        store_a_cs_yuan="50000.00",
        store_b_recharge_yuan="250000.00",
        store_b_pos_yuan="70000.00",
        store_b_cs_yuan="80000.00",
    )
    # 2026-04 完整 24 表（未来月，查看 2026-03 时绝不可计入 2026-03 的 YTD！）
    _seed_month_snapshot(
        engine,
        snaps_root,
        version_id="v_2026_04",
        target_month="2026-04",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 4, 25, 18, 0, tzinfo=CN_TZ),
        store_a_recharge_yuan="300000.00",
        store_a_pos_yuan="100000.00",
        store_a_cs_yuan="100000.00",
        store_b_recharge_yuan="300000.00",
        store_b_pos_yuan="100000.00",
        store_b_cs_yuan="100000.00",
    )

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r105-ytd-jwt-secret-key-at-least-32b!!!",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    auth.ensure_user(
        username="sup_wangyu",
        display_name="王宇",
        password="WangPass#2026",
        role="VIEWER",
        scope_supervisors=["王宇"],
    )
    tc = TestClient(app)
    h_admin = _login_hdr(tc, "admin", "AdminPass#2026")
    h_wang = _login_hdr(tc, "sup_wangyu", "WangPass#2026")

    # 1. 全区查看 2026-03：纳入 2026-01 与 2026-03（共 2 个月，剔除 2025-12 / 2026-02残缺 / 2026-04未来月）
    #    充值 YTD = (10 + 20) + (15 + 25) = 70.00 万
    #    提货 POS YTD = (4 + 5) + (6 + 7) = 22.00 万
    r_mar = tc.get("/api/v1/dashboard/member-assets?version_id=v_2026_03", headers=h_admin).json()
    assert r_mar["kpis"]["recharge"]["amount_wan"] == 40.0
    assert r_mar["kpis"]["recharge"]["ytd_wan"] == 70.0
    assert r_mar["kpis"]["recharge"]["ytd_month_count"] == 2
    assert r_mar["kpis"]["recharge"]["ytd_months"] == ["2026-01", "2026-03"]
    assert r_mar["kpis"]["pickup"]["amount_wan"] == 13.0
    assert r_mar["kpis"]["pickup"]["ytd_wan"] == 22.0
    assert r_mar["kpis"]["pickup"]["ytd_month_count"] == 2
    assert r_mar["kpis"]["pickup"]["ytd_months"] == ["2026-01", "2026-03"]

    # 2. 受限运营负责人（王宇）查看 2026-03：仅累计沈阳测试A店K
    #    充值 YTD = 10 + 15 = 25.00 万；提货 POS YTD = 4 + 6 = 10.00 万
    r_mar_w = tc.get("/api/v1/dashboard/member-assets?version_id=v_2026_03", headers=h_wang).json()
    assert r_mar_w["kpis"]["recharge"]["amount_wan"] == 15.0
    assert r_mar_w["kpis"]["recharge"]["ytd_wan"] == 25.0
    assert r_mar_w["kpis"]["recharge"]["ytd_month_count"] == 2
    assert r_mar_w["kpis"]["pickup"]["amount_wan"] == 6.0
    assert r_mar_w["kpis"]["pickup"]["ytd_wan"] == 10.0

    # 3. 顶栏品牌筛选 brand=N（L 并入 N，仅命中长春测试B店L）：充值 YTD = 20 + 25 = 45.00 万；提货 = 5 + 7 = 12.00 万
    r_mar_n = tc.get("/api/v1/dashboard/member-assets?version_id=v_2026_03&brand=N", headers=h_admin).json()
    assert r_mar_n["kpis"]["recharge"]["ytd_wan"] == 45.0
    assert r_mar_n["kpis"]["pickup"]["ytd_wan"] == 12.0

    # 4. 切换提货口径为 cs_card：全区提货 YTD = (3 + 6) + (5 + 8) = 22.00 万，王宇 = 3 + 5 = 8.00 万
    rs = RuleStore(engine=engine)
    rs.update_active_profile(
        RuleProfileConfig(caliber=CaliberSwitches(recharge_pickup_source="cs_card")),
        name="CS卡提货口径",
        actor_username="admin",
        actor_role="ADMIN",
    )
    r_cs_w = tc.get("/api/v1/dashboard/member-assets?version_id=v_2026_03", headers=h_wang).json()
    assert r_cs_w["kpis"]["pickup"]["source"] == "cs_card"
    assert r_cs_w["kpis"]["pickup"]["amount_wan"] == 5.0
    assert r_cs_w["kpis"]["pickup"]["ytd_wan"] == 8.0

    engine.dispose()


def test_optional_4409_does_not_break_24_table_guard_and_blocks_23_core_plus_4409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验 24 核心表无 4409 照常激活、24 核心 + 4409 共 25 表照常激活、但「23 核心 + 1 可选 4409 = 24」仍被缺表护栏拦截！"""
    base_fake = _make_mock_parse_report_fn()

    def _fake_parse(report_key: str, file_path: Path | str, **kwargs: Any):
        if report_key == "bi_4409_current":
            return parse_bi_4409(Path(file_path), target_region=kwargs.get("target_region", "东北区域"))
        return base_fake(report_key, file_path, **kwargs)

    monkeypatch.setattr("core.snapshot_service.parse_report_file", _fake_parse)
    monkeypatch.setattr("core.etl_pipeline.parse_report_file", _fake_parse)

    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "guard4409.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)

    # 1. 仅 24 核心表（不含可选 4409）-> 正常激活且 missing_report_keys 为空！
    files_24 = _make_24_mock_files("core24")
    m24, z24 = _build_manifest_and_zip(job_id="bc_core_24", files_map=files_24)

    # 2. 23 核心表 + 1 可选 4409（总数虽为 24，但少 1 核心表！）-> 必须拦截自动激活，保留原 24 核心激活版！
    files_23_plus_4409 = dict(files_24)
    files_23_plus_4409.pop("bi_4115_current")
    files_23_plus_4409["bi_4409_current"] = ("25_4409.xlsx", _make_sample_4409_xlsx_bytes())
    m23_opt, z23_opt = _build_manifest_and_zip(job_id="bc_23_plus_4409", files_map=files_23_plus_4409)

    # 3. 24 核心表 + 1 可选 4409（共 25 表）-> 正常激活且 4409 自动物化！
    files_25 = dict(files_24)
    files_25["bi_4409_current"] = ("25_4409.xlsx", _make_sample_4409_xlsx_bytes())
    m25, z25 = _build_manifest_and_zip(job_id="bc_full_25", files_map=files_25)

    state = {"m": m24, "z": z24}

    def _handler(req: httpx.Request) -> httpx.Response:
        m = state["m"]
        if req.url.path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": m["job_id"], "target_month": "2026-12", "area_code": "QY1201"})
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m['job_id']}/manifest":
            return httpx.Response(200, json=m)
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m['job_id']}/archive.zip":
            return httpx.Response(200, content=state["z"], headers={"content-type": "application/zip"})
        return httpx.Response(404)

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r105-guard-jwt-secret-key-at-least-32b!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    snap_svc = app.state.snapshot_service
    snap_svc.upsert_upstream_connection(
        name="wo-r105",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        api_key="wo_ro_r105_key",
        default_area_code="QY1201",
        is_default=True,
    )

    out24 = snap_svc.sync_from_weboperon(target_month="2026-12", activate=True)
    assert out24.version["is_active"] is True
    assert out24.version["parsed_ok_count"] == 24
    assert out24.version["reconciliation"]["missing_report_keys"] == []
    assert out24.version["reconciliation"]["optional_missing_report_keys"] == ["bi_4409_current"]

    # 拉取「23 核心 + 1 可选 4409」-> 被护栏拦截，不顶掉 out24！
    state["m"], state["z"] = m23_opt, z23_opt
    out23_opt = snap_svc.sync_from_weboperon(target_month="2026-12", activate=True)
    assert out23_opt.version["is_active"] is False
    assert out23_opt.version["reconciliation"].get("auto_activate_blocked_reason")
    assert snap_svc.get_version(out24.version["version_id"])["is_active"] is True

    # 拉取「24 核心 + 1 可选 4409」共 25 表 -> 正常激活且立即物化 coupon_4409！
    state["m"], state["z"] = m25, z25
    out25 = snap_svc.sync_from_weboperon(target_month="2026-12", activate=True)
    assert out25.version["is_active"] is True
    assert out25.version["parsed_ok_count"] == 25
    assert out25.version["reconciliation"]["missing_report_keys"] == []
    assert out25.version["reconciliation"]["optional_missing_report_keys"] == []
    with Session(engine) as session:
        c4409_cnt = int(
            session.execute(
                select(func.count())
                .select_from(FactMemberSegmentORM)
                .where(
                    FactMemberSegmentORM.version_id == out25.version["version_id"],
                    FactMemberSegmentORM.segment_type == "coupon_4409",
                )
            ).scalar_one()
            or 0
        )
        assert c4409_cnt == 2  # 沈阳满减券 + 长春生日券

    engine.dispose()


def test_r10_5_frontend_static_contracts_and_version_frozen() -> None:
    """静态核验会员资产页 YTD、4409 常驻模块与优雅空态提示及版本号冻结。"""
    assert APP_VERSION == "1.0.3"
    pkg = json.loads((_REPO_ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "1.0.3"

    ma_vue = (_REPO_ROOT / "frontend/src/views/MemberAssetsPage.vue").read_text(encoding="utf-8")
    assert "年度累计" in ma_vue
    assert "ytd_wan" in ma_vue
    assert "ytd_month_count" in ma_vue
    assert "券发放与核销效率（4409）" in ma_vue
    assert "当前历史快照未包含 4409 券发放报表，重新采集或切换最新月份即可展示" in ma_vue
    # 确认 4409 模块位于 4406/4407 礼品核销上方，且保留底部 4411 卡片
    pos_4409 = ma_vue.index("券发放与核销效率（4409）")
    pos_gift = ma_vue.index("礼品核销使用率（4406 / 4407）")
    pos_4411 = ma_vue.index("券核销统计（4411）")
    assert pos_4409 < pos_gift < pos_4411
