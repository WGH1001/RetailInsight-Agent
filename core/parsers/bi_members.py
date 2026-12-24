# -*- coding: utf-8 -*-
"""R01 · BI 会员结构与企微拉新报表解析器（4104、4105 当/同期、4112 当/同期、4113 当/同期、4302 当/同期）。"""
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
    find_col,
    normalize_card_tier,
)
from core.pii import hash_pii


def _first_sheet(sheets: dict[str, Any], preferred: str = "") -> Any:
    if preferred and preferred in sheets and sheets[preferred].rows:
        return sheets[preferred]
    for tb in sheets.values():
        if tb.rows:
            return tb
    raise ValueError("Workbook has no non-empty worksheet")


def parse_bi_4104(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb_main = _first_sheet(sheets, "4、主维护区域")
    hmap = build_header_index(tb_main.rows[0])
    c_reg = find_col(hmap, ("主维护区域-消费品牌", "主维护区域"))
    c_sup = find_col(hmap, ("主维护店铺督导-消费品牌", "督导"), required=False)
    c_store = find_col(hmap, ("主维护店铺-消费品牌", "主维护店铺"))
    c_brand = find_col(hmap, ("品牌卡名称",), required=False)
    c_tier = find_col(hmap, ("品牌等级",))
    c_dur = find_col(hmap, ("未消费时间段-消费品牌", "未消费时间段"), required=False)
    c_cnt = find_col(hmap, ("人数",))

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb_main.rows[1:]:
        first_txt = clean_text(cell_at(row, 0))
        reg = clean_text(cell_at(row, c_reg))
        store = clean_text(cell_at(row, c_store))
        cnt = parse_int(cell_at(row, c_cnt), default=0)
        if is_summary_label(first_txt) or is_summary_label(reg) or is_summary_label(store):
            summaries.append({"sheet": tb_main.name, "label": first_txt or reg or store, "member_cnt": cnt})
            continue
        if target_region and reg and reg != target_region:
            continue
        records.append(
            {
                "region": reg,
                "supervisor": clean_text(cell_at(row, c_sup)),
                "store_name": store,
                "brand_card": clean_text(cell_at(row, c_brand)),
                "card_tier": normalize_card_tier(cell_at(row, c_tier)),
                "inactive_bucket": clean_text(cell_at(row, c_dur)),
                "member_cnt": cnt,
            }
        )

    bday_records: list[dict[str, Any]] = []
    bday_summaries: list[dict[str, Any]] = []
    if "5、主维护区域-本月生日" in sheets and sheets["5、主维护区域-本月生日"].rows:
        tb_b = sheets["5、主维护区域-本月生日"]
        bh = build_header_index(tb_b.rows[0])
        bc_reg = find_col(bh, ("主维护区域-消费品牌", "主维护区域"))
        bc_sup = find_col(bh, ("主维护店铺督导-消费品牌", "督导"), required=False)
        bc_store = find_col(bh, ("主维护店铺-消费品牌", "主维护店铺"))
        bc_brand = find_col(bh, ("品牌卡名称",), required=False)
        bc_flag = find_col(bh, ("是否本月生日顾客",))
        bc_cnt = find_col(bh, ("人数",))
        for row in tb_b.rows[1:]:
            first_txt = clean_text(cell_at(row, 0))
            reg = clean_text(cell_at(row, bc_reg))
            store = clean_text(cell_at(row, bc_store))
            cnt = parse_int(cell_at(row, bc_cnt), default=0)
            if is_summary_label(first_txt) or is_summary_label(reg) or is_summary_label(store):
                bday_summaries.append({"sheet": tb_b.name, "label": first_txt or reg or store, "member_cnt": cnt})
                continue
            if target_region and reg and reg != target_region:
                continue
            bday_records.append(
                {
                    "region": reg,
                    "supervisor": clean_text(cell_at(row, bc_sup)),
                    "store_name": store,
                    "brand_card": clean_text(cell_at(row, bc_brand)),
                    "is_birthday_month": clean_text(cell_at(row, bc_flag)).upper() == "Y",
                    "member_cnt": cnt,
                }
            )

    total_members = sum(r["member_cnt"] for r in records)
    bday_yes = sum(r["member_cnt"] for r in bday_records if r["is_birthday_month"])
    bday_total = sum(r["member_cnt"] for r in bday_records)
    return ParsedReportResult(
        report_key="bi_4104_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries + bday_summaries),
        extra_tables={"birthday": tuple(bday_records)},
        row_count=len(records),
        reconciliation={
            "total_members": total_members,
            "summary_members": summaries[0]["member_cnt"] if summaries else None,
            "birthday_yes_members": bday_yes,
            "birthday_sheet_total": bday_total,
            "birthday_summary_total": bday_summaries[0]["member_cnt"] if bday_summaries else None,
        },
    )


def _parse_bi_4105(path: Path, *, report_key: str, target_region: str) -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "新开发及消费-主维护店铺")
    hmap = build_header_index(tb.rows[0])
    c_reg = find_col(hmap, ("主维护区域-消费品牌", "主维护区域"))
    c_store = find_col(hmap, ("主维护店铺-消费品牌", "主维护店铺"))
    c_reg_cnt = find_col(hmap, ("新注册会员人数",))
    c_new_cnt = find_col(hmap, ("新会员人数",))
    c_wx_cum = find_col(hmap, ("新会员已加企微好友人数",))
    c_wx_per = find_col(hmap, ("新会员查询时间内已加企微好友人数",), required=False)
    c_bind = find_col(hmap, ("新会员已绑定品牌商城人数",), required=False)
    c_amt = find_col(hmap, ("品牌会员消费金额(万)",), required=False)

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[1:]:
        reg = clean_text(cell_at(row, c_reg))
        store = clean_text(cell_at(row, c_store))
        amt_wan = parse_decimal(cell_at(row, c_amt), default=Decimal("0")) or Decimal("0")
        item = {
            "region": reg,
            "store_name": store,
            "new_reg_cnt": parse_int(cell_at(row, c_reg_cnt), default=0),
            "new_member_paid_cnt": parse_int(cell_at(row, c_new_cnt), default=0),
            "wecom_added_cum_cnt": parse_int(cell_at(row, c_wx_cum), default=0),
            "wecom_added_period_cnt": parse_int(cell_at(row, c_wx_per), default=0),
            "mall_bound_cnt": parse_int(cell_at(row, c_bind), default=0),
            "member_sales_wan": amt_wan,
            "member_sales_yuan": amt_wan * WAN_TO_YUAN,
        }
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append(item)
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        records.append(item)

    return ParsedReportResult(
        report_key=report_key,
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "sum_new_member_paid": sum(r["new_member_paid_cnt"] for r in records),
            "sum_wecom_cum": sum(r["wecom_added_cum_cnt"] for r in records),
            "sum_wecom_period": sum(r["wecom_added_period_cnt"] for r in records),
            "sum_member_sales_wan": str(sum((r["member_sales_wan"] for r in records), Decimal("0"))),
        },
    )


