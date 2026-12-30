# -*- coding: utf-8 -*-
"""R01 · 离线合成单测（双驱动底座、PII 脱敏、Zip Bomb、reset_dimensions、单/全区域 4115 与汇总行剥离）。"""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import zipfile

import openpyxl
import pytest
from sqlalchemy import inspect, text

from backend.version import APP_VERSION
from core.db_engine import (
    create_db_engine,
    is_postgres_url,
    mask_database_url,
    normalize_database_url,
)
from core.db_models import Base, FactStoreMonthlyORM, init_database
from core.excel_reader import (
    ExcelSecurityError,
    is_summary_label,
    parse_decimal,
    read_workbook_sheets,
)
from core.parsers import REPORT_PARSERS, parse_report_file, verify_batch_reconciliation
from core.pii import hash_pii, normalize_phone
from core.report_catalog import CORE_REPORT_CATALOG, EXPECTED_REPORT_COUNT, REPORT_CATALOG, get_report_spec
from core.settings import AppSettings


def _make_xlsx(path: Path, sheets: dict[str, list[list[object]]], *, corrupt_dimension_a1: bool = False) -> Path:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        for r in rows:
            ws.append(r)
    wb.save(path)
    wb.close()

    if corrupt_dimension_a1:
        # 模拟 FineBI / FineReport 导出将 <dimension ref="A1"/> 写死的真实缺陷
        tmp = path.with_suffix(".tmp.xlsx")
        with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                    txt = data.decode("utf-8")
                    import re

                    txt = re.sub(r'<dimension ref="[^"]+"\s*/>', '<dimension ref="A1"/>', txt)
                    data = txt.encode("utf-8")
                zout.writestr(item, data)
        tmp.replace(path)
    return path


def test_version_catalog_and_settings() -> None:
    assert APP_VERSION == "1.0.4"
    assert len(CORE_REPORT_CATALOG) == EXPECTED_REPORT_COUNT == 24
    assert len(REPORT_CATALOG) >= EXPECTED_REPORT_COUNT
    assert len(REPORT_PARSERS) == len(REPORT_CATALOG)
    assert get_report_spec("bi_4406_current").system == "bi_finereport"
    assert get_report_spec("bi_4409_current").optional is True
    cfg = AppSettings.from_env({"MODEL_ENV": "prod", "STRICT_INNER_MODEL_ONLY": "1", "DB_POOL_SIZE": "8"})
    assert cfg.model_env == "prod"
    assert cfg.strict_inner_model_only is True
    assert cfg.db_pool_size == 8


def test_pii_hashing_zero_plaintext() -> None:
    assert normalize_phone("13800138000.0") == "13800138000"
    assert normalize_phone(" 138-0013-8000 ") == "13800138000"
    h1 = hash_pii("13800138000", salt="unit-salt", namespace="phone")
    h2 = hash_pii("13800138000.0", salt="unit-salt", namespace="phone")
    assert h1 == h2
    assert h1.startswith("pii_phone_")
    assert "13800138000" not in h1
    assert hash_pii("", salt="unit-salt") == ""
    assert hash_pii(None, salt="unit-salt") == ""


def test_dual_db_engine_and_12_tables(tmp_path: Path) -> None:
    assert is_postgres_url("postgresql+psycopg://u:p@127.0.0.1:5432/db") is True
    assert normalize_database_url("postgres://u:p@host:5432/db").startswith("postgresql+psycopg://")
    assert "secretpass" not in mask_database_url("postgresql+psycopg://u:secretpass@host:5432/db")
    with pytest.raises(ValueError, match="psycopg2"):
        normalize_database_url("postgresql+psycopg2://u:p@host:5432/db")

    db_file = tmp_path / "test_r01.db"
    engine = create_db_engine(sqlite_path=db_file)
    try:
        init_database(engine)
        tables = set(inspect(engine).get_table_names())
        expected_tables = {t.name for t in Base.metadata.tables.values()}
        assert len(expected_tables) == 12
        assert expected_tables.issubset(tables)

        # 验证 SQLite WAL 与 PgNumericDecimalStr 精确 Decimal 读写
        with engine.begin() as conn:
            mode = conn.execute(text("PRAGMA journal_mode;")).scalar()
            assert str(mode).lower() == "wal"
            conn.execute(
                FactStoreMonthlyORM.__table__.insert().values(
                    version_id="v_unit",
                    store_name="测试门店K",
                    sales_yuan=Decimal("123456.785"),
                    target_yuan=Decimal("200000"),
                )
            )
            row = conn.execute(
                text("SELECT sales_yuan, target_yuan FROM fact_store_monthly WHERE version_id = 'v_unit'")
            ).fetchone()
            assert row is not None
            assert row[0] == "123456.79"
            assert row[1] == "200000.00"
    finally:
        engine.dispose()


