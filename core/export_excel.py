# -*- coding: utf-8 -*-
"""R04/R08 · 确定性看板 Excel 导出（支持自定义列显隐/列序/安全 AST 派生列，零明文 PII）。"""
from __future__ import annotations

import io
from typing import Any, Callable, Literal, Sequence

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.ast_formula import DerivedColumnSpec, evaluate_derived_columns_for_rows
from core.time_utils import format_cn_display, now_cn

ExportPageKind = Literal["overview", "online_sales", "member_structure", "member_assets"]

PAGE_LABELS: dict[str, str] = {
    "overview": "数据概览",
    "online_sales": "线上销售",
    "member_structure": "会员结构",
    "member_assets": "会员资产",
}

_HEADER_FILL = PatternFill(start_color="E6F6F2", end_color="E6F6F2", fill_type="solid")
_SUBHEADER_FILL = PatternFill(start_color="F4F8FB", end_color="F4F8FB", fill_type="solid")
_HEADER_FONT = Font(name="Microsoft YaHei", size=10, bold=True, color="152E43")
_BODY_FONT = Font(name="Microsoft YaHei", size=10, color="152E43")
_TITLE_FONT = Font(name="Microsoft YaHei", size=12, bold=True, color="006961")
_THIN_SIDE = Side(style="thin", color="D5E2E8")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)


def _fmt_pct_cell(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:.2f}%"


def _fmt_val(val: Any) -> Any:
    if val is None:
        return "—"
    return val


def _fmt_derived_cell(val: Any, dc: DerivedColumnSpec) -> Any:
    if val is None:
        return "—"
    if dc.unit == "%" and isinstance(val, (int, float)):
        return f"{val:.{dc.digits}f}%"
    return val


