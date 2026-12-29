# -*- coding: utf-8 -*-
"""R01 · BI 会员资产、积分、券与礼品核销报表解析器（4404、4115、4411、4406、4407）。"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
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

POINTS_USE_TYPES = frozenset({"下单使用减", "兑券使用减", "积分兑换减"})


def _first_sheet(sheets: dict[str, Any], preferred: str = "") -> Any:
    if preferred and preferred in sheets and sheets[preferred].rows:
        return sheets[preferred]
    for tb in sheets.values():
        if tb.rows:
            return tb
    raise ValueError("Workbook has no non-empty worksheet")


def parse_bi_4404(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)

    # 1. 门店阶段充值
    store_records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    tb_st = sheets.get("储值卡-充值-阶段充值数据-店铺")
    if tb_st and len(tb_st.rows) >= 2:
        for row in tb_st.rows[2:]:
            sup = clean_text(cell_at(row, 0))
            store = clean_text(cell_at(row, 1))
            if is_summary_label(sup) or is_summary_label(store):
                summaries.append(
                    {
                        "sheet": tb_st.name,
                        "label": sup or store,
                        "principal_yuan": parse_decimal(cell_at(row, 3), default=Decimal("0")),
                        "prior_principal_yuan": parse_decimal(cell_at(row, 6), default=Decimal("0")),
                    }
                )
                continue
            if not store:
                continue
            cur_discount = parse_decimal(cell_at(row, 2), default=Decimal("0")) or Decimal("0")
            cur_principal = parse_decimal(cell_at(row, 3), default=Decimal("0")) or Decimal("0")
            cur_gift = parse_decimal(cell_at(row, 4), default=Decimal("0")) or Decimal("0")
            pri_discount = parse_decimal(cell_at(row, 5), default=Decimal("0")) or Decimal("0")
            pri_principal = parse_decimal(cell_at(row, 6), default=Decimal("0")) or Decimal("0")
            pri_gift = parse_decimal(cell_at(row, 7), default=Decimal("0")) or Decimal("0")
            store_records.append(
                {
                    "supervisor": sup,
                    "store_name": store,
                    "discount_principal_yuan": cur_discount,
                    "principal_yuan": cur_principal,
                    "gift_yuan": cur_gift,
                    "total_yuan": cur_discount + cur_principal + cur_gift,
                    "prior_principal_yuan": pri_discount + pri_principal,
                    "prior_gift_yuan": pri_gift,
                }
            )

    # 2. 区域阶段充值汇总（含同期）
    area_recharge: list[dict[str, Any]] = []
    tb_ar = sheets.get("储值卡-充值-阶段充值数据-区域")
    if tb_ar and len(tb_ar.rows) >= 2:
        for row in tb_ar.rows[1:]:
            reg = clean_text(cell_at(row, 0))
            if not reg or is_summary_label(reg):
                continue
            area_recharge.append(
                {
                    "region": reg,
                    "recharge_wan": parse_decimal(cell_at(row, 1), default=Decimal("0")) or Decimal("0"),
                    "prior_recharge_wan": parse_decimal(cell_at(row, 2), default=Decimal("0")) or Decimal("0"),
                }
            )

    # 3. 全渠道主维护区域储值余额（去 PII）
    balance_records: list[dict[str, Any]] = []
    tb_bal = sheets.get("储值卡-余额查询及消费-全渠道主维护区域-储值卡余额")
    if tb_bal and len(tb_bal.rows) >= 2:
        for row in tb_bal.rows[2:]:
            reg = clean_text(cell_at(row, 0))
            store = clean_text(cell_at(row, 1))
            if is_summary_label(reg) or is_summary_label(store):
                continue
            if not store:
                continue
            if target_region and reg and reg != target_region:
                continue
            is_void = clean_text(cell_at(row, 5)).upper() == "Y"
            mem_bal = parse_decimal(cell_at(row, 8), default=Decimal("0")) or Decimal("0")
            pri_bal = parse_decimal(cell_at(row, 9), default=Decimal("0")) or Decimal("0")
            gft_bal = parse_decimal(cell_at(row, 10), default=Decimal("0")) or Decimal("0")
            tot_bal = parse_decimal(cell_at(row, 11), default=mem_bal + pri_bal + gft_bal) or Decimal("0")
            balance_records.append(
                {
                    "region": reg,
                    "store_name": store,
                    "phone_hash": hash_pii(clean_text(cell_at(row, 3)), salt=pii_salt, namespace="phone"),
                    "name_hash": hash_pii(clean_text(cell_at(row, 4)), salt=pii_salt, namespace="name"),
                    "is_void": is_void,
                    "member_balance_yuan": mem_bal,
                    "principal_balance_yuan": pri_bal,
                    "gift_balance_yuan": gft_bal,
                    "total_balance_yuan": tot_bal,
                }
            )

    # 4. 储值余额区域汇总
    balance_area_summary: list[dict[str, Any]] = []
    tb_bs = sheets.get("储值卡-余额查询及消费-主维护区域-储值卡余额汇总")
    if tb_bs and len(tb_bs.rows) >= 2:
        for row in tb_bs.rows[2:]:
            reg = clean_text(cell_at(row, 0))
            if not reg or is_summary_label(reg):
                continue
            balance_area_summary.append(
                {
                    "region": reg,
                    "principal_balance_wan": parse_decimal(cell_at(row, 1), default=Decimal("0")) or Decimal("0"),
                    "gift_balance_wan": parse_decimal(cell_at(row, 2), default=Decimal("0")) or Decimal("0"),
                    "member_balance_wan": parse_decimal(cell_at(row, 3), default=Decimal("0")) or Decimal("0"),
                    "total_balance_wan": parse_decimal(cell_at(row, 4), default=Decimal("0")) or Decimal("0"),
                }
            )

    # 5. 阶段 CS 卡消费数据（去 PII）
    cs_records: list[dict[str, Any]] = []
    tb_cs = sheets.get("储值卡-余额查询及消费-阶段CS卡消费数据")
    if tb_cs and len(tb_cs.rows) >= 2:
        for row in tb_cs.rows[2:]:
            reg = clean_text(cell_at(row, 0))
            store = clean_text(cell_at(row, 1))
            if is_summary_label(reg) or is_summary_label(store):
                continue
            if not store:
                continue
            if target_region and reg and reg != target_region:
                continue
            pri_chg = parse_decimal(cell_at(row, 8), default=Decimal("0")) or Decimal("0")
            gft_chg = parse_decimal(cell_at(row, 9), default=Decimal("0")) or Decimal("0")
            tot_chg = parse_decimal(cell_at(row, 10), default=pri_chg + gft_chg) or Decimal("0")
            cs_records.append(
                {
                    "region": reg,
                    "store_name": store,
                    "name_hash": hash_pii(clean_text(cell_at(row, 3)), salt=pii_salt, namespace="name"),
                    "phone_hash": hash_pii(clean_text(cell_at(row, 4)), salt=pii_salt, namespace="phone"),
                    "change_date": parse_date_str(cell_at(row, 6)),
                    "principal_change_yuan": pri_chg,
                    "gift_change_yuan": gft_chg,
                    "total_change_yuan": tot_chg,
                }
            )

    sum_principal = sum(
        (r["discount_principal_yuan"] + r["principal_yuan"] for r in store_records),
        Decimal("0"),
    )
    sum_bal_principal = sum((r["principal_balance_yuan"] for r in balance_records if not r["is_void"]), Decimal("0"))
    sum_bal_total = sum((r["total_balance_yuan"] for r in balance_records if not r["is_void"]), Decimal("0"))
    return ParsedReportResult(
        report_key="bi_4404_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(store_records),
        summary_rows=tuple(summaries),
        extra_tables={
            "area_recharge": tuple(area_recharge),
            "balance_by_member": tuple(balance_records),
            "balance_area_summary": tuple(balance_area_summary),
            "cs_consumption": tuple(cs_records),
        },
        row_count=len(store_records),
        reconciliation={
            "store_principal_recharge_yuan": str(sum_principal),
            "store_principal_recharge_wan": str(sum_principal / WAN_TO_YUAN),
            "balance_principal_yuan": str(sum_bal_principal),
            "balance_total_yuan": str(sum_bal_total),
        },
    )


def parse_bi_4115(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    """兼容单区域（QY1201）与全国多区域（ALL）两种 4115 格式。"""
    sheets = read_workbook_sheets(path)
    gain_records: list[dict[str, Any]] = []
    deduct_records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []

    tb_gain = sheets.get("区域每月积分新增1-区域每月积分新增1") or _first_sheet(sheets)
    if tb_gain and len(tb_gain.rows) >= 2:
        h2 = tb_gain.rows[1]
        # 动态定位月份列（第 4 列，即倒数第 2 列或首个 YYYY-MM 列）
        val_col = 4 if len(h2) > 4 else len(h2) - 1
        for row in tb_gain.rows[2:]:
            reg = clean_text(cell_at(row, 0))
            store = clean_text(cell_at(row, 1))
            chg_type = clean_text(cell_at(row, 2))
            pts_wan = parse_decimal(cell_at(row, val_col), default=Decimal("0")) or Decimal("0")
            if is_summary_label(reg) or is_summary_label(store) or is_summary_label(chg_type):
                summaries.append({"sheet": tb_gain.name, "label": reg or store or chg_type, "points_wan": pts_wan})
                continue
            if not reg and not store:
                continue
            if target_region and reg and reg != target_region:
                continue
            pts_int = int((pts_wan * WAN_TO_YUAN).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            gain_records.append(
                {
                    "region": reg,
                    "store_name": store,
                    "change_type": chg_type,
                    "note": clean_text(cell_at(row, 3)),
                    "points_wan": pts_wan,
                    "points": pts_int,
                }
            )

    tb_use = sheets.get("区域每月消化-区域每月积分消化1")
    if tb_use and len(tb_use.rows) >= 2:
        h2 = tb_use.rows[1]
        val_col = 5 if len(h2) > 5 else len(h2) - 1
        for row in tb_use.rows[2:]:
            reg = clean_text(cell_at(row, 0))
            store = clean_text(cell_at(row, 1))
            chg_type = clean_text(cell_at(row, 2))
            pts_wan = parse_decimal(cell_at(row, val_col), default=Decimal("0")) or Decimal("0")
            if is_summary_label(reg) or is_summary_label(store) or is_summary_label(chg_type):
                summaries.append({"sheet": tb_use.name, "label": reg or store or chg_type, "points_wan": pts_wan})
                continue
            if not reg and not store:
                continue
            if target_region and reg and reg != target_region:
                continue
            abs_wan = abs(pts_wan)
            pts_int = int((abs_wan * WAN_TO_YUAN).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            deduct_records.append(
                {
                    "region": reg,
                    "store_name": store,
                    "change_type": chg_type,
                    "system_source": clean_text(cell_at(row, 3)),
                    "note": clean_text(cell_at(row, 4)),
                    "points_wan_signed": pts_wan,
                    "points_wan": abs_wan,
                    "points": pts_int,
                    "is_consumption_use": chg_type in POINTS_USE_TYPES,
                }
            )

    gain_wan = sum((r["points_wan"] for r in gain_records), Decimal("0"))
    deduct_all_wan = sum((r["points_wan"] for r in deduct_records), Decimal("0"))
    used_wan = sum((r["points_wan"] for r in deduct_records if r["is_consumption_use"]), Decimal("0"))
    return ParsedReportResult(
        report_key="bi_4115_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(gain_records),
        summary_rows=tuple(summaries),
        extra_tables={"points_deduct": tuple(deduct_records)},
        row_count=len(gain_records),
        reconciliation={
            "gain_rows": len(gain_records),
            "deduct_rows": len(deduct_records),
            "gain_wan": str(gain_wan),
            "used_wan": str(used_wan),
            "deduct_all_wan": str(deduct_all_wan),
        },
    )


def parse_bi_4411(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "sheet1")
    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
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
        records.append(
            {
                "region": reg,
                "store_name": store,
                "status": clean_text(cell_at(row, 2)),
                "coupon_category": clean_text(cell_at(row, 3)),
                "coupon_name": clean_text(cell_at(row, 4)),
                "redeemed_cnt": parse_int(cell_at(row, 5), default=0),
                "coupon_amount_wan": parse_decimal(cell_at(row, 6), default=Decimal("0")) or Decimal("0"),
                "driven_sales_wan": parse_decimal(cell_at(row, 7), default=Decimal("0")) or Decimal("0"),
                "prior_redeemed_cnt": parse_int(cell_at(row, 9), default=0),
                "prior_coupon_amount_wan": parse_decimal(cell_at(row, 10), default=Decimal("0")) or Decimal("0"),
                "prior_driven_sales_wan": parse_decimal(cell_at(row, 11), default=Decimal("0")) or Decimal("0"),
            }
        )
    return ParsedReportResult(
        report_key="bi_4411_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "total_redeemed_cnt": sum(r["redeemed_cnt"] for r in records),
            "total_driven_sales_wan": str(sum((r["driven_sales_wan"] for r in records), Decimal("0"))),
        },
    )


def parse_bi_4409(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    """R10.5 · 解析 4409-券使用-开发门店及券类别（双行表头：第 1 行分组头 + 第 2 行指标头，全程 Decimal 精算）。"""
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "sheet1")
    row0 = tb.rows[0] if len(tb.rows) >= 1 else ()
    row1 = tb.rows[1] if len(tb.rows) >= 2 else ()
    ncols = max(len(row0), len(row1))

    # 1. 识别前 5 列维度索引（兼容合并单元格出现在第 1 行或第 2 行）
    c_reg: int | None = None
    c_store: int | None = None
    c_status: int | None = None
    c_cat: int | None = None
    c_name: int | None = None
    for i in range(ncols):
        t0 = clean_text(cell_at(row0, i))
        t1 = clean_text(cell_at(row1, i))
        merged = f"{t0} {t1}".strip()
        if c_reg is None and ("开发区域" in merged or (merged == "区域")):
            c_reg = i
        elif c_store is None and ("开发门店" in merged or merged in ("门店", "店铺")):
            c_store = i
        elif c_status is None and ("运营状态" in merged or merged == "状态"):
            c_status = i
        elif c_cat is None and ("券类别" in merged or merged == "类别"):
            c_cat = i
        elif c_name is None and ("券名称" in merged or merged == "名称"):
            c_name = i

    c_reg = 0 if c_reg is None else c_reg
    c_store = 1 if c_store is None else c_store
    c_status = 2 if c_status is None else c_status
    c_cat = 3 if c_cat is None else c_cat
    c_name = 4 if c_name is None else c_name
    dim_cols = {c_reg, c_store, c_status, c_cat, c_name}

    # 2. 前向填充第 1 行分组头（当期 / 同期 / 忽略同比增减列）
    groups: list[str] = []
    cur_group = ""
    for i in range(ncols):
        g0 = clean_text(cell_at(row0, i))
        if i in dim_cols:
            cur_group = "dim"
        elif g0:
            if any(tok in g0 for tok in ("同比", "环比", "增减", "差异")):
                cur_group = "yoy"
            elif any(tok in g0 for tok in ("同期", "去年")):
                cur_group = "prior"
            elif any(tok in g0 for tok in ("当期", "本期", "今年")):
                cur_group = "current"
        groups.append(cur_group)

    # 3. 识别当期与同期 5 项核心指标列（优先匹配带「当前」标识的核销数量/用券金额，自动跳过核销率/占比列）
    cur_cols: dict[str, tuple[int, int]] = {}  # kind -> (priority, col_idx)
    pri_cols: dict[str, tuple[int, int]] = {}

    for i in range(ncols):
        if i in dim_cols:
            continue
        lbl1 = clean_text(cell_at(row1, i))
        lbl0 = clean_text(cell_at(row0, i))
        lbl = lbl1 or lbl0
        if not lbl:
            continue
        grp = groups[i] if i < len(groups) else ""
        if grp == "yoy" or any(tok in lbl for tok in ("同比", "环比", "增减", "差异")):
            continue
        if any(tok in lbl for tok in ("同期", "去年")):
            grp = "prior"
        elif any(tok in lbl for tok in ("当期", "本期")):
            grp = "current"

        norm = lbl.replace("（", "(").replace("）", ")").replace(" ", "")
        if any(tok in norm for tok in ("率", "占比", "比例", "撬动", "客单")):
            continue

        is_cur_tag = "当前" in norm
        is_non_cur = any(tok in norm for tok in ("累计", "历史", "非当前", "后续"))
        prio = 3 if is_cur_tag else (1 if is_non_cur else 2)

        kind = ""
        if "发券数量" in norm or "发放数量" in norm:
            kind = "issued_cnt"
            prio = 2
        elif "发券金额" in norm or "发放金额" in norm:
            kind = "issued_amount_wan"
            prio = 2
        elif "核销数量" in norm:
            kind = "redeemed_cnt"
        elif "用券金额" in norm:
            kind = "coupon_amount_wan"
        elif "带动销售额" in norm or "带动金额" in norm:
            kind = "driven_sales_wan"
        if not kind:
            continue

        if grp == "current":
            if kind not in cur_cols or prio > cur_cols[kind][0]:
                cur_cols[kind] = (prio, i)
        elif grp == "prior":
            if kind not in pri_cols or prio > pri_cols[kind][0]:
                pri_cols[kind] = (prio, i)
        else:
            if kind not in cur_cols:
                cur_cols[kind] = (prio, i)
            elif prio > cur_cols[kind][0]:
                cur_cols[kind] = (prio, i)
            elif kind not in pri_cols or prio > pri_cols[kind][0]:
                # 避免同一当期组内的低优先级「累计」列误占同期位
                if not (cur_cols[kind][0] == 3 and prio == 1):
                    pri_cols[kind] = (prio, i)

    if not cur_cols:
        # 兜底位置索引（无标准表头文字时）
        cur_cols = {
            "issued_cnt": (1, 5),
            "issued_amount_wan": (1, 6),
            "redeemed_cnt": (1, 7),
            "coupon_amount_wan": (1, 8),
            "driven_sales_wan": (1, 9),
        }
        pri_cols = {
            "issued_cnt": (1, 10),
            "issued_amount_wan": (1, 11),
            "redeemed_cnt": (1, 12),
            "coupon_amount_wan": (1, 13),
            "driven_sales_wan": (1, 14),
        }

    def _col(mapping: dict[str, tuple[int, int]], k: str) -> int | None:
        return mapping[k][1] if k in mapping else None

    c_cur_iss = _col(cur_cols, "issued_cnt")
    c_cur_iss_amt = _col(cur_cols, "issued_amount_wan")
    c_cur_red = _col(cur_cols, "redeemed_cnt")
    c_cur_amt = _col(cur_cols, "coupon_amount_wan")
    c_cur_drv = _col(cur_cols, "driven_sales_wan")

    c_pri_iss = _col(pri_cols, "issued_cnt")
    c_pri_iss_amt = _col(pri_cols, "issued_amount_wan")
    c_pri_red = _col(pri_cols, "redeemed_cnt")
    c_pri_amt = _col(pri_cols, "coupon_amount_wan")
    c_pri_drv = _col(pri_cols, "driven_sales_wan")

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[2:]:
        reg = clean_text(cell_at(row, c_reg))
        store = clean_text(cell_at(row, c_store))
        item = {
            "region": reg,
            "store_name": store,
            "status": clean_text(cell_at(row, c_status)),
            "coupon_category": clean_text(cell_at(row, c_cat)),
            "coupon_name": clean_text(cell_at(row, c_name)),
            "issued_cnt": parse_int(cell_at(row, c_cur_iss), default=0) if c_cur_iss is not None else 0,
            "issued_amount_wan": (
                (parse_decimal(cell_at(row, c_cur_iss_amt), default=Decimal("0")) or Decimal("0"))
                if c_cur_iss_amt is not None
                else Decimal("0")
            ),
            "redeemed_cnt": parse_int(cell_at(row, c_cur_red), default=0) if c_cur_red is not None else 0,
            "coupon_amount_wan": (
                (parse_decimal(cell_at(row, c_cur_amt), default=Decimal("0")) or Decimal("0"))
                if c_cur_amt is not None
                else Decimal("0")
            ),
            "driven_sales_wan": (
                (parse_decimal(cell_at(row, c_cur_drv), default=Decimal("0")) or Decimal("0"))
                if c_cur_drv is not None
                else Decimal("0")
            ),
            "prior_issued_cnt": parse_int(cell_at(row, c_pri_iss), default=0) if c_pri_iss is not None else 0,
            "prior_issued_amount_wan": (
                (parse_decimal(cell_at(row, c_pri_iss_amt), default=Decimal("0")) or Decimal("0"))
                if c_pri_iss_amt is not None
                else Decimal("0")
            ),
            "prior_redeemed_cnt": parse_int(cell_at(row, c_pri_red), default=0) if c_pri_red is not None else 0,
            "prior_coupon_amount_wan": (
                (parse_decimal(cell_at(row, c_pri_amt), default=Decimal("0")) or Decimal("0"))
                if c_pri_amt is not None
                else Decimal("0")
            ),
            "prior_driven_sales_wan": (
                (parse_decimal(cell_at(row, c_pri_drv), default=Decimal("0")) or Decimal("0"))
                if c_pri_drv is not None
                else Decimal("0")
            ),
        }
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append({"label": reg or store, **item})
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        records.append(item)

    sum_issued = sum(r["issued_cnt"] for r in records)
    sum_issued_amt = sum((r["issued_amount_wan"] for r in records), Decimal("0"))
    sum_redeemed = sum(r["redeemed_cnt"] for r in records)
    sum_coupon_amt = sum((r["coupon_amount_wan"] for r in records), Decimal("0"))
    sum_driven = sum((r["driven_sales_wan"] for r in records), Decimal("0"))
    sum_pri_issued = sum(r["prior_issued_cnt"] for r in records)
    sum_pri_redeemed = sum(r["prior_redeemed_cnt"] for r in records)
    sum_pri_driven = sum((r["prior_driven_sales_wan"] for r in records), Decimal("0"))

    return ParsedReportResult(
        report_key="bi_4409_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "total_issued_cnt": sum_issued,
            "total_issued_amount_wan": str(sum_issued_amt),
            "total_redeemed_cnt": sum_redeemed,
            "total_coupon_amount_wan": str(sum_coupon_amt),
            "total_driven_sales_wan": str(sum_driven),
            "prior_total_issued_cnt": sum_pri_issued,
            "prior_total_redeemed_cnt": sum_pri_redeemed,
            "prior_total_driven_sales_wan": str(sum_pri_driven),
            "summary_issued_cnt": summaries[0]["issued_cnt"] if summaries else None,
            "summary_redeemed_cnt": summaries[0]["redeemed_cnt"] if summaries else None,
            "summary_driven_sales_wan": str(summaries[0]["driven_sales_wan"]) if summaries else None,
        },
    )


def parse_bi_4406(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "sheet1")
    hmap = build_header_index(tb.rows[0])
    c_reg = find_col(hmap, ("消费区域",))
    c_store = find_col(hmap, ("消费门店",))
    c_open = find_col(hmap, ("礼品期初库存",))
    c_close = find_col(hmap, ("礼品期末库存",))
    c_lvl = find_col(hmap, ("店铺等级",), required=False)
    c_sup = find_col(hmap, ("督导",), required=False)
    c_red = find_col(hmap, ("礼品核销量",))
    c_drv = find_col(hmap, ("带动销售额",))
    c_tot = find_col(hmap, ("门店总销售额",))
    c_gord = find_col(hmap, ("有礼品订单数",))
    c_tord = find_col(hmap, ("门店总净单数",), required=False)

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[1:]:
        reg = clean_text(cell_at(row, c_reg))
        store = clean_text(cell_at(row, c_store))
        item = {
            "region": reg,
            "store_name": store,
            "opening_stock": parse_int(cell_at(row, c_open), default=0),
            "closing_stock": parse_int(cell_at(row, c_close), default=0),
            "store_level": clean_text(cell_at(row, c_lvl)),
            "supervisor": clean_text(cell_at(row, c_sup)),
            "redeemed_cnt": parse_int(cell_at(row, c_red), default=0),
            "driven_sales_yuan": parse_decimal(cell_at(row, c_drv), default=Decimal("0")) or Decimal("0"),
            "store_sales_yuan": parse_decimal(cell_at(row, c_tot), default=Decimal("0")) or Decimal("0"),
            "gift_order_cnt": parse_int(cell_at(row, c_gord), default=0),
            "store_net_order_cnt": parse_int(cell_at(row, c_tord), default=0),
        }
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append(item)
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        records.append(item)

    sum_store_sales = sum((r["store_sales_yuan"] for r in records), Decimal("0"))
    sum_driven = sum((r["driven_sales_yuan"] for r in records), Decimal("0"))
    return ParsedReportResult(
        report_key="bi_4406_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "store_count": len(records),
            "sum_opening_stock": sum(r["opening_stock"] for r in records),
            "sum_closing_stock": sum(r["closing_stock"] for r in records),
            "sum_redeemed_cnt": sum(r["redeemed_cnt"] for r in records),
            "sum_gift_order_cnt": sum(r["gift_order_cnt"] for r in records),
            "sum_driven_sales_yuan": str(sum_driven),
            "sum_store_sales_yuan": str(sum_store_sales),
            "sum_store_sales_wan": str(sum_store_sales / WAN_TO_YUAN),
            "summary_redeemed_cnt": summaries[0]["redeemed_cnt"] if summaries else None,
            "summary_driven_sales_yuan": str(summaries[0]["driven_sales_yuan"]) if summaries else None,
            "summary_store_sales_yuan": str(summaries[0]["store_sales_yuan"]) if summaries else None,
        },
    )


def parse_bi_4407(path: Path, *, pii_salt: str = "", target_region: str = "东北区域", area_code: str = "QY1201") -> ParsedReportResult:
    sheets = read_workbook_sheets(path)
    tb = _first_sheet(sheets, "sheet1")
    hmap = build_header_index(tb.rows[0])
    c_reg = find_col(hmap, ("消费区域",))
    c_store = find_col(hmap, ("消费门店",))
    c_name = find_col(hmap, ("会员姓名",), required=False)
    c_phone = find_col(hmap, ("会员手机号",), required=False)
    c_tier = find_col(hmap, ("品牌等级",), required=False)
    c_red = find_col(hmap, ("礼品核销量",))
    c_drv = find_col(hmap, ("带动销售额",))
    c_gord = find_col(hmap, ("有礼品订单数",))

    records: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for row in tb.rows[1:]:
        reg = clean_text(cell_at(row, c_reg))
        store = clean_text(cell_at(row, c_store))
        red = parse_int(cell_at(row, c_red), default=0)
        drv = parse_decimal(cell_at(row, c_drv), default=Decimal("0")) or Decimal("0")
        gord = parse_int(cell_at(row, c_gord), default=0)
        if is_summary_label(reg) or is_summary_label(store):
            summaries.append(
                {
                    "label": reg or store,
                    "redeemed_cnt": red,
                    "driven_sales_yuan": drv,
                    "gift_order_cnt": gord,
                }
            )
            continue
        if not store:
            continue
        if target_region and reg and reg != target_region:
            continue
        tier = normalize_card_tier(cell_at(row, c_tier))
        records.append(
            {
                "region": reg,
                "store_name": store,
                "name_hash": hash_pii(clean_text(cell_at(row, c_name)), salt=pii_salt, namespace="name"),
                "phone_hash": hash_pii(clean_text(cell_at(row, c_phone)), salt=pii_salt, namespace="phone"),
                "card_tier": tier,
                "is_gold_plus": tier in ("金卡", "黑金卡"),
                "redeemed_cnt": red,
                "has_gift": red > 0,
                "driven_sales_yuan": drv,
                "has_purchase": red > 0 and drv > Decimal("0"),
                "gift_order_cnt": gord,
            }
        )

    gift_rows = [r for r in records if r["has_gift"]]
    buy_rows = [r for r in gift_rows if r["has_purchase"]]
    gold_gift = [r for r in gift_rows if r["is_gold_plus"]]
    gold_buy = [r for r in gold_gift if r["has_purchase"]]
    sum_driven = sum((r["driven_sales_yuan"] for r in records), Decimal("0"))
    return ParsedReportResult(
        report_key="bi_4407_current",
        filename=path.name,
        sha256=compute_file_sha256(path),
        records=tuple(records),
        summary_rows=tuple(summaries),
        row_count=len(records),
        reconciliation={
            "detail_rows": len(records),
            "gift_rows": len(gift_rows),
            "gift_with_purchase_rows": len(buy_rows),
            "gold_plus_gift_rows": len(gold_gift),
            "gold_plus_with_purchase_rows": len(gold_buy),
            "sum_redeemed_cnt": sum(r["redeemed_cnt"] for r in records),
            "sum_driven_sales_yuan": str(sum_driven),
            "summary_driven_sales_yuan": str(summaries[0]["driven_sales_yuan"]) if summaries else None,
        },
    )
