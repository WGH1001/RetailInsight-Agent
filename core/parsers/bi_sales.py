# -*- coding: utf-8 -*-
"""R01 · BI 销售与计划达成类报表解析器（2101 区域/店铺、2106 当/同期、4203 区域、4204 门店）。"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from core.excel_reader import (
    clean_text,
    compute_file_sha256,
    is_summary_label,
    parse_date_str,
    parse_decimal,
    parse_int,
    read_workbook_sheets,
)
from core.parsers.models import (
    ParsedReportResult,
    WAN_TO_YUAN,
    build_header_index,
    cell_at,
    classify_order_channel,
    find_col,
    normalize_card_tier,
)
from core.pii import hash_pii


def _first_non_empty_sheet(sheets: dict[str, Any], preferred: str = "") -> Any:
    if preferred and preferred in sheets and sheets[preferred].rows:
        return sheets[preferred]
    for tb in sheets.values():
        if tb.rows:
            return tb
    raise ValueError("Workbook has no non-empty worksheet")


def parse_bi_2101_area(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_non_empty_sheet(sheets, "销售计划达成-消费区域")
    hmap = build_header_index(tb.rows[0])
    c_reg = find_col(hmap, ("渠道三级名称_区域", "区域"))
    c_tar = find_col(hmap, ("销售目标_当期(万)",))
    c_cur = find_col(hmap, ("销售金额_当期(万)",))
    c_pri = find_col(hmap, ("销售金额_同期(万)",))

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[1:]:
        reg = clean_text(cell_at(row, c_reg))
        if not reg:
            continue
        item = {
            "region": reg,
            "target_wan": parse_decimal(cell_at(row, c_tar), default=Decimal("0")),
            "sales_wan": parse_decimal(cell_at(row, c_cur), default=Decimal("0")),
            "prior_wan": parse_decimal(cell_at(row, c_pri), default=Decimal("0")),
        }
        if is_summary_label(reg):
            summaries.append(item)
        else:
            records.append(item)

    target_row = next((r for r in records if r["region"] == target_region), None)
    return ParsedReportResult(
        report_key="bi_2101_area_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "target_region": target_region,
            "target_region_sales_wan": str(target_row["sales_wan"]) if target_row else None,
            "target_region_target_wan": str(target_row["target_wan"]) if target_row else None,
            "target_region_prior_wan": str(target_row["prior_wan"]) if target_row else None,
        },
    )


def parse_bi_2101_store(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_non_empty_sheet(sheets, "销售计划达成-店铺明细")
    hmap = build_header_index(tb.rows[0])
    c_l2 = find_col(hmap, ("渠道二级名称",), required=False)
    c_reg = find_col(hmap, ("渠道三级名称_区域",))
    c_off = find_col(hmap, ("渠道四级名称_办事处",), required=False)
    c_biz = find_col(hmap, ("业态大类",))
    c_lvl = find_col(hmap, ("店铺等级",), required=False)
    c_team = find_col(hmap, ("战队名称",))
    c_sup = find_col(hmap, ("分管督导",))
    c_code = find_col(hmap, ("店铺编码",))
    c_name = find_col(hmap, ("店铺名称",))
    c_combo = find_col(hmap, ("合柜店铺类型",), required=False)
    c_tar = find_col(hmap, ("销售目标_当期(万)",))
    c_cur = find_col(hmap, ("销售金额_当期(万)",))
    c_pri = find_col(hmap, ("销售金额_同期(万)",))

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[1:]:
        first_txt = clean_text(cell_at(row, 0))
        reg = clean_text(cell_at(row, c_reg))
        store = clean_text(cell_at(row, c_name))
        if is_summary_label(first_txt) or is_summary_label(reg) or is_summary_label(store):
            summaries.append(
                {
                    "label": first_txt or reg or store,
                    "target_wan": parse_decimal(cell_at(row, c_tar), default=Decimal("0")),
                    "sales_wan": parse_decimal(cell_at(row, c_cur), default=Decimal("0")),
                    "prior_wan": parse_decimal(cell_at(row, c_pri), default=Decimal("0")),
                }
            )
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        tar_wan = parse_decimal(cell_at(row, c_tar), default=Decimal("0")) or Decimal("0")
        cur_wan = parse_decimal(cell_at(row, c_cur), default=Decimal("0")) or Decimal("0")
        pri_wan = parse_decimal(cell_at(row, c_pri), default=Decimal("0")) or Decimal("0")
        records.append(
            {
                "channel_l2": clean_text(cell_at(row, c_l2)),
                "region": reg,
                "office": clean_text(cell_at(row, c_off)),
                "biz_type": clean_text(cell_at(row, c_biz)),
                "store_level": clean_text(cell_at(row, c_lvl)),
                "team_name": clean_text(cell_at(row, c_team)),
                "supervisor": clean_text(cell_at(row, c_sup)),
                "store_code": clean_text(cell_at(row, c_code)),
                "store_name": store,
                "combo_type": clean_text(cell_at(row, c_combo)),
                "target_wan": tar_wan,
                "sales_wan": cur_wan,
                "prior_wan": pri_wan,
                "target_yuan": tar_wan * WAN_TO_YUAN,
                "sales_yuan": cur_wan * WAN_TO_YUAN,
                "prior_yuan": pri_wan * WAN_TO_YUAN,
            }
        )

    sum_sales_wan = sum((r["sales_wan"] for r in records), Decimal("0"))
    sum_target_wan = sum((r["target_wan"] for r in records), Decimal("0"))
    sum_prior_wan = sum((r["prior_wan"] for r in records), Decimal("0"))
    return ParsedReportResult(
        report_key="bi_2101_store_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "sum_sales_wan": str(sum_sales_wan),
            "sum_target_wan": str(sum_target_wan),
            "sum_prior_wan": str(sum_prior_wan),
            "summary_sales_wan": str(summaries[0]["sales_wan"]) if summaries else None,
        },
    )


def _parse_bi_2106(
    path: Path,
    *,
    report_key: str,
    pii_salt: str,
    target_region: str,
) -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_non_empty_sheet(sheets, "商品及会员自由查询")
    hmap = build_header_index(tb.rows[0])
    c_date = find_col(hmap, ("销售日期",))
    c_reg = find_col(hmap, ("渠道三级名称_区域",), required=False)
    c_team = find_col(hmap, ("战队名称",), required=False)
    c_sup = find_col(hmap, ("分管督导",), required=False)
    c_store = find_col(hmap, ("店铺名称",))
    c_brand = find_col(hmap, ("门头品牌名称",), required=False)
    c_biz = find_col(hmap, ("业态大类",), required=False)
    c_ord = find_col(hmap, ("订单号",), required=False)
    c_sub = find_col(hmap, ("子品牌简码",), required=False)
    c_omni = find_col(hmap, ("会员全渠道卡号",), required=False)
    c_card = find_col(hmap, ("会员品牌卡号",), required=False)
    c_tier = find_col(hmap, ("品牌等级（当前）", "品牌等级(当前)"), required=False)
    c_src = find_col(hmap, ("订单来源系统",))
    c_qty = find_col(hmap, ("销售件数",))
    c_amt = find_col(hmap, ("销售金额",))

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    total_yuan = Decimal("0")
    eeka_yuan = Decimal("0")
    brand_mall_yuan = Decimal("0")
    pos_yuan = Decimal("0")
    sub_brands: set[str] = set()

    for row in tb.rows[1:]:
        first_txt = clean_text(cell_at(row, 0))
        store = clean_text(cell_at(row, c_store))
        sale_date = parse_date_str(cell_at(row, c_date))
        amt = parse_decimal(cell_at(row, c_amt), default=Decimal("0")) or Decimal("0")
        qty = parse_int(cell_at(row, c_qty), default=0)

        if is_summary_label(first_txt) or (not store and not sale_date):
            summaries.append({"label": first_txt or "合计", "sales_qty": qty, "sales_yuan": amt})
            continue

        reg = clean_text(cell_at(row, c_reg))
        if target_region and reg and reg != target_region:
            continue

        order_src = clean_text(cell_at(row, c_src))
        ch = classify_order_channel(order_src)
        sub_code = clean_text(cell_at(row, c_sub))
        if sub_code:
            sub_brands.add(sub_code)

        total_yuan += amt
        if ch == "eeka_mall":
            eeka_yuan += amt
        elif ch == "brand_mall":
            brand_mall_yuan += amt
        elif ch == "pos":
            pos_yuan += amt

        records.append(
            {
                "sale_date": sale_date,
                "region": reg,
                "team_name": clean_text(cell_at(row, c_team)),
                "supervisor": clean_text(cell_at(row, c_sup)),
                "store_name": store,
                "storefront_brand": clean_text(cell_at(row, c_brand)),
                "biz_type": clean_text(cell_at(row, c_biz)),
                "order_no": clean_text(cell_at(row, c_ord)),
                "sub_brand_code": sub_code,
                "member_omni_hash": hash_pii(clean_text(cell_at(row, c_omni)), salt=pii_salt, namespace="omni"),
                "member_card_hash": hash_pii(clean_text(cell_at(row, c_card)), salt=pii_salt, namespace="card"),
                "card_tier": normalize_card_tier(cell_at(row, c_tier)),
                "order_source": order_src,
                "channel_group": ch,
                "sales_qty": qty,
                "sales_yuan": amt,
            }
        )

    total_wan = total_yuan / WAN_TO_YUAN
    eeka_wan = eeka_yuan / WAN_TO_YUAN
    brand_mall_wan = brand_mall_yuan / WAN_TO_YUAN
    return ParsedReportResult(
        report_key=report_key,
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "total_sales_yuan": str(total_yuan),
            "total_sales_wan": str(total_wan),
            "pos_sales_wan": str(pos_yuan / WAN_TO_YUAN),
            "eeka_mall_sales_wan": str(eeka_wan),
            "brand_mall_sales_wan": str(brand_mall_wan),
            "dual_mall_sales_wan": str(eeka_wan + brand_mall_wan),
            "summary_sales_yuan": str(summaries[0]["sales_yuan"]) if summaries else None,
            "sub_brands": sorted(sub_brands),
        },
    )


def parse_bi_2106_current(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_2106(path, report_key="bi_2106_current", pii_salt=pii_salt, target_region=target_region)


def parse_bi_2106_prior(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_2106(path, report_key="bi_2106_prior", pii_salt=pii_salt, target_region=target_region)


def _extract_420x_metrics(row: tuple[Any, ...], offset: int) -> dict[str, Any]:
    """解析 4203（offset=1）与 4204（offset=2）统一结构的 38 列当/同期指标。"""
    o = offset
    sales_wan = parse_decimal(cell_at(row, o), default=Decimal("0")) or Decimal("0")
    target_wan = parse_decimal(cell_at(row, o + 1), default=Decimal("0")) or Decimal("0")
    orders = parse_int(cell_at(row, o + 3), default=0)
    units_garment = parse_int(cell_at(row, o + 4), default=0)
    units_net = parse_int(cell_at(row, o + 6), default=0)
    atv = parse_decimal(cell_at(row, o + 7), default=None)
    upt = parse_decimal(cell_at(row, o + 8), default=None)
    new_orders = parse_int(cell_at(row, o + 9), default=0)
    old_orders = parse_int(cell_at(row, o + 10), default=0)
    big_orders = parse_int(cell_at(row, o + 13), default=0)
    four_plus_rate = parse_decimal(cell_at(row, o + 14), default=Decimal("0")) or Decimal("0")
    single_rate = parse_decimal(cell_at(row, o + 15), default=Decimal("0")) or Decimal("0")
    new_sales_wan = parse_decimal(cell_at(row, o + 16), default=Decimal("0")) or Decimal("0")
    old_sales_wan = parse_decimal(cell_at(row, o + 18), default=Decimal("0")) or Decimal("0")

    p = o + 20
    prior_sales_wan = parse_decimal(cell_at(row, p), default=Decimal("0")) or Decimal("0")
    prior_orders = parse_int(cell_at(row, p + 1), default=0)
    prior_units_garment = parse_int(cell_at(row, p + 2), default=0)
    prior_units_net = parse_int(cell_at(row, p + 4), default=0)
    prior_atv = parse_decimal(cell_at(row, p + 5), default=None)
    prior_upt = parse_decimal(cell_at(row, p + 6), default=None)
    prior_big_orders = parse_int(cell_at(row, p + 11), default=0)
    prior_four_plus_rate = parse_decimal(cell_at(row, p + 12), default=Decimal("0")) or Decimal("0")
    prior_single_rate = parse_decimal(cell_at(row, p + 13), default=Decimal("0")) or Decimal("0")
    prior_new_sales_wan = parse_decimal(cell_at(row, p + 14), default=Decimal("0")) or Decimal("0")
    prior_old_sales_wan = parse_decimal(cell_at(row, p + 16), default=Decimal("0")) or Decimal("0")

    return {
        "sales_wan": sales_wan,
        "sales_yuan": sales_wan * WAN_TO_YUAN,
        "target_wan": target_wan,
        "target_yuan": target_wan * WAN_TO_YUAN,
        "orders_cnt": orders,
        "units_garment_cnt": units_garment,
        "units_cnt": units_net,
        "atv_yuan": atv,
        "upt": upt,
        "new_orders_cnt": new_orders,
        "old_orders_cnt": old_orders,
        "big_order_cnt": big_orders,
        "four_plus_rate": four_plus_rate,
        "single_item_rate": single_rate,
        "new_cust_sales_wan": new_sales_wan,
        "new_cust_sales_yuan": new_sales_wan * WAN_TO_YUAN,
        "old_cust_sales_wan": old_sales_wan,
        "old_cust_sales_yuan": old_sales_wan * WAN_TO_YUAN,
        "prior_sales_wan": prior_sales_wan,
        "prior_sales_yuan": prior_sales_wan * WAN_TO_YUAN,
        "prior_orders_cnt": prior_orders,
        "prior_units_garment_cnt": prior_units_garment,
        "prior_units_cnt": prior_units_net,
        "prior_atv_yuan": prior_atv,
        "prior_upt": prior_upt,
        "prior_big_order_cnt": prior_big_orders,
        "prior_four_plus_rate": prior_four_plus_rate,
        "prior_single_item_rate": prior_single_rate,
        "prior_new_cust_sales_wan": prior_new_sales_wan,
        "prior_new_cust_sales_yuan": prior_new_sales_wan * WAN_TO_YUAN,
        "prior_old_cust_sales_wan": prior_old_sales_wan,
        "prior_old_cust_sales_yuan": prior_old_sales_wan * WAN_TO_YUAN,
    }


def parse_bi_4203(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_non_empty_sheet(sheets, "sheet1")
    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[3:]:
        reg = clean_text(cell_at(row, 0))
        if not reg:
            continue
        item = {"region": reg, **_extract_420x_metrics(row, offset=1)}
        if is_summary_label(reg):
            summaries.append(item)
        else:
            records.append(item)
    target_row = next((r for r in records if r["region"] == target_region), None)
    return ParsedReportResult(
        report_key="bi_4203_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "target_region": target_region,
            "target_region_sales_wan": str(target_row["sales_wan"]) if target_row else None,
            "target_region_target_wan": str(target_row["target_wan"]) if target_row else None,
            "target_region_prior_wan": str(target_row["prior_sales_wan"]) if target_row else None,
        },
    )


def parse_bi_4204(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_non_empty_sheet(sheets, "sheet1")
    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[3:]:
        reg = clean_text(cell_at(row, 0))
        store = clean_text(cell_at(row, 1))
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append({"label": reg or store, **_extract_420x_metrics(row, offset=2)})
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        records.append({"region": reg, "store_name": store, **_extract_420x_metrics(row, offset=2)})
    sum_sales_wan = sum((r["sales_wan"] for r in records), Decimal("0"))
    sum_prior_wan = sum((r["prior_sales_wan"] for r in records), Decimal("0"))
    return ParsedReportResult(
        report_key="bi_4204_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "sum_sales_wan": str(sum_sales_wan),
            "sum_prior_4204_wan": str(sum_prior_wan),
            "summary_sales_wan": str(summaries[0]["sales_wan"]) if summaries else None,
        },
    )