# 每个 UI 内置列键 -> 一个或多个 Excel 导出列定义 (header, getter)
_ExportSubCol = tuple[str, Callable[[dict[str, Any]], Any]]
_BUILTIN_EXPORT_SPECS: dict[str, list[tuple[str, list[_ExportSubCol]]]] = {
    "overview": [
        ("store_name", [("店铺", lambda r: r["store_name"])]),
        ("supervisor", [("运营负责人", lambda r: r["supervisor"])]),
        ("brand", [("品牌", lambda r: r["brand"])]),
        ("biz_type", [("业态", lambda r: r["biz_type"])]),
        ("target_wan", [("目标(万)", lambda r: r["target_wan"])]),
        ("sales_wan", [("达成(万)", lambda r: r["sales_wan"])]),
        ("completion_rate_pct", [("完成率", lambda r: _fmt_pct_cell(r["completion_rate_pct"]))]),
        ("prior_wan", [("同期(万)", lambda r: r["prior_wan"])]),
        ("yoy_pct", [("同比", lambda r: _fmt_pct_cell(r["yoy_pct"]))]),
        (
            "atv_yuan",
            [
                ("客单价(元)", lambda r: _fmt_val(r["atv_yuan"])),
                ("客单价同比", lambda r: _fmt_pct_cell(r["atv_yoy_pct"])),
            ],
        ),
        (
            "upt",
            [
                ("客单件", lambda r: _fmt_val(r["upt"])),
                ("客单件同比", lambda r: _fmt_pct_cell(r["upt_yoy_pct"])),
            ],
        ),
        (
            "big_order_cnt",
            [
                ("大单(笔)", lambda r: r["big_order_cnt"]),
                ("大单同比", lambda r: _fmt_pct_cell(r["big_order_yoy_pct"])),
            ],
        ),
        (
            "four_plus_rate_pct",
            [
                ("一单四+", lambda r: _fmt_pct_cell(r["four_plus_rate_pct"])),
                ("一单四同比", lambda r: _fmt_pct_cell(r["four_plus_yoy_pct"])),
            ],
        ),
    ],
    "online_sales": [
        ("store_name", [("店铺", lambda r: r["store_name"])]),
        ("supervisor", [("运营负责人", lambda r: r["supervisor"])]),
        ("total_sales_wan", [("总销售(万)", lambda r: r["total_sales_wan"])]),
        (
            "eeka_mall_sales_wan",
            [
                ("EEKA商城件数", lambda r: r["eeka_mall_qty"]),
                ("EEKA商城业绩(万)", lambda r: r["eeka_mall_sales_wan"]),
            ],
        ),
        ("eeka_mall_share_pct", [("EEKA占总销售", lambda r: _fmt_pct_cell(r["eeka_mall_share_pct"]))]),
        (
            "brand_mall_sales_wan",
            [
                ("品牌商城件数", lambda r: r["brand_mall_qty"]),
                ("品牌商城业绩(万)", lambda r: r["brand_mall_sales_wan"]),
            ],
        ),
        ("brand_mall_share_pct", [("品牌商城占总销售", lambda r: _fmt_pct_cell(r["brand_mall_share_pct"]))]),
        ("new_member_paid_cnt", [("新增有消费", lambda r: r["new_member_paid_cnt"])]),
        (
            "wecom_added_cum_cnt",
            [
                ("企微累计已加", lambda r: r["wecom_added_cum_cnt"]),
                ("企微期间新加", lambda r: r["wecom_added_period_cnt"]),
            ],
        ),
        ("wecom_rate_pct", [("企微添加率", lambda r: _fmt_pct_cell(r["wecom_rate_pct"]))]),
        ("exec_target_cnt", [("应执行(朋友圈+群发)", lambda r: r["exec_target_cnt"])]),
        ("exec_done_cnt", [("已执行", lambda r: r["exec_done_cnt"])]),
        ("exec_rate_pct", [("执行率", lambda r: _fmt_pct_cell(r["exec_rate_pct"]))]),
        (
            "_invite_extra",
            [
                ("邀约目标", lambda r: r["invite_target_cnt"]),
                ("已维护", lambda r: r["invite_done_cnt"]),
                ("维护率", lambda r: _fmt_pct_cell(r["invite_rate_pct"])),
            ],
        ),
    ],
    "member_structure": [
        ("store_name", [("店铺", lambda r: r["store_name"])]),
        ("supervisor", [("运营负责人", lambda r: r["supervisor"])]),
        ("member_total", [("会员总人数", lambda r: r["member_total"])]),
        ("tier_black_gold", [("黑金卡", lambda r: r["tier_black_gold"])]),
        ("tier_gold", [("金卡", lambda r: r["tier_gold"])]),
        ("tier_silver", [("银卡", lambda r: r["tier_silver"])]),
        ("tier_points", [("积分卡", lambda r: r["tier_points"])]),
        ("gold_plus_cnt", [("金卡+人数", lambda r: r["gold_plus_cnt"])]),
        ("gold_plus_buy_cnt", [("金卡+回购人数", lambda r: r["gold_plus_buy_cnt"])]),
        ("gold_plus_repurchase_rate_pct", [("金卡+回购率", lambda r: _fmt_pct_cell(r["gold_plus_repurchase_rate_pct"]))]),
        ("gold_plus_contrib_wan", [("金卡+贡献(万)", lambda r: r["gold_plus_contrib_wan"])]),
        ("birthday_cnt", [("生日人数(4302)", lambda r: r["birthday_cnt"])]),
        ("birthday_buy_cnt", [("生日回购人数", lambda r: r["birthday_buy_cnt"])]),
        ("birthday_repurchase_rate_pct", [("生日回购率", lambda r: _fmt_pct_cell(r["birthday_repurchase_rate_pct"]))]),
        ("birthday_contrib_wan", [("生日贡献(万)", lambda r: r["birthday_contrib_wan"])]),
        ("seg_6a_cnt", [("6A人数", lambda r: r["seg_6a_cnt"])]),
        ("seg_6a_buy_cnt", [("6A回购人数", lambda r: r["seg_6a_buy_cnt"])]),
        ("seg_6a_repurchase_rate_pct", [("6A回购率", lambda r: _fmt_pct_cell(r["seg_6a_repurchase_rate_pct"]))]),
        ("seg_6a_contrib_wan", [("6A贡献(万)", lambda r: r["seg_6a_contrib_wan"])]),
    ],
    "member_assets": [
        ("store_name", [("店铺", lambda r: r["store_name"])]),
        ("supervisor", [("运营负责人", lambda r: r["supervisor"])]),
        ("recharge_wan", [("储值金额(万)", lambda r: r["recharge_wan"])]),
        ("pickup_wan", [("提货金额(万)", lambda r: r["pickup_wan"])]),
        ("stored_balance_wan", [("储值余额(万)", lambda r: r["stored_balance_wan"])]),
        ("points_gain_wan", [("新增积分(万分)", lambda r: r["points_gain_wan"])]),
        ("points_used_wan", [("消化积分(万分)", lambda r: r["points_used_wan"])]),
        ("points_digestion_rate_pct", [("积分消化率", lambda r: _fmt_pct_cell(r["points_digestion_rate_pct"]))]),
        (
            "gift_closing_stock",
            [
                ("礼品期初库存", lambda r: r["gift_opening_stock"]),
                ("礼品期末库存", lambda r: r["gift_closing_stock"]),
            ],
        ),
        ("gift_redeemed_cnt", [("发放核销量", lambda r: r["gift_redeemed_cnt"])]),
        ("gift_usage_rate_pct", [("有礼订单占比", lambda r: _fmt_pct_cell(r["gift_usage_rate_pct"]))]),
        ("gift_driven_sales_wan", [("礼品带动金额(万)", lambda r: r["gift_driven_sales_wan"])]),
    ],
}