def test_excel_reader_resets_a1_dimension_and_blocks_zip_bomb(tmp_path: Path) -> None:
    p = _make_xlsx(
        tmp_path / "finebi_a1.xlsx",
        {"sheet1": [["col1", "col2"], ["row1", 100], ["row2", 200], ["整体 - 汇总", 300]]},
        corrupt_dimension_a1=True,
    )
    sheets = read_workbook_sheets(p)
    assert len(sheets["sheet1"].rows) == 4
    assert is_summary_label("整体 - 汇总") is True
    assert is_summary_label("合计") is True
    assert parse_decimal("1,234.56") == Decimal("1234.56")
    assert parse_decimal("13.49%") == Decimal("0.1349")

    # Zip Bomb 体积上限拦截
    bomb = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/worksheets/sheet1.xml", "A" * (2 * 1024 * 1024))
    with pytest.raises(ExcelSecurityError):
        read_workbook_sheets(bomb, max_uncompressed_mb=1)


def test_synthetic_4406_4407_4115_and_reconciliation(tmp_path: Path) -> None:
    # 1. 4406 & 4407 剥离 整体 - 汇总 并脱敏 PII
    p4406 = _make_xlsx(
        tmp_path / "4406.xlsx",
        {
            "sheet1": [
                ["消费区域", "消费门店", "礼品期初库存", "礼品期末库存", "店铺等级", "督导", "礼品核销量", "带动销售额", "门店总销售额", "带动销售额占比", "有礼品订单数", "门店总净单数", "有礼品订单数占比"],
                ["东北区域", "沈阳中兴K", 50, 40, "特甲", "王宇", 10, 50000.25, 100000.50, 0.5, 8, 20, 0.4],
                ["整体 - 汇总", "", 50, 40, "", "", 10, 50000.25, 100000.50, 0.5, 8, 20, 0.4],
                ["", "", "", "", "", "", "", "", "", "", "", "", ""],
            ]
        },
        corrupt_dimension_a1=True,
    )
    r4406 = parse_report_file("bi_4406_current", p4406)
    assert r4406.row_count == 1
    assert len(r4406.summary_rows) == 1
    assert Decimal(r4406.reconciliation["sum_store_sales_yuan"]) == Decimal("100000.50")

    p4407 = _make_xlsx(
        tmp_path / "4407.xlsx",
        {
            "sheet1": [
                ["消费区域", "消费门店", "会员姓名", "会员手机号", "品牌等级", "礼品核销量", "带动销售额", "门店总销售额", "带动销售额占比", "有礼品订单数", "门店总净单数", "有礼品订单数占比"],
                ["东北区域", "沈阳中兴K", "张三丰", "13912345678", "金卡(K)", 1, 50000.25, 100000.50, 0.5, 1, 20, 0.05],
                ["整体 - 汇总", "", "", "", "", 1, 50000.25, 100000.50, 0.5, 1, 20, 0.05],
            ]
        },
    )
    r4407 = parse_report_file("bi_4407_current", p4407, pii_salt="test-salt")
    assert r4407.row_count == 1
    serialized = json.dumps(r4407.records, ensure_ascii=False, default=str)
    assert "张三丰" not in serialized
    assert "13912345678" not in serialized
    assert r4407.records[0]["is_gold_plus"] is True

    # 2. 4115 同时兼容单区域与全国多区域
    p4115_multi = _make_xlsx(
        tmp_path / "4115_all.xlsx",
        {
            "区域每月积分新增1-区域每月积分新增1": [
                ["指标名称", "", "", "", "单笔累计积分数量(万)", "单笔累计积分数量(万)"],
                ["主维护区域-全渠道", "主维护店铺-全渠道", "积分变动类型", "变更说明", "2026-12", "合计"],
                ["上海区域", "上海店K", "下单基础", "", 99.0, 99.0],
                ["东北区域", "沈阳中兴K", "下单基础", "", 12.5, 12.5],
            ],
            "区域每月消化-区域每月积分消化1": [
                ["指标名称", "", "", "", "", "单笔累计积分数量(万)", "单笔累计积分数量(万)"],
                ["主维护区域-全渠道", "主维护店铺-全渠道", "积分变动类型", "积分系统来源名称", "变更说明", "2026-12", "合计"],
                ["上海区域", "上海店K", "下单使用减", "POS", "", -50.0, -50.0],
                ["东北区域", "沈阳中兴K", "下单使用减", "POS", "", -6.25, -6.25],
                ["东北区域", "沈阳中兴K", "退货减", "POS", "", -1.0, -1.0],
            ],
        },
        corrupt_dimension_a1=True,
    )
    r4115 = parse_report_file("bi_4115_current", p4115_multi, target_region="东北区域")
    assert r4115.row_count == 1
    assert Decimal(r4115.reconciliation["gain_wan"]) == Decimal("12.5")
    assert Decimal(r4115.reconciliation["used_wan"]) == Decimal("6.25")
    assert Decimal(r4115.reconciliation["deduct_all_wan"]) == Decimal("7.25")

    # 3. 四方勾稽验证
    p2106 = _make_xlsx(
        tmp_path / "2106.xlsx",
        {
            "商品及会员自由查询": [
                ["销售日期", "渠道三级名称_区域", "店铺名称", "订单来源系统", "销售件数", "销售金额"],
                ["2026-12-01", "东北区域", "沈阳中兴K", "POS", 2, 100000.50],
                ["合计", "", "", "", 2, 100000.50],
            ]
        },
    )
    p2101a = _make_xlsx(
        tmp_path / "2101a.xlsx",
        {
            "销售计划达成-消费区域": [
                ["渠道三级名称_区域", "销售目标_当期(万)", "销售金额_当期(万)", "销售金额_同期(万)"],
                ["合计", 20, 10.00005, 9],
                ["东北区域", 20, 10.00005, 9],
            ]
        },
    )
    p2101s = _make_xlsx(
        tmp_path / "2101s.xlsx",
        {
            "销售计划达成-店铺明细": [
                ["渠道三级名称_区域", "业态大类", "战队名称", "分管督导", "店铺编码", "店铺名称", "销售目标_当期(万)", "销售金额_当期(万)", "销售金额_同期(万)"],
                ["合计", "", "", "", "", "", 20, 10.00005, 9],
                ["东北区域", "百货店", "东北KR组", "王宇", "1350", "沈阳中兴K", 20, 10.00005, 9],
            ]
        },
    )
    parsed = {
        "bi_2106_current": parse_report_file("bi_2106_current", p2106),
        "bi_2101_area_current": parse_report_file("bi_2101_area_current", p2101a),
        "bi_2101_store_current": parse_report_file("bi_2101_store_current", p2101s),
        "bi_4406_current": r4406,
        "bi_4407_current": r4407,
    }
    rec = verify_batch_reconciliation(parsed)
    assert rec["all_passed"] is True
    assert rec["core_sales_exact_match"] is True
    assert rec["four_way_sales_wan"]["exact_match"] is True
    assert rec["four_way_sales_wan"]["core_exact_match"] is True
    assert rec["four_way_sales_wan"]["all_five_exact_match"] is True
    assert rec["bi_4406_sales_reference_match"] is True
    assert rec["bi_4406_sales_diff_wan"] == "0.000000"