def parse_bi_4105_current(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4105(path, report_key="bi_4105_current", target_region=target_region)


def parse_bi_4105_prior(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4105(path, report_key="bi_4105_prior", target_region=target_region)


def _parse_bi_4112(path: Path, *, report_key: str, target_region: str) -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "sheet1")
    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[2:]:
        reg = clean_text(cell_at(row, 0))
        sup = clean_text(cell_at(row, 1))
        store = clean_text(cell_at(row, 2))
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append({"label": reg or store, "old_paid_cnt": parse_int(cell_at(row, 6))})
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        records.append(
            {
                "region": reg,
                "supervisor": sup,
                "store_name": store,
                "staff_active_cnt": parse_int(cell_at(row, 3), default=0),
                "staff_participated_cnt": parse_int(cell_at(row, 4), default=0),
                "old_paid_cnt": parse_int(cell_at(row, 6), default=0),
                "old_wecom_cnt": parse_int(cell_at(row, 7), default=0),
                "old_mall_bound_cnt": parse_int(cell_at(row, 9), default=0),
                "new_paid_cnt": parse_int(cell_at(row, 11), default=0),
                "new_wecom_cnt": parse_int(cell_at(row, 12), default=0),
                "new_mall_bound_cnt": parse_int(cell_at(row, 14), default=0),
            }
        )
    return ParsedReportResult(
        report_key=report_key,
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={"store_count": len(records)},
    )


def parse_bi_4112_current(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4112(path, report_key="bi_4112_current", target_region=target_region)


def parse_bi_4112_prior(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4112(path, report_key="bi_4112_prior", target_region=target_region)


def _parse_bi_4113(path: Path, *, report_key: str, pii_salt: str, target_region: str) -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "sheet1")
    hmap = build_header_index(tb.rows[0])
    c_reg = find_col(hmap, ("主维护区域",))
    c_sup = find_col(hmap, ("督导",), required=False)
    c_store = find_col(hmap, ("主维护店铺",))
    c_brand = find_col(hmap, ("主维护品牌",), required=False)
    c_tier = find_col(hmap, ("品牌会员等级",))
    c_card = find_col(hmap, ("会员品牌卡号",), required=False)
    c_phone = find_col(hmap, ("手机号",), required=False)
    c_name = find_col(hmap, ("姓名",), required=False)
    c_new_old = find_col(hmap, ("新老会员",), required=False)
    c_last_dt = find_col(hmap, ("末次消费日期_品牌",), required=False)
    c_wx = find_col(hmap, ("是否添加企微好友",), required=False)
    c_bind = find_col(hmap, ("是否绑定品牌商城",), required=False)
    c_union = find_col(hmap, ("绑定品牌商城的unionId",), required=False)
    c_amt = find_col(hmap, ("消费金额",))

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    total_yuan = Decimal("0")
    pos_buyers = 0
    for row in tb.rows[1:]:
        reg = clean_text(cell_at(row, c_reg))
        store = clean_text(cell_at(row, c_store))
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append({"label": reg or store})
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        amt = parse_decimal(cell_at(row, c_amt), default=Decimal("0")) or Decimal("0")
        total_yuan += amt
        if amt > Decimal("0"):
            pos_buyers += 1
        records.append(
            {
                "region": reg,
                "supervisor": clean_text(cell_at(row, c_sup)),
                "store_name": store,
                "brand_code": clean_text(cell_at(row, c_brand)),
                "card_tier": normalize_card_tier(cell_at(row, c_tier)),
                "member_card_hash": hash_pii(clean_text(cell_at(row, c_card)), salt=pii_salt, namespace="card"),
                "phone_hash": hash_pii(clean_text(cell_at(row, c_phone)), salt=pii_salt, namespace="phone"),
                "name_hash": hash_pii(clean_text(cell_at(row, c_name)), salt=pii_salt, namespace="name"),
                "union_id_hash": hash_pii(clean_text(cell_at(row, c_union)), salt=pii_salt, namespace="union"),
                "member_type": clean_text(cell_at(row, c_new_old)),
                "last_purchase_date": parse_date_str(cell_at(row, c_last_dt)),
                "is_wecom_added": clean_text(cell_at(row, c_wx)).upper() == "Y",
                "is_mall_bound": clean_text(cell_at(row, c_bind)).upper() == "Y",
                "sales_yuan": amt,
            }
        )

    return ParsedReportResult(
        report_key=report_key,
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "total_sales_yuan": str(total_yuan),
            "total_sales_wan": str(total_yuan / WAN_TO_YUAN),
            "positive_buyer_rows": pos_buyers,
        },
    )


def parse_bi_4113_current(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4113(path, report_key="bi_4113_current", pii_salt=pii_salt, target_region=target_region)


def parse_bi_4113_prior(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4113(path, report_key="bi_4113_prior", pii_salt=pii_salt, target_region=target_region)


def _parse_bi_4302(path: Path, *, report_key: str, target_region: str) -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "sheet1")
    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    segs = (
        ("gold_plus", 2),
        ("birthday", 6),
        ("6A", 10),
        ("6B", 14),
        ("6C", 18),
        ("invalid_400plus", 22),
    )
    for row in tb.rows[2:]:
        reg = clean_text(cell_at(row, 0))
        store = clean_text(cell_at(row, 1))
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append({"label": reg or store})
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        rec: dict[str, Any] = {"region": reg, "store_name": store}
        for key, idx in segs:
            amt_wan = parse_decimal(cell_at(row, idx + 3), default=Decimal("0")) or Decimal("0")
            rec[f"{key}_base"] = parse_int(cell_at(row, idx), default=0)
            rec[f"{key}_buy"] = parse_int(cell_at(row, idx + 1), default=0)
            rec[f"{key}_amt_wan"] = amt_wan
            rec[f"{key}_amt_yuan"] = amt_wan * WAN_TO_YUAN
        records.append(rec)

    return ParsedReportResult(
        report_key=report_key,
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "store_count": len(records),
            "gold_plus_base": sum(r["gold_plus_base"] for r in records),
            "birthday_base": sum(r["birthday_base"] for r in records),
            "seg_6a_base": sum(r["6A_base"] for r in records),
            "seg_invalid_base": sum(r["invalid_400plus_base"] for r in records),
        },
    )


def parse_bi_4302_current(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4302(path, report_key="bi_4302_current", target_region=target_region)


def parse_bi_4302_prior(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_bi_4302(path, report_key="bi_4302_prior", target_region=target_region)