def _resolve_export_columns(
    page: ExportPageKind,
    *,
    hidden_columns: Sequence[str],
    column_order: Sequence[str],
    derived_columns: Sequence[DerivedColumnSpec],
) -> list[_ExportSubCol]:
    hidden_set = {k for k in hidden_columns if k != "store_name"}
    spec_map: dict[str, list[_ExportSubCol]] = {k: subs for k, subs in _BUILTIN_EXPORT_SPECS[page]}
    default_keys = [k for k, _ in _BUILTIN_EXPORT_SPECS[page]]

    derived_keys: list[str] = []
    for dc in derived_columns:
        if dc.key in spec_map:
            continue
        hdr = f"{dc.label}({dc.unit})" if dc.unit else dc.label
        spec_map[dc.key] = [(hdr, lambda r, _dc=dc: _fmt_derived_cell(r.get(_dc.key), _dc))]
        derived_keys.append(dc.key)

    ordered_keys: list[str] = ["store_name"]
    seen: set[str] = {"store_name"}
    for k in column_order:
        if k in spec_map and k not in seen:
            ordered_keys.append(k)
            seen.add(k)
    for k in default_keys + derived_keys:
        if k not in seen:
            ordered_keys.append(k)
            seen.add(k)

    flat: list[_ExportSubCol] = []
    for k in ordered_keys:
        if k in hidden_set:
            continue
        flat.extend(spec_map[k])
    return flat


def _style_table(ws: Any, start_row: int, col_count: int, header_rows: int = 1) -> None:
    for r in range(start_row, start_row + header_rows):
        for c in range(1, col_count + 1):
            cell = ws.cell(row=r, column=c)
            cell.fill = _HEADER_FILL if r == start_row else _SUBHEADER_FILL
            cell.font = _HEADER_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = _CELL_BORDER
    for r in range(start_row + header_rows, ws.max_row + 1):
        for c in range(1, col_count + 1):
            cell = ws.cell(row=r, column=c)
            cell.font = _BODY_FONT
            cell.border = _CELL_BORDER
            if c == 1:
                cell.alignment = Alignment(horizontal="left", vertical="center")
            else:
                cell.alignment = Alignment(
                    horizontal="right" if isinstance(cell.value, (int, float)) else "center",
                    vertical="center",
                )


def _autosize_columns(ws: Any, min_w: int = 10, max_w: int = 38) -> None:
    for col_idx in range(1, ws.max_column + 1):
        best = min_w
        for row_idx in range(1, min(ws.max_row + 1, 200)):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            txt = str(val)
            width = sum(2 if ord(ch) > 127 else 1 for ch in txt) + 3
            if width > best:
                best = width
        ws.column_dimensions[get_column_letter(col_idx)].width = min(best, max_w)


