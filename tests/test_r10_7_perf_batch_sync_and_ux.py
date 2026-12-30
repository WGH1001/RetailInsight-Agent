# -*- coding: utf-8 -*-
"""R10.7 · 全站性能提速、多月趋势下拉多选改造、跨 Worker 后台批量同步与口径说明补齐专项回归测试。

覆盖清单：
1. 批量 SQL 版 `get_multi_month_trend()`：零查询 `fact_store_daily_sales`、与逐月 4 页核算 100% 数值一致（全区/单负责人/行级隔离）、默认全量月份与跨年相邻月 MoM
2. 批量 SQL 版 `_compute_ytd_recharge_pickup()`：常数量级 SQL、同自然年汇总、POS/CS 口径切换与行级权限隔离
3. `SnapshotService.list_versions()` 批量 IN 查询消除 N+1（仅 2 条 SELECT）
4. `MetricsEngine` 线程安全 LRU 缓存命中、深拷贝防污染、改规则立即失效、重算写回 `materialized_at` 跨实例立即失效
5. 跨 Worker 异步后台批量同步 `POST /api/v1/snapshots/batch-sync`（202）& `GET /api/v1/snapshots/batch-sync/status`：
   - 权限校验（`VIEWER` 403、受限范围 403）
   - 并发重入返回 `409` 且透出当前 `task_id`
   - 独立 `SnapshotService` 实例（模拟多 Worker）通过 `RuleProfileORM(rule_type="batch_sync_runtime")` 实时读到进度
   - `keep_active=True` 保留当前激活版、逐月耗时 `elapsed_ms` 与状态完整落库
6. 前端静态契约与冻结版本号 `1.0.3` 守卫
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import event, select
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
    FactStoreDailySalesORM,
    FactStoreMonthlyORM,
    RuleProfileORM,
    init_database,
)
from core.etl_pipeline import RetailEtlPipeline
from core.metrics_engine import DashboardFilter, MetricsEngine
from core.report_catalog import CORE_REPORT_CATALOG
from core.rules_store import RuleStore
from core.settings import AppSettings
from core.snapshot_service import BATCH_SYNC_RULE_TYPE, SnapshotService
from core.time_utils import CN_TZ
from tests.test_r10_2_incomplete_sync_guard import (
    _build_manifest_and_zip,
    _login_hdr,
    _make_24_mock_files,
    _make_mock_parse_report_fn,
)
from tests.test_r10_5_ytd_assets_and_coupon_4409 import _seed_month_snapshot

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _seed_rich_month(
    engine,
    snapshots_root: Path,
    *,
    version_id: str,
    target_month: str,
    is_active: bool,
    created_at_cn: datetime,
    scale: int,
) -> None:
    """构造含每日流水、完整月度指标、多切片（card_tier/ec_invite_task/gift_4407/coupon_4411）与区域基准的完整快照。"""
    raw_dir = snapshots_root / version_id / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    area_bal = f"{(Decimal('950000.00') + Decimal(scale) * Decimal('10000.00')):.2f}"
    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=version_id,
                title=f"{target_month} 完整快照",
                source_type="weboperon",
                upstream_job_id=f"job_{version_id}",
                target_month=target_month,
                period_start=f"{target_month}-01",
                period_end=f"{target_month}-25",
                area_code="QY1201",
                status="ready",
                is_active=is_active,
                snapshot_dir=str(raw_dir),
                manifest_json="{}",
                reconciliation_json=json.dumps(
                    {
                        "all_passed": True,
                        "coupon_4411_checked": True,
                        "coupon_4409_checked": True,
                        "area_baselines": {
                            "area_balance_principal_yuan": area_bal,
                        },
                    },
                    ensure_ascii=False,
                ),
                created_by="tester",
                created_at=created_at_cn,
            )
        )
        for idx, item in enumerate(CORE_REPORT_CATALOG, start=1):
            session.add(
                DatasetFileORM(
                    version_id=version_id,
                    report_key=item.report_key,
                    filename=f"{idx:02d}_{item.report_key}{item.file_ext}",
                    sha256=f"{idx:064x}",
                    size_bytes=512,
                    row_count=10,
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
            ]
        )
        s_a = Decimal("1000000.00") + Decimal(scale) * Decimal("120000.00")
        s_b = Decimal("650000.00") + Decimal(scale) * Decimal("80000.00")
        session.add_all(
            [
                FactStoreMonthlyORM(
                    version_id=version_id,
                    store_name="沈阳测试A店K",
                    target_yuan="1500000.00",
                    sales_yuan=f"{s_a:.2f}",
                    prior_2101_yuan="1100000.00",
                    prior_4204_yuan="1050000.00",
                    eeka_mall_sales_yuan=f"{Decimal('45000.00') + Decimal(scale) * Decimal('5000.00'):.2f}",
                    brand_mall_sales_yuan=f"{Decimal('25000.00') + Decimal(scale) * Decimal('3000.00'):.2f}",
                    prior_mall_sales_yuan="50000.00",
                    new_member_paid_cnt=500,
                    wecom_added_cum_cnt=280 + scale * 10,
                    wecom_added_period_cnt=40 + scale * 5,
                    ec_moment_done_cnt=18,
                    ec_moment_target_cnt=20,
                    ec_chat_done_cnt=36,
                    ec_chat_target_cnt=40,
                    ec_invite_done_cnt=75 + scale * 2,
                    ec_invite_target_cnt=100,
                    recharge_principal_yuan=f"{Decimal('180000.00') + Decimal(scale) * Decimal('20000.00'):.2f}",
                    pickup_pos_yuan=f"{Decimal('110000.00') + Decimal(scale) * Decimal('10000.00'):.2f}",
                    pickup_cs_yuan=f"{Decimal('105000.00') + Decimal(scale) * Decimal('10000.00'):.2f}",
                    stored_balance_yuan="520000.00",
                    points_gain=100000 + scale * 5000,
                    points_used=62000 + scale * 4000,
                    points_total_deduct=65000 + scale * 4000,
                    gift_driven_sales_yuan=f"{Decimal('90000.00') + Decimal(scale) * Decimal('5000.00'):.2f}",
                ),
                FactStoreMonthlyORM(
                    version_id=version_id,
                    store_name="长春测试B店L",
                    target_yuan="900000.00",
                    sales_yuan=f"{s_b:.2f}",
                    prior_2101_yuan="720000.00",
                    prior_4204_yuan="700000.00",
                    eeka_mall_sales_yuan=f"{Decimal('20000.00') + Decimal(scale) * Decimal('2000.00'):.2f}",
                    brand_mall_sales_yuan=f"{Decimal('10000.00') + Decimal(scale) * Decimal('1000.00'):.2f}",
                    prior_mall_sales_yuan="26000.00",
                    new_member_paid_cnt=300,
                    wecom_added_cum_cnt=150 + scale * 6,
                    wecom_added_period_cnt=25 + scale * 3,
                    ec_moment_done_cnt=10,
                    ec_moment_target_cnt=12,
                    ec_chat_done_cnt=18,
                    ec_chat_target_cnt=20,
                    ec_invite_done_cnt=35 + scale,
                    ec_invite_target_cnt=50,
                    recharge_principal_yuan=f"{Decimal('90000.00') + Decimal(scale) * Decimal('15000.00'):.2f}",
                    pickup_pos_yuan=f"{Decimal('60000.00') + Decimal(scale) * Decimal('5000.00'):.2f}",
                    pickup_cs_yuan=f"{Decimal('58000.00') + Decimal(scale) * Decimal('5000.00'):.2f}",
                    stored_balance_yuan="310000.00",
                    points_gain=60000 + scale * 2000,
                    points_used=36000 + scale * 2000,
                    points_total_deduct=38000 + scale * 2000,
                    gift_driven_sales_yuan=f"{Decimal('40000.00') + Decimal(scale) * Decimal('2000.00'):.2f}",
                ),
            ]
        )
        # 写入每日销售流水，用来验证 get_multi_month_trend 绝不扫描此表
        session.add_all(
            [
                FactStoreDailySalesORM(
                    version_id=version_id,
                    period_type="current",
                    sale_date=f"{target_month}-05",
                    store_name="沈阳测试A店K",
                    channel_group="pos",
                    sales_yuan="120000.00",
                    sales_qty=20,
                ),
                FactStoreDailySalesORM(
                    version_id=version_id,
                    period_type="current",
                    sale_date=f"{target_month}-05",
                    store_name="长春测试B店L",
                    channel_group="pos",
                    sales_yuan="80000.00",
                    sales_qty=12,
                ),
            ]
        )
        # 写入趋势所需 4 类切片（card_tier / ec_invite_task / gift_4407 / coupon_4411）
        session.add_all(
            [
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="沈阳测试A店K",
                    segment_type="card_tier",
                    segment_key="金卡",
                    member_cnt=1200 + scale * 30,
                    buyer_cnt=80 + scale * 4,
                    contrib_yuan=f"{Decimal('480000.00') + Decimal(scale) * Decimal('30000.00'):.2f}",
                ),
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="长春测试B店L",
                    segment_type="card_tier",
                    segment_key="黑金卡",
                    member_cnt=800 + scale * 20,
                    buyer_cnt=42 + scale * 2,
                    contrib_yuan=f"{Decimal('320000.00') + Decimal(scale) * Decimal('20000.00'):.2f}",
                ),
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="沈阳测试A店K",
                    segment_type="ec_invite_task",
                    segment_key="常规维护_金卡",
                    member_cnt=100,
                    buyer_cnt=75 + scale * 2,
                ),
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="长春测试B店L",
                    segment_type="ec_invite_task",
                    segment_key="常规维护_黑金卡",
                    member_cnt=50,
                    buyer_cnt=35 + scale,
                ),
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="沈阳测试A店K",
                    segment_type="gift_4407",
                    segment_key="all",
                    member_cnt=60,
                    buyer_cnt=45,
                    contrib_yuan=f"{Decimal('95000.00') + Decimal(scale) * Decimal('6000.00'):.2f}",
                ),
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="长春测试B店L",
                    segment_type="gift_4407",
                    segment_key="all",
                    member_cnt=30,
                    buyer_cnt=20,
                    contrib_yuan=f"{Decimal('42000.00') + Decimal(scale) * Decimal('3000.00'):.2f}",
                ),
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="沈阳测试A店K",
                    segment_type="coupon_4411",
                    segment_key="满减券",
                    member_cnt=25 + scale,
                    contrib_yuan=f"{Decimal('150000.00') + Decimal(scale) * Decimal('12000.00'):.2f}",
                ),
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name="长春测试B店L",
                    segment_type="coupon_4411",
                    segment_key="生日券",
                    member_cnt=12 + scale,
                    contrib_yuan=f"{Decimal('68000.00') + Decimal(scale) * Decimal('5000.00'):.2f}",
                ),
            ]
        )
        session.commit()


def test_multi_month_trend_batch_sql_exact_parity_and_zero_daily_sales_queries(tmp_path: Path) -> None:
    """校验批量 SQL 重构版 get_multi_month_trend() 零扫每日表、跨年 MoM 正确、与 4 页核算 100% 数值一致。"""
    cfg = AppSettings(sqlite_db_path=str(tmp_path / "mm_batch.db"), snapshots_dir=str(tmp_path / "snaps"))
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    _seed_rich_month(
        engine, snaps_root, version_id="v_2025_12", target_month="2025-12",
        is_active=False, created_at_cn=datetime(2025, 12, 26, 9, 0, tzinfo=CN_TZ), scale=1,
    )
    _seed_rich_month(
        engine, snaps_root, version_id="v_2026_01", target_month="2026-01",
        is_active=False, created_at_cn=datetime(2026, 1, 26, 9, 0, tzinfo=CN_TZ), scale=2,
    )
    _seed_rich_month(
        engine, snaps_root, version_id="v_2026_02", target_month="2026-02",
        is_active=True, created_at_cn=datetime(2026, 2, 26, 9, 0, tzinfo=CN_TZ), scale=3,
    )

    rule_store = RuleStore(engine=engine)
    rule_store.ensure_default_profile()
    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    metrics = MetricsEngine(engine=engine, settings=cfg, etl_pipeline=etl, rule_store=rule_store)

    # 1. 监听全量 SQL，验证 get_multi_month_trend 绝不查询 fact_store_daily_sales 且默认返回全部可用月
    sql_log: list[str] = []

    def _on_sql(conn, cursor, statement, parameters, context, executemany):
        sql_log.append(str(statement).lower())

    event.listen(engine, "before_cursor_execute", _on_sql)
    try:
        full_trend = metrics.get_multi_month_trend(DashboardFilter())
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)

    assert not any("fact_store_daily_sales" in s for s in sql_log), f"不应查询每日销售表: {sql_log}"
    assert full_trend["meta"]["selected_months"] == ["2025-12", "2026-01", "2026-02"]
    assert len(full_trend["series"]) == 3

    # 跨年相邻月 2025-12 -> 2026-01 必须计算出有效 MoM；间隔月 2025-12 + 2026-02 则 MoM 为 None
    pt_jan = full_trend["series"][1]
    assert pt_jan["month"] == "2026-01"
    assert pt_jan["sales_mom_pct"] is not None
    assert pt_jan["mall_mom_pct"] is not None

    gap_trend = metrics.get_multi_month_trend(DashboardFilter(), months=("2025-12", "2026-02"))
    assert [p["month"] for p in gap_trend["series"]] == ["2025-12", "2026-02"]
    assert gap_trend["series"][1]["sales_mom_pct"] is None
    assert gap_trend["series"][1]["completion_mom_pp"] is None

    # 2. 逐字段与单月 4 页核算做 100% 精确对账（含全区、负责人筛选、行级隔离三种视角）
    for flt in (
        DashboardFilter(),
        DashboardFilter(supervisor="王宇"),
        DashboardFilter(scope_supervisors=("王宇",)),
    ):
        trend = metrics.get_multi_month_trend(flt)
        for pt in trend["series"]:
            v_flt = DashboardFilter(
                version_id=pt["version_id"],
                supervisor=flt.supervisor,
                scope_supervisors=flt.scope_supervisors,
            )
            ov = metrics.get_overview(v_flt)
            ol = metrics.get_online_sales(v_flt)
            ms = metrics.get_member_structure(v_flt)
            ma = metrics.get_member_assets(v_flt)

            eeka_ch = next(c for c in ol["mall_breakdown"]["channels"] if c["key"] == "eeka_mall")
            brand_ch = next(c for c in ol["mall_breakdown"]["channels"] if c["key"] == "brand_mall")
            assert pt["matched_store_count"] == ov["meta"]["matched_store_count"]
            assert pt["sales_wan"] == ov["kpis"]["sales"]["achieved_wan"]
            assert pt["target_wan"] == ov["kpis"]["completion"]["target_wan"]
            assert pt["completion_rate_pct"] == ov["kpis"]["completion"]["rate_pct"]
            assert pt["prior_sales_wan"] == ov["kpis"]["prior_sales"]["prior_wan"]
            assert pt["sales_yoy_pct"] == ov["kpis"]["sales"]["yoy_pct"]
            assert pt["mall_sales_wan"] == ol["kpis"]["mall_sales"]["total_wan"]
            assert pt["eeka_mall_wan"] == eeka_ch["sales_wan"]
            assert pt["brand_mall_wan"] == brand_ch["sales_wan"]
            assert pt["mall_share_pct"] == ol["kpis"]["mall_sales"]["share_of_total_sales_pct"]
            assert pt["mall_yoy_pct"] == ol["kpis"]["mall_sales"]["yoy_pct"]
            assert pt["wecom_rate_pct"] == ol["kpis"]["wecom"]["active_rate_pct"]
            assert pt["task_exec_rate_pct"] == ol["kpis"]["task_exec"]["rate_pct"]
            assert pt["invite_rate_pct"] == ol["kpis"]["invite_maintenance"]["rate_pct"]
            assert pt["total_members"] == ms["kpis"]["total_members"]["count"]
            assert pt["purchasing_members"] == ms["kpis"]["purchasing_members"]["count"]
            assert pt["member_sales_wan"] == ms["kpis"]["member_sales"]["sales_wan"]
            assert pt["recharge_wan"] == ma["kpis"]["recharge"]["amount_wan"]
            assert pt["pickup_wan"] == ma["kpis"]["pickup"]["amount_wan"]
            assert pt["stored_balance_wan"] == ma["kpis"]["stored_balance"]["amount_wan"]
            assert pt["points_digestion_rate_pct"] == ma["kpis"]["points_digestion"]["rate_pct"]
            assert pt["gift_driven_sales_wan"] == ma["gift_redemption"]["driven_sales_wan"]
            assert pt["coupon_driven_sales_wan"] == ma["coupon_redemption"]["total_driven_sales_wan"]


def test_ytd_batch_sql_aggregation_isolation_and_bounded_queries(tmp_path: Path) -> None:
    """校验 YTD 批量 SQL 聚合（4 个月仅 1 次批量 IN 查询）、跨年隔离与行级权限隔离。"""
    cfg = AppSettings(sqlite_db_path=str(tmp_path / "ytd_batch.db"), snapshots_dir=str(tmp_path / "snaps"))
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    # 上年 12 月不应计入 2026 年 YTD
    _seed_month_snapshot(
        engine, snaps_root, version_id="v_2025_12", target_month="2025-12", ok_count=24, is_active=False,
        created_at_cn=datetime(2025, 12, 28, 10, 0, tzinfo=CN_TZ),
        store_a_recharge_yuan="999000.00", store_a_pos_yuan="888000.00", store_a_cs_yuan="888000.00",
        store_b_recharge_yuan="999000.00", store_b_pos_yuan="888000.00", store_b_cs_yuan="888000.00",
    )
    for m_idx, (a_r, a_p, b_r, b_p) in enumerate(
        [
            ("100000.00", "40000.00", "50000.00", "20000.00"),
            ("120000.00", "50000.00", "60000.00", "25000.00"),
            ("130000.00", "60000.00", "70000.00", "30000.00"),
            ("150000.00", "70000.00", "80000.00", "35000.00"),
        ],
        start=1,
    ):
        _seed_month_snapshot(
            engine, snaps_root,
            version_id=f"v_2026_0{m_idx}", target_month=f"2026-0{m_idx}",
            ok_count=24, is_active=(m_idx == 4),
            created_at_cn=datetime(2026, m_idx, 28, 10, 0, tzinfo=CN_TZ),
            store_a_recharge_yuan=a_r, store_a_pos_yuan=a_p, store_a_cs_yuan=a_p,
            store_b_recharge_yuan=b_r, store_b_pos_yuan=b_p, store_b_cs_yuan=b_p,
        )

    rule_store = RuleStore(engine=engine)
    rule_store.ensure_default_profile()
    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    metrics = MetricsEngine(engine=engine, settings=cfg, etl_pipeline=etl, rule_store=rule_store)

    sql_log: list[str] = []

    def _on_sql(conn, cursor, statement, parameters, context, executemany):
        sql_log.append(str(statement).lower())

    event.listen(engine, "before_cursor_execute", _on_sql)
    try:
        ma_full = metrics.get_member_assets(DashboardFilter(version_id="v_2026_04"))
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)

    # fact_store_monthly 最多查询 2 次（当月 1 次 + 历史 3 月合并 1 次 IN），彻底消除逐月循环
    monthly_queries = [s for s in sql_log if "from fact_store_monthly" in s]
    assert len(monthly_queries) <= 2, f"期望 <=2 次 fact_store_monthly 查询，实际 {len(monthly_queries)}"

    # 全区 YTD：A(50万) + B(26万) = 76.00 万；提货 A(22万) + B(11万) = 33.00 万
    assert ma_full["kpis"]["recharge"]["ytd_wan"] == 76.0
    assert ma_full["kpis"]["pickup"]["ytd_wan"] == 33.0
    assert ma_full["kpis"]["recharge"]["ytd_month_count"] == 4
    assert ma_full["kpis"]["recharge"]["ytd_months"] == ["2026-01", "2026-02", "2026-03", "2026-04"]

    # 行级隔离：王宇仅见 A 店 YTD（50 万 / 22 万）
    ma_wy = metrics.get_member_assets(DashboardFilter(version_id="v_2026_04", scope_supervisors=("王宇",)))
    assert ma_wy["kpis"]["recharge"]["ytd_wan"] == 50.0
    assert ma_wy["kpis"]["pickup"]["ytd_wan"] == 22.0


def test_list_versions_eliminates_n_plus_1_queries(tmp_path: Path) -> None:
    """校验 SnapshotService.list_versions() 在 8 个快照 × 24 表下仅执行 2 次 SELECT（无 N+1）。"""
    cfg = AppSettings(sqlite_db_path=str(tmp_path / "list_v.db"), snapshots_dir=str(tmp_path / "snaps"))
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    for m_idx in range(1, 9):
        _seed_month_snapshot(
            engine, snaps_root,
            version_id=f"v_2026_{m_idx:02d}", target_month=f"2026-{m_idx:02d}",
            ok_count=24, is_active=(m_idx == 8),
            created_at_cn=datetime(2026, m_idx, 20, 10, 0, tzinfo=CN_TZ),
            store_a_recharge_yuan="10000.00", store_a_pos_yuan="5000.00", store_a_cs_yuan="5000.00",
            store_b_recharge_yuan="10000.00", store_b_pos_yuan="5000.00", store_b_cs_yuan="5000.00",
        )

    snap_svc = SnapshotService(engine=engine, settings=cfg, master_key=generate_master_key())
    sql_log: list[str] = []

    def _on_sql(conn, cursor, statement, parameters, context, executemany):
        stmt = str(statement).strip().lower()
        if stmt.startswith("select"):
            sql_log.append(stmt)

    event.listen(engine, "before_cursor_execute", _on_sql)
    try:
        vers = snap_svc.list_versions(limit=50)
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)

    assert len(vers) == 8
    assert all(v["file_count"] == 24 and v["parsed_ok_count"] == 24 for v in vers)
    assert len(sql_log) == 2, f"list_versions 应仅执行 2 次 SELECT，实际 {len(sql_log)}: {sql_log}"


def test_metrics_engine_lru_cache_hit_immutability_and_invalidation(tmp_path: Path) -> None:
    """校验 LRU 缓存命中、深拷贝隔离防污染、规则变更失效与 materialized_at 重算跨实例失效。"""
    cfg = AppSettings(sqlite_db_path=str(tmp_path / "cache.db"), snapshots_dir=str(tmp_path / "snaps"))
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    _seed_rich_month(
        engine, snaps_root, version_id="v_2026_12", target_month="2026-12",
        is_active=True, created_at_cn=datetime(2026, 12, 26, 9, 0, tzinfo=CN_TZ), scale=1,
    )
    rule_store = RuleStore(engine=engine)
    rule_store.ensure_default_profile()
    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    metrics = MetricsEngine(engine=engine, settings=cfg, etl_pipeline=etl, rule_store=rule_store)

    # 第一次调用：未命中缓存，查询并写入
    first = metrics.get_overview(DashboardFilter(version_id="v_2026_12"))
    orig_sales = first["kpis"]["sales"]["achieved_wan"]
    # 故意篡改返回 dict，验证缓存内部深拷贝不受污染
    first["kpis"]["sales"]["achieved_wan"] = -999.0
    first["store_rows"].clear()

    # 第二次调用：命中缓存，零查询 fact_store_monthly / fact_store_daily_sales，且数值未被篡改
    sql_log: list[str] = []

    def _on_sql(conn, cursor, statement, parameters, context, executemany):
        sql_log.append(str(statement).lower())

    event.listen(engine, "before_cursor_execute", _on_sql)
    try:
        second = metrics.get_overview(DashboardFilter(version_id="v_2026_12"))
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)

    assert not any("fact_store_monthly" in s for s in sql_log)
    assert not any("fact_store_daily_sales" in s for s in sql_log)
    assert second["kpis"]["sales"]["achieved_wan"] == orig_sales
    assert len(second["store_rows"]) == 2

    # 修改规则（将门店归属与口径改掉），下一次查询自动缓存失效并立即反映新口径
    _, _, cur_cfg = rule_store.get_active_profile()
    new_cfg = cur_cfg.model_copy(deep=True)
    new_cfg.caliber.prior_sales_source = "4204"
    rule_store.update_active_profile(new_cfg, name="测试切换4204", actor_username="admin", actor_role="ADMIN")

    after_rule = metrics.get_overview(DashboardFilter(version_id="v_2026_12"))
    # 同期基准从 2101 (110+72=182万) 变为 4204 (105+70=175万)
    assert after_rule["kpis"]["prior_sales"]["prior_wan"] == 175.0

    # 模拟另一 Worker 重算写回新数据与 reconciliation_json["materialized_at"] -> 缓存自动失效
    with Session(engine) as session:
        fm = session.execute(
            select(FactStoreMonthlyORM).where(
                FactStoreMonthlyORM.version_id == "v_2026_12",
                FactStoreMonthlyORM.store_name == "沈阳测试A店K",
            )
        ).scalar_one()
        fm.sales_yuan = "2000000.00"
        ver = session.execute(
            select(DatasetVersionORM).where(DatasetVersionORM.version_id == "v_2026_12")
        ).scalar_one()
        recon = json.loads(ver.reconciliation_json or "{}")
        recon["materialized_at"] = "2026-12-30T14:30:00+08:00"
        ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
        session.commit()

    after_remat = metrics.get_overview(DashboardFilter(version_id="v_2026_12"))
    assert after_remat["kpis"]["sales"]["achieved_wan"] > orig_sales


def test_cross_worker_async_batch_sync_202_409_rbac_and_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验后台异步批量同步接口：202 启动、防重入 409、跨实例读取持久化进度、权限拦截与保留激活版本。"""
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "bsync.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()
    master_key = generate_master_key()

    # 预置当前激活版本 2026-12，验证 keep_active=True 批量同步历史月后激活版不动
    _seed_month_snapshot(
        engine, snaps_root, version_id="ver_active_dec", target_month="2026-12",
        ok_count=24, is_active=True, created_at_cn=datetime(2026, 12, 28, 12, 0, tzinfo=CN_TZ),
        store_a_recharge_yuan="10000.00", store_a_pos_yuan="5000.00", store_a_cs_yuan="5000.00",
        store_b_recharge_yuan="10000.00", store_b_pos_yuan="5000.00", store_b_cs_yuan="5000.00",
    )

    files_oct = _make_24_mock_files("oct")
    manifest_oct, zip_oct = _build_manifest_and_zip(job_id="job_2026_10", files_map=files_oct)
    manifest_oct["target_month"] = "2026-10"
    files_nov = _make_24_mock_files("nov")
    manifest_nov, zip_nov = _build_manifest_and_zip(job_id="job_2026_11", files_map=files_nov)
    manifest_nov["target_month"] = "2026-11"

    # 同步屏障：第一个月拉取进入下载阶段时暂停，让主线程确定性地测试 409 冲突与跨 Worker 进度查询
    entered_first = threading.Event()
    release_first = threading.Event()

    def _handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/api/v1/bulk-collect/jobs/job_2026_10/manifest":
            return httpx.Response(200, json=manifest_oct)
        if path == "/api/v1/bulk-collect/jobs/job_2026_10/archive.zip":
            entered_first.set()
            release_first.wait(timeout=8.0)
            return httpx.Response(200, content=zip_oct)
        if path == "/api/v1/bulk-collect/jobs/job_2026_11/manifest":
            return httpx.Response(200, json=manifest_nov)
        if path == "/api/v1/bulk-collect/jobs/job_2026_11/archive.zip":
            return httpx.Response(200, content=zip_nov)
        return httpx.Response(404, json={"detail": f"unexpected path {path}"})

    monkeypatch.setattr("core.snapshot_service.parse_report_file", _make_mock_parse_report_fn())
    monkeypatch.setattr("core.etl_pipeline.parse_report_file", _make_mock_parse_report_fn())

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=master_key,
        jwt_secret="r107-jwt-secret-must-be-at-least-32-bytes-long",
        transport_factory=lambda _base_url: httpx.MockTransport(_handler),
    )
    app.state.auth_service.ensure_user(username="admin", password="AdminPass123", role="ADMIN", display_name="管理员")
    app.state.auth_service.ensure_user(username="viewer", password="ViewerPass123", role="VIEWER", display_name="只读")
    app.state.auth_service.ensure_user(
        username="scoped_op",
        password="ScopedPass123",
        role="ANALYST",
        display_name="受限分析师",
        scope_supervisors=["王宇"],
    )

    with TestClient(app) as client:
        admin_hdr = _login_hdr(client, "admin", "AdminPass123")
        viewer_hdr = _login_hdr(client, "viewer", "ViewerPass123")
        scoped_hdr = _login_hdr(client, "scoped_op", "ScopedPass123")

        # 配置默认上游连接
        r_conn = client.put(
            "/api/v1/upstream/connections",
            headers=admin_hdr,
            json={
                "name": "eeka_mock",
                "base_url": "http://mock-weboperon.local",
                "tenant_id": "tenant_a",
                "api_key": "ro-key-r107",
                "default_area_code": "QY1201",
                "is_default": True,
                "is_enabled": True,
            },
        )
        assert r_conn.status_code == 200

        # 初始状态应为 idle
        st0 = client.get("/api/v1/snapshots/batch-sync/status", headers=viewer_hdr)
        assert st0.status_code == 200
        assert st0.json()["status"] == "idle"

        req_body = {
            "items": [
                {"job_id": "job_2026_10", "target_month": "2026-10", "area_code": "QY1201"},
                {"job_id": "job_2026_11", "target_month": "2026-11", "area_code": "QY1201"},
            ],
            "keep_active": True,
        }

        # 权限拦截：VIEWER -> 403；受限运营负责人 -> 403
        assert client.post("/api/v1/snapshots/batch-sync", headers=viewer_hdr, json=req_body).status_code == 403
        assert client.post("/api/v1/snapshots/batch-sync", headers=scoped_hdr, json=req_body).status_code == 403

        # ADMIN 启动后台批量同步 -> 立即返回 202 + task_id
        r_start = client.post("/api/v1/snapshots/batch-sync", headers=admin_hdr, json=req_body)
        assert r_start.status_code == 202, r_start.text
        started = r_start.json()
        task_id = started["task_id"]
        assert task_id.startswith("bsync_")
        assert started["status"] == "running"
        assert started["total"] == 2

        try:
            assert entered_first.wait(timeout=5.0), "后台线程未能按预期进入首月拉取"

            # 并发防重入：运行中再次 POST 返回 409 并带出正在运行的 task_id
            r_dup = client.post("/api/v1/snapshots/batch-sync", headers=admin_hdr, json=req_body)
            assert r_dup.status_code == 409
            assert r_dup.json()["task_id"] == task_id

            # 模拟另一 Worker（全新 SnapshotService 实例）直接从 RuleProfileORM 读取到实时进度
            worker2_svc = SnapshotService(engine=engine, settings=cfg, master_key=master_key)
            w2_status = worker2_svc.get_batch_sync_status()
            assert w2_status["task_id"] == task_id
            assert w2_status["status"] == "running"
            assert w2_status["current_month"] == "2026-10"
            assert w2_status["total"] == 2
        finally:
            release_first.set()

        # 轮询等待后台同步完成
        final_st: dict[str, Any] = {}
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            r_st = client.get("/api/v1/snapshots/batch-sync/status", headers=admin_hdr)
            assert r_st.status_code == 200
            final_st = r_st.json()
            if final_st["status"] != "running":
                break
            time.sleep(0.05)

        assert final_st["status"] == "completed", final_st
        assert final_st["task_id"] == task_id
        assert final_st["completed_count"] == 2
        assert final_st["success_count"] == 2
        assert final_st["failed_count"] == 0
        assert len(final_st["items"]) == 2
        assert all(it["status"] == "synced" and it["elapsed_ms"] >= 1 for it in final_st["items"])

        # 确认状态持久化写入了 RuleProfileORM(rule_type="batch_sync_runtime")
        with Session(engine) as session:
            rp = session.execute(
                select(RuleProfileORM).where(
                    RuleProfileORM.rule_type == BATCH_SYNC_RULE_TYPE,
                    RuleProfileORM.is_active.is_(True),
                )
            ).scalars().first()
            assert rp is not None
            saved_json = json.loads(rp.config_json)
            assert saved_json["task_id"] == task_id
            assert saved_json["status"] == "completed"

        # 确认 keep_active=True 下当前激活版本仍是 2026-12，且 10/11 月均已入库
        vers = client.get("/api/v1/snapshots", headers=admin_hdr).json()["versions"]
        active_vers = [v for v in vers if v["is_active"]]
        assert len(active_vers) == 1
        assert active_vers[0]["version_id"] == "ver_active_dec"
        months_in_db = {v["target_month"] for v in vers}
        assert {"2026-10", "2026-11", "2026-12"}.issubset(months_in_db)