def test_reconciliation_tiers_4406_reference_lag_and_rejects_core_mismatch(tmp_path: Path) -> None:
    """R05.1 · 验证 4 张核心销售表零误差通过而 4406 存在刷新时差时的分级勾稽判定，以及核心表不一致必判 False。"""
    p2106 = _make_xlsx(
        tmp_path / "2106_lag.xlsx",
        {
            "商品及会员自由查询": [
                ["销售日期", "渠道三级名称_区域", "店铺名称", "订单来源系统", "销售件数", "销售金额"],
                ["2026-12-24", "东北区域", "沈阳中兴K", "POS", 20, 17639965.74],
                ["合计", "", "", "", 20, 17639965.74],
            ]
        },
    )
    p4203 = _make_xlsx(
        tmp_path / "4203_lag.xlsx",
        {
            "sheet1": [
                ["表头1"],
                ["表头2"],
                ["区域", "当期销售(万)", "销售目标(万)"],
                ["合计", 1763.996574, 2000],
                ["东北区域", 1763.996574, 2000],
            ]
        },
    )
    p2101a = _make_xlsx(
        tmp_path / "2101a_lag.xlsx",
        {
            "销售计划达成-消费区域": [
                ["渠道三级名称_区域", "销售目标_当期(万)", "销售金额_当期(万)", "销售金额_同期(万)"],
                ["合计", 2000, 1763.996574, 2100],
                ["东北区域", 2000, 1763.996574, 2100],
            ]
        },
    )
    p2101s = _make_xlsx(
        tmp_path / "2101s_lag.xlsx",
        {
            "销售计划达成-店铺明细": [
                ["渠道三级名称_区域", "业态大类", "战队名称", "分管督导", "店铺编码", "店铺名称", "销售目标_当期(万)", "销售金额_当期(万)", "销售金额_同期(万)"],
                ["合计", "", "", "", "", "", 2000, 1763.996574, 2100],
                ["东北区域", "百货店", "东北KR组", "王宇", "1350", "沈阳中兴K", 2000, 1763.996574, 2100],
            ]
        },
    )
    # 4406 礼品表因 BI 主题表刷新时差显示 1845.849855 万（差额 +81.853281 万），但其自身汇总行核验通过
    p4406_lag = _make_xlsx(
        tmp_path / "4406_lag.xlsx",
        {
            "sheet1": [
                ["消费区域", "消费门店", "礼品期初库存", "礼品期末库存", "店铺等级", "督导", "礼品核销量", "带动销售额", "门店总销售额", "带动销售额占比", "有礼品订单数", "门店总净单数", "有礼品订单数占比"],
                ["东北区域", "沈阳中兴K", 50, 40, "特甲", "王宇", 10, 500000.00, 18458498.55, 0.03, 8, 200, 0.04],
                ["整体 - 汇总", "", 50, 40, "", "", 10, 500000.00, 18458498.55, 0.03, 8, 200, 0.04],
            ]
        },
    )
    parsed = {
        "bi_2106_current": parse_report_file("bi_2106_current", p2106),
        "bi_4203_current": parse_report_file("bi_4203_current", p4203),
        "bi_2101_area_current": parse_report_file("bi_2101_area_current", p2101a),
        "bi_2101_store_current": parse_report_file("bi_2101_store_current", p2101s),
        "bi_4406_current": parse_report_file("bi_4406_current", p4406_lag),
    }
    rec = verify_batch_reconciliation(parsed)
    assert rec["core_sales_exact_match"] is True
    assert rec["all_passed"] is True
    assert rec["four_way_sales_wan"]["core_exact_match"] is True
    assert rec["four_way_sales_wan"]["exact_match"] is True
    assert rec["four_way_sales_wan"]["all_five_exact_match"] is False
    assert rec["bi_4406_sales_reference_match"] is False
    assert rec["bi_4406_sales_diff_wan"] == "81.853281"
    assert rec["bi_4406_summary_match"] is True

    # 若核心 4 表之一（如 4203）自身与 2106 不一致，则必须严格判定为不通过
    p4203_bad = _make_xlsx(
        tmp_path / "4203_bad.xlsx",
        {
            "sheet1": [
                ["表头1"],
                ["表头2"],
                ["区域", "当期销售(万)", "销售目标(万)"],
                ["合计", 1760.000000, 2000],
                ["东北区域", 1760.000000, 2000],
            ]
        },
    )
    parsed_bad = dict(parsed)
    parsed_bad["bi_4203_current"] = parse_report_file("bi_4203_current", p4203_bad)
    rec_bad = verify_batch_reconciliation(parsed_bad)
    assert rec_bad["core_sales_exact_match"] is False
    assert rec_bad["all_passed"] is False