def _append_section_table(ws: Any, title: str, headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    if ws.max_row > 1 or ws.cell(row=1, column=1).value is not None:
        ws.append([])
    title_row = ws.max_row + (0 if ws.max_row == 1 and ws.cell(row=1, column=1).value is None else 1)
    ws.cell(row=title_row, column=1, value=title).font = _TITLE_FONT
    ws.append(list(headers))
    hdr_row = ws.max_row
    for r in rows:
        ws.append([_fmt_val(x) for x in r])
    _style_table(ws, hdr_row, len(headers), header_rows=1)


def build_dashboard_export_xlsx(
    page: ExportPageKind,
    data: dict[str, Any],
    *,
    hidden_columns: Sequence[str] = (),
    column_order: Sequence[str] = (),
    derived_columns: Sequence[DerivedColumnSpec] = (),
) -> tuple[str, bytes]:
    """根据确定性指标引擎输出构建三工作表 .xlsx（支持自定义列显隐/列序与安全 AST 派生列）。"""
    if page not in PAGE_LABELS:
        raise ValueError(f"Unsupported export page: {page!r}")

    wb = openpyxl.Workbook()
    ws_detail = wb.active
    ws_detail.title = "单店明细"
    ws_summary = wb.create_sheet(title="汇总与结构")
    ws_notes = wb.create_sheet(title="指标口径与勾稽说明")

    meta = data.get("meta") or {}
    kpis = data.get("kpis") or {}
    raw_rows = data.get("store_rows") or []
    rows = evaluate_derived_columns_for_rows(page, raw_rows, derived_columns) if derived_columns else raw_rows

    export_cols = _resolve_export_columns(
        page,
        hidden_columns=hidden_columns,
        column_order=column_order,
        derived_columns=derived_columns,
    )
    ws_detail.append([hdr for hdr, _getter in export_cols])
    for r in rows:
        ws_detail.append([getter(r) for _hdr, getter in export_cols])
    _style_table(ws_detail, 1, len(export_cols), header_rows=1)
    ws_detail.freeze_panes = "B2"

    if page == "overview":
        _append_section_table(
            ws_summary,
            "核心经营 KPI",
            ["指标项", "当期数值", "同比 / 占比", "补充说明"],
            [
                [
                    "销售达成(万)",
                    kpis["sales"]["achieved_wan"],
                    _fmt_pct_cell(kpis["sales"]["yoy_pct"]),
                    f"精确值 {kpis['sales']['achieved_wan_exact']} 万",
                ],
                ["目标完成率", _fmt_pct_cell(kpis["completion"]["rate_pct"]), f"目标 {kpis['completion']['target_wan']} 万", "汇总后现算"],
                ["同期销售(万)", kpis["prior_sales"]["prior_wan"], f"增减 {kpis['prior_sales']['delta_wan']} 万", f"口径：{kpis['prior_sales']['source']}"],
                [
                    "客单价(元) / 客单件",
                    f"{_fmt_val(kpis['basket']['atv_yuan'])} / {_fmt_val(kpis['basket']['upt'])}",
                    f"{_fmt_pct_cell(kpis['basket']['atv_yoy_pct'])} / {_fmt_pct_cell(kpis['basket']['upt_yoy_pct'])}",
                    "4203/4204 加权口径",
                ],
                [
                    "5千+大单 / 一单四+",
                    f"{kpis['orders_quality']['big_order_cnt']} / {_fmt_pct_cell(kpis['orders_quality']['four_plus_rate_pct'])}",
                    f"{_fmt_pct_cell(kpis['orders_quality']['big_order_yoy_pct'])} / {_fmt_pct_cell(kpis['orders_quality']['four_plus_yoy_pct'])}",
                    "4203/4204",
                ],
                [
                    "新顾客业绩(万)",
                    kpis["new_customer"]["sales_wan"],
                    f"同比 {_fmt_pct_cell(kpis['new_customer']['yoy_pct'])} · 占比 {_fmt_pct_cell(kpis['new_customer']['share_pct'])}",
                    "",
                ],
                [
                    "老顾客业绩(万)",
                    kpis["old_customer"]["sales_wan"],
                    f"同比 {_fmt_pct_cell(kpis['old_customer']['yoy_pct'])} · 占比 {_fmt_pct_cell(kpis['old_customer']['share_pct'])}",
                    "",
                ],
            ],
        )
        for dim_key, dim_label in (
            ("line", "条线排名"),
            ("supervisor", "运营负责人排名"),
            ("brand", "品牌排名（L并入N）"),
            ("biz_type", "业态排名"),
        ):
            rank_rows = [
                [
                    x["rank"],
                    x["label"],
                    x["sales_wan"],
                    x["target_wan"],
                    _fmt_pct_cell(x["completion_rate_pct"]),
                    _fmt_pct_cell(x["sales_share_pct"]),
                    _fmt_pct_cell(x["yoy_pct"]),
                ]
                for x in (data.get("rankings") or {}).get(dim_key, [])
            ]
            _append_section_table(ws_summary, dim_label, ["排名", "名称", "达成(万)", "目标(万)", "完成率", "业绩占比", "同比"], rank_rows)

        weekly_wow = data.get("weekly_wow") or {}
        if weekly_wow.get("weeks"):
            w_rows = [
                [
                    w["week_label"],
                    w["date_range"],
                    w["days_cnt"],
                    w["sales_wan"],
                    w["avg_daily_wan"],
                    w["mall_sales_wan"],
                    _fmt_pct_cell(w["wow_pct"]),
                    _fmt_pct_cell(w["avg_daily_wow_pct"]),
                ]
                for w in weekly_wow["weeks"]
            ]
            _append_section_table(
                ws_summary,
                "周环比进度（按自然周）",
                ["周次", "日期范围", "天数", "全渠道销售(万)", "日均销售(万)", "双商城(万)", "周总环比", "日均环比"],
                w_rows,
            )

    elif page == "online_sales":
        ch_rows = [
            [
                c["label"],
                c["qty"],
                c["sales_wan"],
                _fmt_pct_cell(c["mall_share_pct"]),
                _fmt_pct_cell(c["total_sales_share_pct"]),
            ]
            for c in (data.get("mall_breakdown") or {}).get("channels", [])
        ]
        tot = (data.get("mall_breakdown") or {}).get("total")
        if tot:
            ch_rows.append(
                [
                    "合计",
                    tot["qty"],
                    tot["sales_wan"],
                    _fmt_pct_cell(tot["mall_share_pct"]),
                    _fmt_pct_cell(tot["total_sales_share_pct"]),
                ]
            )
        _append_section_table(ws_summary, "双商城业绩构成", ["渠道", "件数", "销售额(万)", "商城占比", "占总销售"], ch_rows)

        tp_rows = [
            [t["label"], t["target_cnt"], t["done_cnt"], _fmt_pct_cell(t["rate_pct"])]
            for t in (data.get("task_progress") or [])
        ]
        _append_section_table(ws_summary, "EC 任务执行与邀约维护进度", ["任务类型", "应执行 / 目标", "已执行 / 已维护", "执行 / 维护率"], tp_rows)

    elif page == "member_structure":
        tier_rows = [
            [
                x["tier"],
                x["member_cnt"],
                _fmt_pct_cell(x["member_share_pct"]),
                x["buyer_cnt"],
                x["contrib_wan"],
                _fmt_pct_cell(x["yoy_pct"]),
            ]
            for x in (data.get("tier_distribution") or [])
        ]
        _append_section_table(ws_summary, "会员等级分布（4104 全量 / 4113 当同期）", ["会员等级", "人数", "占比", "消费人数", "贡献(万)", "同比"], tier_rows)

        dur_rows = [
            [
                x["label"],
                x["member_cnt"],
                _fmt_pct_cell(x["member_share_pct"]),
                x["buyer_cnt"],
                x["contrib_wan"],
                _fmt_pct_cell(x["yoy_pct"]),
            ]
            for x in (data.get("duration_distribution") or [])
        ]
        _append_section_table(ws_summary, "消费时长分布（4302 同源 4 档）", ["消费时长", "人数", "占比", "消费人数", "贡献(万)", "同比"], dur_rows)

    else:  # member_assets
        gr = data.get("gift_redemption") or {}
        gbg = data.get("gold_birthday_gift") or {}
        ci = data.get("coupon_issuance") or {}
        rec_ytd = kpis["recharge"].get("ytd_wan")
        rec_ytd_m = kpis["recharge"].get("ytd_month_count")
        pick_ytd = kpis["pickup"].get("ytd_wan")
        pick_ytd_m = kpis["pickup"].get("ytd_month_count")
        rec_note = f"同比 {_fmt_pct_cell(kpis['recharge']['yoy_pct'])}（4404 本金）"
        if rec_ytd is not None and rec_ytd_m:
            rec_note += f" · 年度累计 {rec_ytd} 万（含 {rec_ytd_m} 个月）"
        pick_note = f"占充值 {_fmt_pct_cell(kpis['pickup']['ratio_to_recharge_pct'])}（{kpis['pickup']['source']}）"
        if pick_ytd is not None and pick_ytd_m:
            pick_note += f" · 年度累计 {pick_ytd} 万（含 {pick_ytd_m} 个月）"
        _append_section_table(
            ws_summary,
            "储值、积分与礼品核销汇总",
            ["板块", "指标", "数值", "口径与说明"],
            [
                ["储值充值", "充值金额(万)", kpis["recharge"]["amount_wan"], rec_note],
                ["提货消费", "提货金额(万)", kpis["pickup"]["amount_wan"], pick_note],
                ["储值余额", "余额(万)", kpis["stored_balance"]["amount_wan"], "4404 余额本金"],
                ["积分资产", "新增 / 消化(万分)", f"{kpis['points_gain']['points_wan']} / {kpis['points_used']['points_wan']}", f"消化率 {_fmt_pct_cell(kpis['points_digestion']['rate_pct'])}（消化÷新增）"],
                ["礼品核销(4406/4407)", "核销量 / 领礼 / 有购买", f"{gr.get('redeemed_cnt', 0)} / {gr.get('recipient_cnt', 0)} / {gr.get('buyer_cnt', 0)}", f"购买占比 {_fmt_pct_cell(gr.get('conversion_rate_pct'))} · 带动 {gr.get('driven_sales_wan', 0)} 万"],
                ["金卡+礼品参考(4407)", "领礼 / 有购买 / 转化", f"{gbg.get('recipient_cnt', 0)} / {gbg.get('buyer_cnt', 0)} / {_fmt_pct_cell(gbg.get('conversion_rate_pct'))}", str(gbg.get("reference_label") or "")],
            ],
        )

        if ci.get("has_data") and ci.get("categories"):
            ci_rows = [
                [
                    c["category"],
                    c["issued_cnt"],
                    c["redeemed_cnt"],
                    _fmt_pct_cell(c["redemption_rate_pct"]),
                    c["coupon_amount_wan"],
                    c["driven_sales_wan"],
                    _fmt_pct_cell(c["driven_yoy_pct"]),
                ]
                for c in ci["categories"]
            ]
            _append_section_table(
                ws_summary,
                f"券发放与核销效率（4409 · 总核销率 {_fmt_pct_cell(ci.get('redemption_rate_pct'))}）",
                ["券类别", "发券数量", "核销数量", "核销率", "用券金额(万)", "带动金额(万)", "带动同比"],
                ci_rows,
            )

        cr = data.get("coupon_redemption") or {}
        if cr.get("categories"):
            c_rows = [
                [
                    c["category"],
                    c["redeemed_cnt"],
                    _fmt_pct_cell(c["redeemed_share_pct"]),
                    c["coupon_amount_wan"],
                    c["driven_sales_wan"],
                    _fmt_pct_cell(c["driven_yoy_pct"]),
                    _fmt_val(c["leverage_ratio"]),
                ]
                for c in cr["categories"]
            ]
            _append_section_table(
                ws_summary,
                "券核销统计与类别分布（4411）",
                ["券类别", "核销张数", "张数占比", "用券金额(万)", "带动销售额(万)", "带动同比", "撬动倍数"],
                c_rows,
            )

    # Sheet 3: 口径与勾稽说明
    flts = meta.get("filters") or {}
    ws_notes.append(["项目", "说明"])
    note_rows = [
        ["导出页面", PAGE_LABELS[page]],
        ["导出时间(北京时间)", format_cn_display(now_cn())],
        ["数据版本 ID", meta.get("version_id") or ""],
        ["数据周期", f"{meta.get('target_month') or ''} ({meta.get('period_start') or ''} ~ {meta.get('period_end') or ''})"],
        ["上游采集批次", meta.get("upstream_job_id") or "手工上传"],
        ["四方勾稽校验", "通过（零误差）" if meta.get("reconciliation_passed") else "待复核/部分表上传"],
        ["生效规则哈希", f"{meta.get('rule_name') or ''} ({meta.get('rule_hash') or ''})"],
        ["筛选条件", f"条线={flts.get('line') or '全部'} | 运营负责人={flts.get('supervisor') or '全部'} | 品牌={flts.get('brand') or '全部'} | 业态={flts.get('biz_type') or '全部'}"],
        ["隐私安全红线", "本导出仅含脱敏汇总与门店级确定性 Decimal 核算结果，零明文顾客姓名/手机号/unionId。"],
    ]
    if derived_columns:
        for dc in derived_columns:
            scope_txt = "团队共享" if dc.is_shared else "个人自定义"
            unit_txt = f"（单位：{dc.unit}）" if dc.unit else ""
            note_rows.append([f"派生指标 · {dc.label}", f"[{scope_txt}] {dc.expression}{unit_txt}"])
    for idx, note in enumerate(data.get("caliber_notes") or [], start=1):
        note_rows.append([f"口径说明 {idx}", note])
    for nr in note_rows:
        ws_notes.append(nr)
    _style_table(ws_notes, 1, 2, header_rows=1)

    for ws in (ws_detail, ws_summary, ws_notes):
        _autosize_columns(ws)

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    month_part = (meta.get("target_month") or "current").replace("/", "-")
    region = meta.get("region") or "区域"
    filename = f"{region}_{PAGE_LABELS[page]}_{month_part}.xlsx"
    return filename, buf.getvalue()


def _fmt_signed_pct_cell(val: float | None) -> str:
    if val is None:
        return "—"
    sign = "+" if val >= 0 else ""
    return f"{sign}{val:.2f}%"


def _fmt_signed_pp_cell(val: float | None) -> str:
    if val is None:
        return "—"
    sign = "+" if val >= 0 else ""
    return f"{sign}{val:.2f} 个百分点"


def build_multi_month_trend_export_xlsx(trend_data: dict[str, Any]) -> tuple[str, bytes]:
    """构建多月历史趋势对比标准 .xlsx 工作簿（月度趋势明细 / 趋势概览与筛选范围 / 口径说明，零明文 PII）。"""
    wb = openpyxl.Workbook()
    ws_detail = wb.active
    ws_detail.title = "月度趋势明细"
    ws_summary = wb.create_sheet(title="趋势概览与筛选范围")
    ws_notes = wb.create_sheet(title="口径说明")

    meta = trend_data.get("meta") or {}
    summary = trend_data.get("summary") or {}
    series = trend_data.get("series") or []
    flts = meta.get("filters") or {}

    headers = [
        "月份",
        "统计周期",
        "匹配门店数",
        "全渠道达成(万)",
        "销售目标(万)",
        "目标完成率",
        "月环比(MoM)",
        "去年同比(YoY)",
        "完成率月环比",
        "双商城合计(万)",
        "EEKA商城(万)",
        "品牌商城(万)",
        "双商城占比",
        "双商城环比",
        "企微添加率",
        "任务执行率",
        "邀约维护率",
        "全量会员(人)",
        "有消费会员(人)",
        "会员贡献(万)",
        "储值充值(万)",
        "储值环比",
        "提货金额(万)",
        "储值余额(万)",
        "积分消化率",
        "礼品带动(万)",
        "券带动(万)",
    ]
    ws_detail.append(headers)
    for row in series:
        p_start = str(row.get("period_start") or "")
        p_end = str(row.get("period_end") or "")
        period_txt = f"{p_start} ~ {p_end}" if p_start and p_end else "—"
        ws_detail.append(
            [
                row.get("month") or "",
                period_txt,
                row.get("matched_store_count", 0),
                row.get("sales_wan", 0.0),
                row.get("target_wan", 0.0),
                _fmt_pct_cell(row.get("completion_rate_pct")),
                _fmt_signed_pct_cell(row.get("sales_mom_pct")),
                _fmt_signed_pct_cell(row.get("sales_yoy_pct")),
                _fmt_signed_pp_cell(row.get("completion_mom_pp")),
                row.get("mall_sales_wan", 0.0),
                row.get("eeka_mall_wan", 0.0),
                row.get("brand_mall_wan", 0.0),
                _fmt_pct_cell(row.get("mall_share_pct")),
                _fmt_signed_pct_cell(row.get("mall_mom_pct")),
                _fmt_pct_cell(row.get("wecom_rate_pct")),
                _fmt_pct_cell(row.get("task_exec_rate_pct")),
                _fmt_pct_cell(row.get("invite_rate_pct")),
                row.get("total_members", 0),
                row.get("purchasing_members", 0),
                row.get("member_sales_wan", 0.0),
                row.get("recharge_wan", 0.0),
                _fmt_signed_pct_cell(row.get("recharge_mom_pct")),
                row.get("pickup_wan", 0.0),
                row.get("stored_balance_wan", 0.0),
                _fmt_pct_cell(row.get("points_digestion_rate_pct")),
                row.get("gift_driven_sales_wan", 0.0),
                row.get("coupon_driven_sales_wan", 0.0),
            ]
        )
    _style_table(ws_detail, 1, len(headers), header_rows=1)
    ws_detail.freeze_panes = "B2"

    # Sheet 2: 趋势概览与筛选范围
    _append_section_table(
        ws_summary,
        "多月趋势核心汇总",
        ["指标项", "当期数值", "变动 / 补充说明"],
        [
            ["对比月份数", summary.get("month_count", len(series)), ", ".join(meta.get("selected_months") or []) or "—"],
            [
                "最新月销售达成(万)",
                summary.get("latest_sales_wan", 0.0),
                f"月份 {summary.get('latest_month') or '—'} · 月环比 {_fmt_signed_pct_cell(summary.get('latest_sales_mom_pct'))} · 同比 {_fmt_signed_pct_cell(summary.get('latest_sales_yoy_pct'))}",
            ],
            [
                "最新月目标完成率",
                _fmt_pct_cell(summary.get("latest_completion_rate_pct")),
                f"较上月 {_fmt_signed_pp_cell(summary.get('latest_completion_mom_pp'))}",
            ],
            [
                "最新月双商城业绩(万)",
                summary.get("latest_mall_wan", 0.0),
                f"占总业绩 {_fmt_pct_cell(summary.get('latest_mall_share_pct'))} · 月环比 {_fmt_signed_pct_cell(summary.get('latest_mall_mom_pct'))}",
            ],
            ["已选月份累计销售(万)", summary.get("cumulative_sales_wan", 0.0), f"月均达成 {summary.get('avg_monthly_sales_wan', 0.0)} 万元"],
        ],
    )
    scopes = meta.get("scope_supervisors") or []
    _append_section_table(
        ws_summary,
        "筛选条件与权限范围",
        ["维度", "当前取值"],
        [
            ["管理条线", flts.get("line") or "全部"],
            ["运营负责人", flts.get("supervisor") or "全部"],
            ["品牌", flts.get("brand") or "全部"],
            ["业态", flts.get("biz_type") or "全部"],
            ["隐藏零业绩撤店", "是" if flts.get("hide_closed_zero", True) else "否"],
            ["账号行级权限范围", "、".join(scopes) if scopes else "全部区域"],
            ["最新月匹配门店数", meta.get("matched_store_count", 0)],
        ],
    )

    # Sheet 3: 口径说明
    ws_notes.append(["项目", "说明"])
    note_rows: list[list[Any]] = [
        ["导出类型", "多月历史趋势对比"],
        ["导出时间(北京时间)", format_cn_display(now_cn())],
        ["包含月份", "、".join(meta.get("selected_months") or []) or "—"],
        ["隐私安全红线", "本导出仅含脱敏汇总数据与确定性 Decimal 核算结果，零明文顾客姓名/手机号/unionId。"],
    ]
    for idx, note in enumerate(trend_data.get("caliber_notes") or [], start=1):
        note_rows.append([f"口径说明 {idx}", note])
    for nr in note_rows:
        ws_notes.append(nr)
    _style_table(ws_notes, 1, 2, header_rows=1)

    for ws in (ws_detail, ws_summary, ws_notes):
        _autosize_columns(ws)

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    sel = meta.get("selected_months") or []
    if len(sel) >= 2:
        range_tag = f"{sel[0]}_{sel[-1]}"
    elif len(sel) == 1:
        range_tag = sel[0]
    else:
        range_tag = "全部"
    filename = f"多月历史趋势对比_{range_tag}.xlsx"
    return filename, buf.getvalue()
