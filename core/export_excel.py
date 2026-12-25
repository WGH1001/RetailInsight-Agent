# -*- coding: utf-8 -*-
"""R04 · 确定性看板 Excel 导出（含单店明细、汇总与结构、指标口径与勾稽说明三张工作表，零明文 PII）。"""
from __future__ import annotations

from datetime import datetime, timezone
import io
from typing import Any, Literal, Sequence

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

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
                cell.alignment = Alignment(horizontal="right" if isinstance(cell.value, (int, float)) else "center", vertical="center")


def _autosize_columns(ws: Any, min_w: int = 10, max_w: int = 38) -> None:
    for col_idx in range(1, ws.max_column + 1):
        best = min_w
        for row_idx in range(1, min(ws.max_row + 1, 200)):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            txt = str(val)
            # 中文字符宽度按 2 计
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


def build_dashboard_export_xlsx(page: ExportPageKind, data: dict[str, Any]) -> tuple[str, bytes]:
    """根据确定性指标引擎输出构建三工作表 .xlsx（单店明细 + 汇总与结构 + 口径与勾稽说明）。"""
    if page not in PAGE_LABELS:
        raise ValueError(f"Unsupported export page: {page!r}")

    wb = openpyxl.Workbook()
    ws_detail = wb.active
    ws_detail.title = "单店明细"
    ws_summary = wb.create_sheet(title="汇总与结构")
    ws_notes = wb.create_sheet(title="指标口径与勾稽说明")

    meta = data.get("meta") or {}
    kpis = data.get("kpis") or {}
    rows = data.get("store_rows") or []

    if page == "overview":
        headers = [
            "店铺", "运营负责人", "品牌", "业态", "目标(万)", "达成(万)", "完成率",
            "同期(万)", "同比", "客单价(元)", "客单价同比", "客单件", "客单件同比",
            "大单(笔)", "大单同比", "一单四+", "一单四同比",
        ]
        ws_detail.append(headers)
        for r in rows:
            ws_detail.append([
                r["store_name"], r["supervisor"], r["brand"], r["biz_type"],
                r["target_wan"], r["sales_wan"], _fmt_pct_cell(r["completion_rate_pct"]),
                r["prior_wan"], _fmt_pct_cell(r["yoy_pct"]),
                _fmt_val(r["atv_yuan"]), _fmt_pct_cell(r["atv_yoy_pct"]),
                _fmt_val(r["upt"]), _fmt_pct_cell(r["upt_yoy_pct"]),
                r["big_order_cnt"], _fmt_pct_cell(r["big_order_yoy_pct"]),
                _fmt_pct_cell(r["four_plus_rate_pct"]), _fmt_pct_cell(r["four_plus_yoy_pct"]),
            ])
        _style_table(ws_detail, 1, len(headers), header_rows=1)
        ws_detail.freeze_panes = "B2"

        _append_section_table(
            ws_summary,
            "核心经营 KPI",
            ["指标项", "当期数值", "同比 / 占比", "补充说明"],
            [
                ["销售达成(万)", kpis["sales"]["achieved_wan"], _fmt_pct_cell(kpis["sales"]["yoy_pct"]), f"精确值 {kpis['sales']['achieved_wan_exact']} 万"],
                ["目标完成率", _fmt_pct_cell(kpis["completion"]["rate_pct"]), f"目标 {kpis['completion']['target_wan']} 万", "汇总后现算"],
                ["同期销售(万)", kpis["prior_sales"]["prior_wan"], f"增减 {kpis['prior_sales']['delta_wan']} 万", f"口径：{kpis['prior_sales']['source']}"],
                ["客单价(元) / 客单件", f"{_fmt_val(kpis['basket']['atv_yuan'])} / {_fmt_val(kpis['basket']['upt'])}", f"{_fmt_pct_cell(kpis['basket']['atv_yoy_pct'])} / {_fmt_pct_cell(kpis['basket']['upt_yoy_pct'])}", "4203/4204 加权口径"],
                ["5千+大单 / 一单四+", f"{kpis['orders_quality']['big_order_cnt']} / {_fmt_pct_cell(kpis['orders_quality']['four_plus_rate_pct'])}", f"{_fmt_pct_cell(kpis['orders_quality']['big_order_yoy_pct'])} / {_fmt_pct_cell(kpis['orders_quality']['four_plus_yoy_pct'])}", "4203/4204"],
                ["新顾客业绩(万)", kpis["new_customer"]["sales_wan"], f"同比 {_fmt_pct_cell(kpis['new_customer']['yoy_pct'])} · 占比 {_fmt_pct_cell(kpis['new_customer']['share_pct'])}", ""],
                ["老顾客业绩(万)", kpis["old_customer"]["sales_wan"], f"同比 {_fmt_pct_cell(kpis['old_customer']['yoy_pct'])} · 占比 {_fmt_pct_cell(kpis['old_customer']['share_pct'])}", ""],
            ],
        )
        for dim_key, dim_label in (("line", "条线排名"), ("supervisor", "运营负责人排名"), ("brand", "品牌排名（L并入N）"), ("biz_type", "业态排名")):
            rank_rows = [
                [x["rank"], x["label"], x["sales_wan"], x["target_wan"], _fmt_pct_cell(x["completion_rate_pct"]), _fmt_pct_cell(x["sales_share_pct"]), _fmt_pct_cell(x["yoy_pct"])]
                for x in (data.get("rankings") or {}).get(dim_key, [])
            ]
            _append_section_table(ws_summary, dim_label, ["排名", "名称", "达成(万)", "目标(万)", "完成率", "业绩占比", "同比"], rank_rows)

    elif page == "online_sales":
        headers = [
            "店铺", "运营负责人", "总销售(万)", "EEKA商城件数", "EEKA商城业绩(万)", "EEKA占总销售",
            "品牌商城件数", "品牌商城业绩(万)", "品牌商城占总销售", "新增有消费",
            "企微累计已加", "企微期间新加", "企微添加率", "应执行(朋友圈+群发)", "已执行", "执行率",
            "邀约目标", "已维护", "维护率",
        ]
        ws_detail.append(headers)
        for r in rows:
            ws_detail.append([
                r["store_name"], r["supervisor"], r["total_sales_wan"],
                r["eeka_mall_qty"], r["eeka_mall_sales_wan"], _fmt_pct_cell(r["eeka_mall_share_pct"]),
                r["brand_mall_qty"], r["brand_mall_sales_wan"], _fmt_pct_cell(r["brand_mall_share_pct"]),
                r["new_member_paid_cnt"], r["wecom_added_cum_cnt"], r["wecom_added_period_cnt"],
                _fmt_pct_cell(r["wecom_rate_pct"]), r["exec_target_cnt"], r["exec_done_cnt"],
                _fmt_pct_cell(r["exec_rate_pct"]), r["invite_target_cnt"], r["invite_done_cnt"],
                _fmt_pct_cell(r["invite_rate_pct"]),
            ])
        _style_table(ws_detail, 1, len(headers), header_rows=1)
        ws_detail.freeze_panes = "B2"

        ch_rows = [
            [c["label"], c["qty"], c["sales_wan"], _fmt_pct_cell(c["mall_share_pct"]), _fmt_pct_cell(c["total_sales_share_pct"])]
            for c in (data.get("mall_breakdown") or {}).get("channels", [])
        ]
        tot = (data.get("mall_breakdown") or {}).get("total")
        if tot:
            ch_rows.append(["合计", tot["qty"], tot["sales_wan"], _fmt_pct_cell(tot["mall_share_pct"]), _fmt_pct_cell(tot["total_sales_share_pct"])])
        _append_section_table(ws_summary, "双商城业绩构成", ["渠道", "件数", "销售额(万)", "商城占比", "占总销售"], ch_rows)

        tp_rows = [
            [t["label"], t["target_cnt"], t["done_cnt"], _fmt_pct_cell(t["rate_pct"])]
            for t in (data.get("task_progress") or [])
        ]
        _append_section_table(ws_summary, "EC 任务执行与邀约维护进度", ["任务类型", "应执行 / 目标", "已执行 / 已维护", "执行 / 维护率"], tp_rows)

    elif page == "member_structure":
        headers = [
            "店铺", "运营负责人", "会员总人数", "黑金卡", "金卡", "银卡", "积分卡",
            "金卡+人数", "金卡+回购人数", "金卡+回购率", "金卡+贡献(万)",
            "生日人数(4302)", "生日回购人数", "生日回购率", "生日贡献(万)",
            "6A人数", "6A回购人数", "6A回购率", "6A贡献(万)",
        ]
        ws_detail.append(headers)
        for r in rows:
            ws_detail.append([
                r["store_name"], r["supervisor"], r["member_total"],
                r["tier_black_gold"], r["tier_gold"], r["tier_silver"], r["tier_points"],
                r["gold_plus_cnt"], r["gold_plus_buy_cnt"], _fmt_pct_cell(r["gold_plus_repurchase_rate_pct"]), r["gold_plus_contrib_wan"],
                r["birthday_cnt"], r["birthday_buy_cnt"], _fmt_pct_cell(r["birthday_repurchase_rate_pct"]), r["birthday_contrib_wan"],
                r["seg_6a_cnt"], r["seg_6a_buy_cnt"], _fmt_pct_cell(r["seg_6a_repurchase_rate_pct"]), r["seg_6a_contrib_wan"],
            ])
        _style_table(ws_detail, 1, len(headers), header_rows=1)
        ws_detail.freeze_panes = "B2"

        tier_rows = [
            [x["tier"], x["member_cnt"], _fmt_pct_cell(x["member_share_pct"]), x["buyer_cnt"], x["contrib_wan"], _fmt_pct_cell(x["yoy_pct"])]
            for x in (data.get("tier_distribution") or [])
        ]
        _append_section_table(ws_summary, "会员等级分布（4104 全量 / 4113 当同期）", ["会员等级", "人数", "占比", "消费人数", "贡献(万)", "同比"], tier_rows)

        dur_rows = [
            [x["label"], x["member_cnt"], _fmt_pct_cell(x["member_share_pct"]), x["buyer_cnt"], x["contrib_wan"], _fmt_pct_cell(x["yoy_pct"])]
            for x in (data.get("duration_distribution") or [])
        ]
        _append_section_table(ws_summary, "消费时长分布（4302 同源 4 档）", ["消费时长", "人数", "占比", "消费人数", "贡献(万)", "同比"], dur_rows)

    else:  # member_assets
        headers = [
            "店铺", "运营负责人", "储值金额(万)", "提货金额(万)", "储值余额(万)",
            "新增积分(万分)", "消化积分(万分)", "积分消化率",
            "礼品期初库存", "礼品期末库存", "发放核销量", "有礼订单占比", "礼品带动金额(万)",
        ]
        ws_detail.append(headers)
        for r in rows:
            ws_detail.append([
                r["store_name"], r["supervisor"], r["recharge_wan"], r["pickup_wan"], r["stored_balance_wan"],
                r["points_gain_wan"], r["points_used_wan"], _fmt_pct_cell(r["points_digestion_rate_pct"]),
                r["gift_opening_stock"], r["gift_closing_stock"], r["gift_redeemed_cnt"],
                _fmt_pct_cell(r["gift_usage_rate_pct"]), r["gift_driven_sales_wan"],
            ])
        _style_table(ws_detail, 1, len(headers), header_rows=1)
        ws_detail.freeze_panes = "B2"

        gr = data.get("gift_redemption") or {}
        gbg = data.get("gold_birthday_gift") or {}
        _append_section_table(
            ws_summary,
            "储值、积分与礼品核销汇总",
            ["板块", "指标", "数值", "口径与说明"],
            [
                ["储值充值", "充值金额(万)", kpis["recharge"]["amount_wan"], f"同比 {_fmt_pct_cell(kpis['recharge']['yoy_pct'])}（4404 本金）"],
                ["提货消费", "提货金额(万)", kpis["pickup"]["amount_wan"], f"占充值 {_fmt_pct_cell(kpis['pickup']['ratio_to_recharge_pct'])}（{kpis['pickup']['source']}）"],
                ["储值余额", "余额(万)", kpis["stored_balance"]["amount_wan"], "4404 余额本金"],
                ["积分资产", "新增 / 消化(万分)", f"{kpis['points_gain']['points_wan']} / {kpis['points_used']['points_wan']}", f"消化率 {_fmt_pct_cell(kpis['points_digestion']['rate_pct'])}（消化÷新增）"],
                ["礼品核销(4406/4407)", "核销量 / 领礼 / 有购买", f"{gr.get('redeemed_cnt', 0)} / {gr.get('recipient_cnt', 0)} / {gr.get('buyer_cnt', 0)}", f"购买占比 {_fmt_pct_cell(gr.get('conversion_rate_pct'))} · 带动 {gr.get('driven_sales_wan', 0)} 万"],
                ["金卡+礼品参考(4407)", "领礼 / 有购买 / 转化", f"{gbg.get('recipient_cnt', 0)} / {gbg.get('buyer_cnt', 0)} / {_fmt_pct_cell(gbg.get('conversion_rate_pct'))}", str(gbg.get("reference_label") or "")],
            ],
        )

    # Sheet 3: 口径与勾稽说明
    flts = meta.get("filters") or {}
    ws_notes.append(["项目", "说明"])
    note_rows = [
        ["导出页面", PAGE_LABELS[page]],
        ["导出时间(UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")],
        ["数据版本 ID", meta.get("version_id") or ""],
        ["数据周期", f"{meta.get('target_month') or ''} ({meta.get('period_start') or ''} ~ {meta.get('period_end') or ''})"],
        ["上游采集批次", meta.get("upstream_job_id") or "手工上传"],
        ["四方勾稽校验", "通过（零误差）" if meta.get("reconciliation_passed") else "待复核/部分表上传"],
        ["生效规则哈希", f"{meta.get('rule_name') or ''} ({meta.get('rule_hash') or ''})"],
        ["筛选条件", f"条线={flts.get('line') or '全部'} | 运营负责人={flts.get('supervisor') or '全部'} | 品牌={flts.get('brand') or '全部'} | 业态={flts.get('biz_type') or '全部'}"],
        ["隐私安全红线", "本导出仅含脱敏汇总与门店级确定性 Decimal 核算结果，零明文顾客姓名/手机号/unionId。"],
    ]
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