def test_r10_7_frontend_static_contracts_and_frozen_version() -> None:
    """校验 R10.7 前端多月分组下拉、顶栏进度胶囊、收起后台运行、口径说明与冻结版本号 1.0.3。"""
    assert APP_VERSION == "1.0.3"
    pkg = json.loads((_REPO_ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "1.0.3"

    mm_src = (_REPO_ROOT / "frontend/src/views/MultiMonthTrendPage.vue").read_text(encoding="utf-8")
    for tok in (
        "近 3 月",
        "近 6 月",
        "全年",
        "对比月份：已选",
        "draftSelectedMonths",
        "monthSearchQuery",
        "搜索年份或月份",
        "全选",
        "反选",
        "请至少选择 1 个月份",
        "确定",
        "displaySeries",
        "displaySummary",
        "filteredYearGroups",
    ):
        assert tok in mm_src, f"MultiMonthTrendPage.vue 缺少预期契约标识：{tok}"
    # 校验弹层内勾选与确定均不触发后端 loadTrend 请求（纯前端即时重算）
    for fn_name in ("function toggleDraftMonth(", "function toggleDraftSelectAll(", "function applyDraftSelection("):
        fn_idx = mm_src.index(fn_name)
        fn_body = mm_src[fn_idx : fn_idx + 320]
        assert "loadTrend" not in fn_body
    # 校验 .mm-picker 解除 .box 的 overflow: hidden 裁切并锁定层级，防止下拉面板不可见
    picker_css_idx = mm_src.index(".mm-picker {")
    picker_css_block = mm_src[picker_css_idx : mm_src.index("}", picker_css_idx) + 1]
    assert "overflow: visible;" in picker_css_block
    assert "z-index: 25;" in picker_css_block
    # 校验 .mm-caret 为 inline-block 以支持箭头旋转
    caret_css_idx = mm_src.index(".mm-caret {")
    caret_css_block = mm_src[caret_css_idx : mm_src.index("}", caret_css_idx) + 1]
    assert "display: inline-block;" in caret_css_block

    hdr_src = (_REPO_ROOT / "frontend/src/components/AppHeader.vue").read_text(encoding="utf-8")
    assert "batch-sync-pill" in hdr_src
    assert "同步中" in hdr_src
    assert "open-batch-sync" in hdr_src

    dc_src = (_REPO_ROOT / "frontend/src/views/DataCenterView.vue").read_text(encoding="utf-8")
    assert "后台运行 / 收起" in dc_src
    assert "startBatchSync" in dc_src
    assert "batch-sync-started" in dc_src

    app_src = (_REPO_ROOT / "frontend/src/App.vue").read_text(encoding="utf-8")
    assert "Promise.allSettled" in app_src
    assert "getBatchSyncStatus" in app_src
    assert "handleOpenBatchSyncFromHeader" in app_src

    cal_src = (_REPO_ROOT / "frontend/src/components/CaliberModal.vue").read_text(encoding="utf-8")
    assert "同比与环比口径" in cal_src
    assert "自然周总环比与日均环比" in cal_src
    assert "百分点" in cal_src
