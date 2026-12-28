# -*- coding: utf-8 -*-
"""R01 · POS 储值消费与 EC 执行/邀约报表解析器（pos_recharge、ec_moment、ec_chat、ec_task_store）。"""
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
)
from core.pii import hash_pii

CORE_INVITE_TASK_NAMES: frozenset[str] = frozenset(
    {
        "黑金卡_常规",
        "30天即将降级_黑金卡",
        "金卡_常规",
        "30天即将降级_金卡",
        "即将升级_准黑金卡",
        "有效休眠生日维护",
    }
)


def _first_sheet(sheets: dict[str, Any], preferred: str = "") -> Any:
    if preferred and preferred in sheets and sheets[preferred].rows:
        return sheets[preferred]
    for tb in sheets.values():
        if tb.rows:
            return tb
    raise ValueError("Workbook has no non-empty worksheet")


def parse_pos_recharge(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "Sheet1")
    hmap = build_header_index(tb.rows[0])
    c_dt = find_col(hmap, ("变更日期",))
    c_src = find_col(hmap, ("订单来源",), required=False)
    c_name = find_col(hmap, ("姓名",), required=False)
    c_phone = find_col(hmap, ("手机号",), required=False)
    c_biz = find_col(hmap, ("业务类型",), required=False)
    c_acct = find_col(hmap, ("账户类型",), required=False)
    c_amt = find_col(hmap, ("金额",))
    c_reg = find_col(hmap, ("区域",), required=False)
    c_store = find_col(hmap, ("店铺", "门店"))
    c_doc = find_col(hmap, ("业务单号",), required=False)

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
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
        records.append(
            {
                "change_date": parse_date_str(cell_at(row, c_dt)),
                "order_source": clean_text(cell_at(row, c_src)),
                "name_hash": hash_pii(clean_text(cell_at(row, c_name)), salt=pii_salt, namespace="name"),
                "phone_hash": hash_pii(clean_text(cell_at(row, c_phone)), salt=pii_salt, namespace="phone"),
                "biz_type": clean_text(cell_at(row, c_biz)),
                "account_type": clean_text(cell_at(row, c_acct)),
                "amount_signed_yuan": amt,
                "pickup_yuan": -amt,  # 消费为负值，提货金额取正（退货冲回自动抵减）
                "region": reg,
                "store_name": store,
                "biz_doc_no": clean_text(cell_at(row, c_doc)),
            }
        )

    sum_pickup = sum((r["pickup_yuan"] for r in records), Decimal("0"))
    return ParsedReportResult(
        report_key="pos_recharge_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "total_pickup_yuan": str(sum_pickup),
            "total_pickup_wan": str(sum_pickup / WAN_TO_YUAN),
        },
    )


def _parse_ec_publish(path: Path, *, report_key: str, area_code: str) -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "Sheet0")
    hmap = build_header_index(tb.rows[0])
    c_task = find_col(hmap, ("任务名称",))
    c_time = find_col(hmap, ("任务时间",), required=False)
    c_scode = find_col(hmap, ("门店编码",), required=False)
    c_sname = find_col(hmap, ("门店名称",))
    c_status = find_col(hmap, ("发送状态",))
    c_exec = find_col(hmap, ("执行时间",), required=False)
    c_area = find_col(hmap, ("大区",))

    records: list[dict[str, Any]] = []
    sent_cnt = 0
    eligible_cnt = 0
    for row in tb.rows[1:]:
        area = clean_text(cell_at(row, c_area))
        if area_code and area != area_code:
            continue
        store = clean_text(cell_at(row, c_sname))
        if not store:
            continue
        st = clean_text(cell_at(row, c_status))
        is_eligible = st in ("已发送", "未发送")
        is_sent = st == "已发送"
        if is_eligible:
            eligible_cnt += 1
        if is_sent:
            sent_cnt += 1
        records.append(
            {
                "task_name": clean_text(cell_at(row, c_task)),
                "task_date": parse_date_str(cell_at(row, c_time)),
                "store_code": clean_text(cell_at(row, c_scode)),
                "store_name": store,
                "send_status": st,
                "exec_date": parse_date_str(cell_at(row, c_exec)),
                "area_code": area,
                "is_eligible": is_eligible,
                "is_sent": is_sent,
            }
        )
    return ParsedReportResult(
        report_key=report_key,
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        row_count=len(records),
        reconciliation={"eligible_cnt": eligible_cnt, "sent_cnt": sent_cnt},
    )


def parse_ec_moment(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_ec_publish(path, report_key="ec_moment_current", area_code=area_code)


def parse_ec_chat(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    return _parse_ec_publish(path, report_key="ec_chat_current", area_code=area_code)


def parse_ec_task_store(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "Sheet0")
    hmap = build_header_index(tb.rows[0])
    c_reg = find_col(hmap, ("执行区域",))
    c_store = find_col(hmap, ("门店", "门店名称"))
    c_code = find_col(hmap, ("任务编码",), required=False)
    c_name = find_col(hmap, ("任务名称",))
    c_brand = find_col(hmap, ("品牌",), required=False)
    c_tar = find_col(hmap, ("目标人数",))
    c_mnt = find_col(hmap, ("维护人数",))
    c_buy = find_col(hmap, ("回购人数",), required=False)
    c_amt = find_col(hmap, ("回购金额（单位：万）", "回购金额(单位:万)"), required=False)

    records: list[dict[str, Any]] = []
    for row in tb.rows[1:]:
        reg = clean_text(cell_at(row, c_reg))
        if target_region and reg and reg != target_region:
            continue
        store = clean_text(cell_at(row, c_store))
        if not store:
            continue
        tname = clean_text(cell_at(row, c_name))
        amt_wan = parse_decimal(cell_at(row, c_amt), default=Decimal("0")) or Decimal("0")
        records.append(
            {
                "region": reg,
                "store_name": store,
                "task_code": clean_text(cell_at(row, c_code)),
                "task_name": tname,
                "is_core_task": tname in CORE_INVITE_TASK_NAMES,
                "brand_code": clean_text(cell_at(row, c_brand)),
                "target_cnt": parse_int(cell_at(row, c_tar), default=0),
                "maintained_cnt": parse_int(cell_at(row, c_mnt), default=0),
                "repurchase_cnt": parse_int(cell_at(row, c_buy), default=0),
                "repurchase_amt_wan": amt_wan,
                "repurchase_amt_yuan": amt_wan * WAN_TO_YUAN,
            }
        )

    core_tar = sum(r["target_cnt"] for r in records if r["is_core_task"])
    core_mnt = sum(r["maintained_cnt"] for r in records if r["is_core_task"])
    return ParsedReportResult(
        report_key="ec_task_store_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        row_count=len(records),
        reconciliation={
            "all_target_cnt": sum(r["target_cnt"] for r in records),
            "all_maintained_cnt": sum(r["maintained_cnt"] for r in records),
            "core_target_cnt": core_tar,
            "core_maintained_cnt": core_mnt,
        },
    )
