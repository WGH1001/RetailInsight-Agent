# -*- coding: utf-8 -*-
"""R06 · 纯确定性异常扫描引擎与结构化 FactBundle 事实包构建器（零 LLM、零明文 PII）。"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from core.rules_store import AlertThresholds

_PAGE_LABELS: dict[str, str] = {
    "overview": "数据概览",
    "online_sales": "线上销售",
    "member_structure": "会员结构",
    "member_assets": "会员资产",
}


def _d(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except Exception:
        return None


def _fmt_wan(val: Any) -> str:
    d = _d(val)
    if d is None:
        return "—"
    return f"{d:.2f}万元"


def _fmt_pct(val: Any, signed: bool = False) -> str:
    d = _d(val)
    if d is None:
        return "—"
    if signed:
        sign = "+" if d >= 0 else ""
        return f"{sign}{d:.2f}%"
    return f"{d:.2f}%"


def _fmt_int(val: Any, unit: str = "") -> str:
    if val is None:
        return "—"
    try:
        return f"{int(val):,}{unit}"
    except Exception:
        return f"{val}{unit}"


@dataclass
class _FactBuilder:
    entries: list[dict[str, Any]]

    def __init__(self) -> None:
        self.entries = []

    def add(
        self,
        *,
        category: str,
        page: str,
        label: str,
        value: Any,
        formatted: str,
        unit: str = "",
        scope: str = "当前范围",
    ) -> str:
        fid = f"F{len(self.entries) + 1:03d}"
        self.entries.append(
            {
                "fact_id": fid,
                "category": category,
                "page": page,
                "page_label": _PAGE_LABELS.get(page, page),
                "label": label,
                "value": value,
                "formatted": formatted,
                "unit": unit,
                "scope": scope,
            }
        )
        return fid


def build_fact_bundle_and_anomalies(
    *,
    overview: dict[str, Any],
    online: dict[str, Any],
    member_structure: dict[str, Any],
    member_assets: dict[str, Any],
    thresholds: AlertThresholds,
    filter_summary: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """100% 确定性构建 FactBundle 事实包与红/黄/绿异常关注清单（严格联动 R05 阈值配置）。"""
    fb = _FactBuilder()
    meta = overview.get("meta") or {}
    scope_name = filter_summary.get("scope_label") or meta.get("region") or "当前范围"

    okpi = overview.get("kpis") or {}
    onkpi = online.get("kpis") or {}
    mkpi = member_structure.get("kpis") or {}
    akpi = member_assets.get("kpis") or {}

    # ------------------------------------------------------------------
    # 1. 核心 KPI 事实登记（四页全覆盖，唯一 fact_id）
    # ------------------------------------------------------------------
    f_sales = fb.add(
        category="kpi",
        page="overview",
        label="销售达成",
        value=okpi.get("sales", {}).get("achieved_wan"),
        formatted=_fmt_wan(okpi.get("sales", {}).get("achieved_wan")),
        unit="万元",
        scope=scope_name,
    )
    f_target = fb.add(
        category="kpi",
        page="overview",
        label="销售目标",
        value=okpi.get("completion", {}).get("target_wan"),
        formatted=_fmt_wan(okpi.get("completion", {}).get("target_wan")),
        unit="万元",
        scope=scope_name,
    )
    f_comp = fb.add(
        category="kpi",
        page="overview",
        label="目标完成率",
        value=okpi.get("completion", {}).get("rate_pct"),
        formatted=_fmt_pct(okpi.get("completion", {}).get("rate_pct")),
        unit="%",
        scope=scope_name,
    )
    f_prior = fb.add(
        category="kpi",
        page="overview",
        label="同期销售",
        value=okpi.get("prior_sales", {}).get("prior_wan"),
        formatted=_fmt_wan(okpi.get("prior_sales", {}).get("prior_wan")),
        unit="万元",
        scope=scope_name,
    )
    f_yoy = fb.add(
        category="kpi",
        page="overview",
        label="销售同比",
        value=okpi.get("sales", {}).get("yoy_pct"),
        formatted=_fmt_pct(okpi.get("sales", {}).get("yoy_pct"), signed=True),
        unit="%",
        scope=scope_name,
    )
    atv_dec = _d(okpi.get("basket", {}).get("atv_yuan"))
    f_atv = fb.add(
        category="kpi",
        page="overview",
        label="客单价",
        value=okpi.get("basket", {}).get("atv_yuan"),
        formatted=f"{_fmt_int(int(atv_dec.quantize(Decimal('1'), rounding=ROUND_HALF_UP)))}元"
        if atv_dec is not None
        else "—",
        unit="元",
        scope=scope_name,
    )
    f_upt = fb.add(
        category="kpi",
        page="overview",
        label="客单件",
        value=okpi.get("basket", {}).get("upt"),
        formatted=f"{float(okpi['basket']['upt']):.2f}件"
        if okpi.get("basket", {}).get("upt") is not None
        else "—",
        unit="件",
        scope=scope_name,
    )
    f_big = fb.add(
        category="kpi",
        page="overview",
        label="5千+大单笔数",
        value=okpi.get("orders_quality", {}).get("big_order_cnt"),
        formatted=_fmt_int(okpi.get("orders_quality", {}).get("big_order_cnt"), "笔"),
        unit="笔",
        scope=scope_name,
    )
    f_four = fb.add(
        category="kpi",
        page="overview",
        label="一单四+占比",
        value=okpi.get("orders_quality", {}).get("four_plus_rate_pct"),
        formatted=_fmt_pct(okpi.get("orders_quality", {}).get("four_plus_rate_pct")),
        unit="%",
        scope=scope_name,
    )
    f_new_sales = fb.add(
        category="kpi",
        page="overview",
        label="新顾客业绩",
        value=okpi.get("new_customer", {}).get("sales_wan"),
        formatted=f"{_fmt_wan(okpi.get('new_customer', {}).get('sales_wan'))}（占比{_fmt_pct(okpi.get('new_customer', {}).get('share_pct'))}）",
        unit="万元",
        scope=scope_name,
    )
    f_old_sales = fb.add(
        category="kpi",
        page="overview",
        label="老顾客业绩",
        value=okpi.get("old_customer", {}).get("sales_wan"),
        formatted=f"{_fmt_wan(okpi.get('old_customer', {}).get('sales_wan'))}（占比{_fmt_pct(okpi.get('old_customer', {}).get('share_pct'))}）",
        unit="万元",
        scope=scope_name,
    )

    # Page 2: 线上销售
    f_mall = fb.add(
        category="kpi",
        page="online_sales",
        label="双商城销售额",
        value=onkpi.get("mall_sales", {}).get("total_wan"),
        formatted=f"{_fmt_wan(onkpi.get('mall_sales', {}).get('total_wan'))}（占总业绩{_fmt_pct(onkpi.get('mall_sales', {}).get('share_of_total_sales_pct'))}）",
        unit="万元",
        scope=scope_name,
    )
    f_mall_yoy = fb.add(
        category="kpi",
        page="online_sales",
        label="双商城销售同比",
        value=onkpi.get("mall_sales", {}).get("yoy_pct"),
        formatted=_fmt_pct(onkpi.get("mall_sales", {}).get("yoy_pct"), signed=True),
        unit="%",
        scope=scope_name,
    )
    wecom_obj = onkpi.get("wecom") or {}
    wecom_is_period = wecom_obj.get("active_mode") == "period_new"
    wecom_unadded_cnt = wecom_obj.get("unadded_period_cnt") if wecom_is_period else wecom_obj.get("unadded_cum_cnt")
    wecom_unadded_lbl = "期间未添加" if wecom_is_period else "未添加"
    f_wecom = fb.add(
        category="kpi",
        page="online_sales",
        label="企微添加率",
        value=wecom_obj.get("active_rate_pct"),
        formatted=f"{_fmt_pct(wecom_obj.get('active_rate_pct'))}（{wecom_unadded_lbl}{_fmt_int(wecom_unadded_cnt, '人')}）",
        unit="%",
        scope=scope_name,
    )
    task_obj = onkpi.get("task_exec") or {}
    f_task = fb.add(
        category="kpi",
        page="online_sales",
        label="任务执行率（朋友圈+群发）",
        value=task_obj.get("rate_pct"),
        formatted=f"{_fmt_pct(task_obj.get('rate_pct'))}（待执行{_fmt_int(task_obj.get('pending_cnt'), '项')}）",
        unit="%",
        scope=scope_name,
    )
    inv_obj = onkpi.get("invite_maintenance") or {}
    f_invite = fb.add(
        category="kpi",
        page="online_sales",
        label="EC邀约维护率",
        value=inv_obj.get("rate_pct"),
        formatted=f"{_fmt_pct(inv_obj.get('rate_pct'))}（未维护{_fmt_int(inv_obj.get('pending_cnt'), '人')}）",
        unit="%",
        scope=scope_name,
    )

    # Page 3: 会员结构
    f_mem_total = fb.add(
        category="kpi",
        page="member_structure",
        label="全量会员总数",
        value=mkpi.get("total_members", {}).get("count"),
        formatted=_fmt_int(mkpi.get("total_members", {}).get("count"), "人"),
        unit="人",
        scope=scope_name,
    )
    f_mem_buy = fb.add(
        category="kpi",
        page="member_structure",
        label="有消费会员人数",
        value=mkpi.get("purchasing_members", {}).get("count"),
        formatted=f"{_fmt_int(mkpi.get('purchasing_members', {}).get('count'), '人')}（同比{_fmt_pct(mkpi.get('purchasing_members', {}).get('yoy_pct'), signed=True)}）",
        unit="人",
        scope=scope_name,
    )
    f_mem_sales = fb.add(
        category="kpi",
        page="member_structure",
        label="会员贡献销售额",
        value=mkpi.get("member_sales", {}).get("sales_wan"),
        formatted=f"{_fmt_wan(mkpi.get('member_sales', {}).get('sales_wan'))}（同比{_fmt_pct(mkpi.get('member_sales', {}).get('yoy_pct'), signed=True)}）",
        unit="万元",
        scope=scope_name,
    )
    bday_obj = mkpi.get("birthday") or {}
    f_bday = fb.add(
        category="kpi",
        page="member_structure",
        label="生日顾客有效回购率",
        value=bday_obj.get("repurchase_rate_pct"),
        formatted=f"{_fmt_pct(bday_obj.get('repurchase_rate_pct'))}（生日顾客{_fmt_int(bday_obj.get('count'), '人')}）",
        unit="%",
        scope=scope_name,
    )

    # Page 4: 会员资产
    f_rech = fb.add(
        category="kpi",
        page="member_assets",
        label="储值充值金额",
        value=akpi.get("recharge", {}).get("amount_wan"),
        formatted=f"{_fmt_wan(akpi.get('recharge', {}).get('amount_wan'))}（同比{_fmt_pct(akpi.get('recharge', {}).get('yoy_pct'), signed=True)}）",
        unit="万元",
        scope=scope_name,
    )
    f_pick = fb.add(
        category="kpi",
        page="member_assets",
        label="提货消费金额",
        value=akpi.get("pickup", {}).get("amount_wan"),
        formatted=f"{_fmt_wan(akpi.get('pickup', {}).get('amount_wan'))}（占充值{_fmt_pct(akpi.get('pickup', {}).get('ratio_to_recharge_pct'))}）",
        unit="万元",
        scope=scope_name,
    )
    f_bal = fb.add(
        category="kpi",
        page="member_assets",
        label="储值余额",
        value=akpi.get("stored_balance", {}).get("amount_wan"),
        formatted=_fmt_wan(akpi.get("stored_balance", {}).get("amount_wan")),
        unit="万元",
        scope=scope_name,
    )
    f_pts_dig = fb.add(
        category="kpi",
        page="member_assets",
        label="积分消化率",
        value=akpi.get("points_digestion", {}).get("rate_pct"),
        formatted=f"{_fmt_pct(akpi.get('points_digestion', {}).get('rate_pct'))}（新增{akpi.get('points_gain', {}).get('points_wan', 0)}万分 / 消化{akpi.get('points_used', {}).get('points_wan', 0)}万分）",
        unit="%",
        scope=scope_name,
    )
    gift_obj = member_assets.get("gift_redemption") or {}
    f_gift = fb.add(
        category="kpi",
        page="member_assets",
        label="礼品领礼购买转化率",
        value=gift_obj.get("conversion_rate_pct"),
        formatted=f"{_fmt_pct(gift_obj.get('conversion_rate_pct'))}（核销{_fmt_int(gift_obj.get('redeemed_cnt'), '件')}，带动{_fmt_wan(gift_obj.get('driven_sales_wan'))}）",
        unit="%",
        scope=scope_name,
    )

    # ------------------------------------------------------------------
    # 2. 维度排名事实登记（条线 / 运营负责人 / 品牌 / 业态）
    # ------------------------------------------------------------------
    rankings = overview.get("rankings") or {}
    rank_fact_ids: dict[tuple[str, str], str] = {}
    dim_cn = {"line": "管理条线", "supervisor": "运营负责人", "brand": "品牌", "biz_type": "业态"}
    for dim_key in ("line", "supervisor", "brand", "biz_type"):
        for item in rankings.get(dim_key) or []:
            fid = fb.add(
                category=f"ranking_{dim_key}",
                page="overview",
                label=f"{dim_cn[dim_key]}·{item['label']}完成率与达成",
                value=item.get("completion_rate_pct"),
                formatted=(
                    f"完成率{_fmt_pct(item.get('completion_rate_pct'))}，"
                    f"达成{_fmt_wan(item.get('sales_wan'))}（占比{_fmt_pct(item.get('sales_share_pct'))}，"
                    f"同比{_fmt_pct(item.get('yoy_pct'), signed=True)}）"
                ),
                unit="%",
                scope=str(item.get("label") or item.get("key")),
            )
            rank_fact_ids[(dim_key, str(item.get("key")))] = fid

    # ------------------------------------------------------------------
    # 3. 确定性红/黄/绿异常扫描（严格遵循 R05 可配置 AlertThresholds）
    # ------------------------------------------------------------------
    good_comp = thresholds.completion_good_pct
    warn_comp = thresholds.completion_warn_pct
    warn_yoy = thresholds.yoy_warn_pct
    warn_wecom = thresholds.wecom_warn_pct
    warn_exec = thresholds.task_exec_warn_pct
    warn_invite = thresholds.invite_warn_pct

    anomalies: list[dict[str, Any]] = []

    def _push_anomaly(
        *,
        severity: str,
        page: str,
        dimension: str,
        target_name: str,
        metric_label: str,
        actual_text: str,
        threshold_text: str,
        fact_id: str,
        summary: str,
        suggested_action: str,
        impact_score: float = 0.0,
    ) -> None:
        anomalies.append(
            {
                "anomaly_id": "",
                "severity": severity,  # red | amber | green
                "page": page,
                "page_label": _PAGE_LABELS.get(page, page),
                "dimension": dimension,
                "target_name": target_name,
                "metric_label": metric_label,
                "actual_text": actual_text,
                "threshold_text": threshold_text,
                "fact_id": fact_id,
                "summary": summary,
                "suggested_action": suggested_action,
                "_impact": impact_score,
            }
        )

    # 3.1 整体范围核心预警与亮点（支持 monthly_target 月度全额目标 与 time_pace 序时时间进度双基准）
    comp_obj = okpi.get("completion") or {}
    comp_val = _d(comp_obj.get("rate_pct"))
    time_pace_val = _d(comp_obj.get("time_pace_pct"))
    pace_gap_val = _d(comp_obj.get("pace_gap_pp"))
    benchmark_mode = str(comp_obj.get("benchmark_mode") or "monthly_target")
    use_time_pace = benchmark_mode == "time_pace" and time_pace_val is not None
    pace_warn_buffer = max(Decimal("5.0"), good_comp - warn_comp)
    if time_pace_val is not None:
        fb.add(
            category="kpi",
            page="overview",
            label="当月序时时间进度",
            value=float(time_pace_val),
            formatted=(
                f"{_fmt_pct(time_pace_val)}（已过 {comp_obj.get('elapsed_days') or '—'}/"
                f"{comp_obj.get('total_month_days') or '—'} 天）"
            ),
            unit="%",
            scope=scope_name,
        )

    if comp_val is not None:
        if use_time_pace and pace_gap_val is not None and time_pace_val is not None:
            if pace_gap_val < -pace_warn_buffer:
                _push_anomaly(
                    severity="red",
                    page="overview",
                    dimension="region",
                    target_name=scope_name,
                    metric_label="整体序时达成进度",
                    actual_text=f"{_fmt_pct(comp_val)}（欠{abs(pace_gap_val):.2f}个百分点）",
                    threshold_text=f"序时进度 {_fmt_pct(time_pace_val)}（滞后容差 {pace_warn_buffer:.1f}个百分点）",
                    fact_id=f_comp,
                    summary=(
                        f"{scope_name}整体完成率 {_fmt_pct(comp_val)}，落后当月序时进度 {_fmt_pct(time_pace_val)} "
                        f"达 {abs(pace_gap_val):.2f} 个百分点，触发序时滞后红灯预警。"
                    ),
                    suggested_action="聚焦落后序时进度最多的重点门店与负责人，加快冲刺节奏追赶时间进度。",
                    impact_score=1000.0 + float(abs(pace_gap_val)),
                )
            elif pace_gap_val < Decimal("0"):
                _push_anomaly(
                    severity="amber",
                    page="overview",
                    dimension="region",
                    target_name=scope_name,
                    metric_label="整体序时达成进度",
                    actual_text=f"{_fmt_pct(comp_val)}（欠{abs(pace_gap_val):.2f}个百分点）",
                    threshold_text=f"序时进度 {_fmt_pct(time_pace_val)}",
                    fact_id=f_comp,
                    summary=(
                        f"{scope_name}整体完成率 {_fmt_pct(comp_val)}，略低于当月序时进度 {_fmt_pct(time_pace_val)}"
                        f"（欠 {abs(pace_gap_val):.2f} 个百分点），需关注进度补差。"
                    ),
                    suggested_action="提前锁定近期大单与老客复购窗口，尽快追平当月时间进度。",
                    impact_score=760.0 + float(abs(pace_gap_val)),
                )
            else:
                _push_anomaly(
                    severity="green",
                    page="overview",
                    dimension="region",
                    target_name=scope_name,
                    metric_label="整体序时达成进度",
                    actual_text=f"{_fmt_pct(comp_val)}（超+{pace_gap_val:.2f}个百分点）",
                    threshold_text=f"序时进度 >= {_fmt_pct(time_pace_val)}",
                    fact_id=f_comp,
                    summary=(
                        f"{scope_name}整体完成率 {_fmt_pct(comp_val)}，领先当月序时进度 {_fmt_pct(time_pace_val)} "
                        f"{pace_gap_val:.2f} 个百分点，整体节奏健康。"
                    ),
                    suggested_action="保持领先节奏并沉淀标杆门店经验在区内复制推广。",
                    impact_score=500.0,
                )
        elif comp_val < warn_comp:
            gap_wan = (_d(okpi.get("completion", {}).get("target_wan")) or Decimal("0")) - (
                _d(okpi.get("sales", {}).get("achieved_wan")) or Decimal("0")
            )
            _push_anomaly(
                severity="red",
                page="overview",
                dimension="region",
                target_name=scope_name,
                metric_label="整体目标完成率",
                actual_text=_fmt_pct(comp_val),
                threshold_text=f"预警线 < {warn_comp:.1f}%",
                fact_id=f_comp,
                summary=f"{scope_name}整体完成率 {_fmt_pct(comp_val)}，低于预警线 {warn_comp:.1f}%（尚存目标缺口 {_fmt_wan(max(Decimal('0'), gap_wan))}）。",
                suggested_action="聚焦目标缺口最大的重点门店与滞后负责人，冲刺大单成交与老客回购。",
                impact_score=1000.0 + float(warn_comp - comp_val),
            )
        elif comp_val >= good_comp:
            _push_anomaly(
                severity="green",
                page="overview",
                dimension="region",
                target_name=scope_name,
                metric_label="整体目标完成率",
                actual_text=_fmt_pct(comp_val),
                threshold_text=f"达标线 >= {good_comp:.1f}%",
                fact_id=f_comp,
                summary=f"{scope_name}整体完成率已达 {_fmt_pct(comp_val)}，提前突破达标线（{good_comp:.1f}%）。",
                suggested_action="总结高达成门店的连带率与会员复购打法，在区内横向复制推广。",
                impact_score=500.0,
            )

    yoy_val = _d(okpi.get("sales", {}).get("yoy_pct"))
    if yoy_val is not None and yoy_val <= warn_yoy:
        _push_anomaly(
            severity="red",
            page="overview",
            dimension="region",
            target_name=scope_name,
            metric_label="整体销售同比",
            actual_text=_fmt_pct(yoy_val, signed=True),
            threshold_text=f"预警线 <= {warn_yoy:.1f}%",
            fact_id=f_yoy,
            summary=f"{scope_name}销售同比 {_fmt_pct(yoy_val, signed=True)}，触发同比下滑红灯预警（同期 {_fmt_wan(okpi.get('prior_sales', {}).get('prior_wan'))}）。",
            suggested_action="拆解撤店影响与在营店同店下滑原因，重点排查客单价与老客贡献变化。",
            impact_score=950.0 + float(abs(yoy_val)),
        )
    elif yoy_val is not None and yoy_val >= Decimal("5.0"):
        _push_anomaly(
            severity="green",
            page="overview",
            dimension="region",
            target_name=scope_name,
            metric_label="整体销售同比",
            actual_text=_fmt_pct(yoy_val, signed=True),
            threshold_text="正增长亮点",
            fact_id=f_yoy,
            summary=f"{scope_name}销售实现同比正增长 {_fmt_pct(yoy_val, signed=True)}。",
            suggested_action="保持当前营销节奏与高价值会员维护频次。",
            impact_score=300.0,
        )

    # 3.2 线上销售 & 运营执行（整体）
    mall_yoy = _d(onkpi.get("mall_sales", {}).get("yoy_pct"))
    if mall_yoy is not None and mall_yoy >= Decimal("20.0"):
        _push_anomaly(
            severity="green",
            page="online_sales",
            dimension="region",
            target_name=scope_name,
            metric_label="双商城销售同比",
            actual_text=_fmt_pct(mall_yoy, signed=True),
            threshold_text="线上高增长亮点",
            fact_id=f_mall_yoy,
            summary=f"双商城达成 {_fmt_wan(onkpi.get('mall_sales', {}).get('total_wan'))}，同比大幅增长 {_fmt_pct(mall_yoy, signed=True)}（占总业绩 {_fmt_pct(onkpi.get('mall_sales', {}).get('share_of_total_sales_pct'))}）。",
            suggested_action="继续扩大 EEKA 商城与品牌商城小程序商品联动，提升单店线上占比。",
            impact_score=480.0,
        )

    wecom_rate = _d(wecom_obj.get("active_rate_pct"))
    if wecom_rate is not None and wecom_rate < warn_wecom:
        _push_anomaly(
            severity="red" if wecom_rate < warn_wecom - Decimal("10") else "amber",
            page="online_sales",
            dimension="region",
            target_name=scope_name,
            metric_label="企微添加率",
            actual_text=_fmt_pct(wecom_rate),
            threshold_text=f"预警线 < {warn_wecom:.1f}%",
            fact_id=f_wecom,
            summary=f"企微添加率 {_fmt_pct(wecom_rate)}，低于预警线 {warn_wecom:.1f}%，{wecom_unadded_lbl} {_fmt_int(wecom_unadded_cnt, '人')}。",
            suggested_action="针对新客收银环节强化企微引导话术，日清日结未添加消费新客。",
            impact_score=820.0,
        )

    task_rate = _d(task_obj.get("rate_pct"))
    if task_rate is not None and task_rate < warn_exec:
        _push_anomaly(
            severity="red" if task_rate < warn_exec - Decimal("10") else "amber",
            page="online_sales",
            dimension="region",
            target_name=scope_name,
            metric_label="任务执行率（朋友圈+群发）",
            actual_text=_fmt_pct(task_rate),
            threshold_text=f"预警线 < {warn_exec:.1f}%",
            fact_id=f_task,
            summary=f"朋友圈+群发任务执行率 {_fmt_pct(task_rate)}，低于预警线 {warn_exec:.1f}%（待执行 {_fmt_int(task_obj.get('pending_cnt'), '项')}）。",
            suggested_action="督促滞后门店导购按日清零企微朋友圈与群发任务。",
            impact_score=800.0,
        )

    inv_rate = _d(inv_obj.get("rate_pct"))
    if inv_rate is not None and inv_rate < warn_invite:
        _push_anomaly(
            severity="red" if inv_rate < warn_invite - Decimal("15") else "amber",
            page="online_sales",
            dimension="region",
            target_name=scope_name,
            metric_label="EC邀约维护率",
            actual_text=_fmt_pct(inv_rate),
            threshold_text=f"预警线 < {warn_invite:.1f}%",
            fact_id=f_invite,
            summary=f"核心邀约任务维护率 {_fmt_pct(inv_rate)}，低于预警线 {warn_invite:.1f}%（尚有 {_fmt_int(inv_obj.get('pending_cnt'), '人')} 未维护）。",
            suggested_action="优先回访 30 天即将降级金卡/黑金卡与当月有效休眠生日客群。",
            impact_score=810.0,
        )

    # 3.3 会员结构与会员资产（整体）
    mem_buy_yoy = _d(mkpi.get("purchasing_members", {}).get("yoy_pct"))
    if mem_buy_yoy is not None and mem_buy_yoy <= warn_yoy:
        _push_anomaly(
            severity="amber",
            page="member_structure",
            dimension="region",
            target_name=scope_name,
            metric_label="有消费会员同比",
            actual_text=_fmt_pct(mem_buy_yoy, signed=True),
            threshold_text=f"预警线 <= {warn_yoy:.1f}%",
            fact_id=f_mem_buy,
            summary=f"有消费会员 {_fmt_int(mkpi.get('purchasing_members', {}).get('count'), '人')}，同比 {_fmt_pct(mem_buy_yoy, signed=True)}，老客到店频次偏弱。",
            suggested_action="结合 6A/6B 高潜休眠客名单定向邀约，提升金卡+复购转化。",
            impact_score=740.0,
        )

    bday_rate = _d(bday_obj.get("repurchase_rate_pct"))
    if bday_rate is not None and bday_rate < Decimal("20.0"):
        _push_anomaly(
            severity="amber",
            page="member_structure",
            dimension="region",
            target_name=scope_name,
            metric_label="生日顾客有效回购率",
            actual_text=_fmt_pct(bday_rate),
            threshold_text="参考关注线 < 20.0%",
            fact_id=f_bday,
            summary=f"本月生日顾客有效回购率 {_fmt_pct(bday_rate)}（生日客群 {_fmt_int(bday_obj.get('count'), '人')}），仍有较大唤醒空间。",
            suggested_action="提前 7 天推送生日礼遇与专属试穿邀约，跟进未核销生日权益客户。",
            impact_score=620.0,
        )

    rech_yoy = _d(akpi.get("recharge", {}).get("yoy_pct"))
    if rech_yoy is not None and rech_yoy <= warn_yoy:
        _push_anomaly(
            severity="amber",
            page="member_assets",
            dimension="region",
            target_name=scope_name,
            metric_label="储值充值同比",
            actual_text=_fmt_pct(rech_yoy, signed=True),
            threshold_text=f"预警线 <= {warn_yoy:.1f}%",
            fact_id=f_rech,
            summary=f"储值充值达成 {_fmt_wan(akpi.get('recharge', {}).get('amount_wan'))}，同比 {_fmt_pct(rech_yoy, signed=True)}。",
            suggested_action="结合冬装大单与会员礼遇活动推进高客单储值锁客。",
            impact_score=730.0,
        )

    net_rech = _d(akpi.get("stored_balance", {}).get("net_recharge_minus_pickup_wan"))
    if net_rech is not None and net_rech < Decimal("0"):
        _push_anomaly(
            severity="amber",
            page="member_assets",
            dimension="region",
            target_name=scope_name,
            metric_label="储值净流入（充值减提货）",
            actual_text=f"{net_rech:.2f}万元",
            threshold_text="关注线 < 0 万元",
            fact_id=f_pick,
            summary=f"本期提货消费（{_fmt_wan(akpi.get('pickup', {}).get('amount_wan'))}）高于充值（{_fmt_wan(akpi.get('recharge', {}).get('amount_wan'))}），储值净变动 {net_rech:.2f} 万元。",
            suggested_action="在提货高发门店同步推进续充与阶梯满赠，保持储值蓄水池稳定。",
            impact_score=680.0,
        )

    pts_rate = _d(akpi.get("points_digestion", {}).get("rate_pct"))
    if pts_rate is not None and pts_rate < Decimal("50.0"):
        _push_anomaly(
            severity="amber",
            page="member_assets",
            dimension="region",
            target_name=scope_name,
            metric_label="积分消化率",
            actual_text=_fmt_pct(pts_rate),
            threshold_text="关注线 < 50.0%",
            fact_id=f_pts_dig,
            summary=f"积分消化率 {_fmt_pct(pts_rate)}（消化÷新增），积分撬动复购力度不足。",
            suggested_action="在年底清零或节点促销中引导导购主动提醒顾客使用积分抵现/兑礼。",
            impact_score=610.0,
        )

    gift_conv = _d(gift_obj.get("conversion_rate_pct"))
    if gift_conv is not None and gift_conv >= Decimal("65.0"):
        _push_anomaly(
            severity="green",
            page="member_assets",
            dimension="region",
            target_name=scope_name,
            metric_label="礼品领礼购买转化率",
            actual_text=_fmt_pct(gift_conv),
            threshold_text="高转化亮点 >= 65.0%",
            fact_id=f_gift,
            summary=f"会员领礼有购买占比达 {_fmt_pct(gift_conv)}，核销 {_fmt_int(gift_obj.get('redeemed_cnt'), '件')} 带动销售 {_fmt_wan(gift_obj.get('driven_sales_wan'))}。",
            suggested_action="对库存充足但领礼率偏低的门店加强到店领礼邀约，放大连带销售。",
            impact_score=440.0,
        )
    elif gift_conv is not None and gift_conv < Decimal("50.0"):
        _push_anomaly(
            severity="amber",
            page="member_assets",
            dimension="region",
            target_name=scope_name,
            metric_label="礼品领礼购买转化率",
            actual_text=_fmt_pct(gift_conv),
            threshold_text="关注线 < 50.0%",
            fact_id=f_gift,
            summary=f"会员领礼有购买占比仅 {_fmt_pct(gift_conv)}，单纯领礼未成交比例较高。",
            suggested_action="优化导购到店领礼后的搭配试穿流程，提升领礼转化客单。",
            impact_score=640.0,
        )

    # 3.4 维度层（条线 / 运营负责人 / 品牌）异常与标杆
    for dim_key, dim_title in (("line", "条线"), ("supervisor", "运营负责人"), ("brand", "品牌")):
        items = rankings.get(dim_key) or []
        for item in items:
            c_rate = _d(item.get("completion_rate_pct"))
            item_gap = _d(item.get("pace_gap_pp"))
            y_rate = _d(item.get("yoy_pct"))
            sales_w = _d(item.get("sales_wan")) or Decimal("0")
            tar_w = _d(item.get("target_wan")) or Decimal("0")
            fid = rank_fact_ids.get((dim_key, str(item.get("key"))), f_comp)
            lbl = str(item.get("label") or item.get("key"))
            if tar_w <= 0:
                continue
            if use_time_pace and c_rate is not None and item_gap is not None and time_pace_val is not None:
                if item_gap < -pace_warn_buffer:
                    sev = "red" if item_gap < -(pace_warn_buffer + Decimal("10")) else "amber"
                    _push_anomaly(
                        severity=sev,
                        page="overview",
                        dimension=dim_key,
                        target_name=lbl,
                        metric_label=f"{dim_title}序时进度",
                        actual_text=f"{_fmt_pct(c_rate)}（欠{abs(item_gap):.2f}个百分点）",
                        threshold_text=f"序时进度 {_fmt_pct(time_pace_val)}",
                        fact_id=fid,
                        summary=f"{dim_title}「{lbl}」完成率 {_fmt_pct(c_rate)}，落后序时进度 {abs(item_gap):.2f} 个百分点（达成 {_fmt_wan(sales_w)} / 目标 {_fmt_wan(tar_w)}）。",
                        suggested_action=f"重点复盘「{lbl}」旗下落后序时进度的门店，加快大单与会员跟进。",
                        impact_score=700.0 + float(abs(item_gap)),
                    )
                elif item_gap >= Decimal("0"):
                    _push_anomaly(
                        severity="green",
                        page="overview",
                        dimension=dim_key,
                        target_name=lbl,
                        metric_label=f"{dim_title}序时进度",
                        actual_text=f"{_fmt_pct(c_rate)}（超+{item_gap:.2f}个百分点）",
                        threshold_text=f"序时进度 >= {_fmt_pct(time_pace_val)}",
                        fact_id=fid,
                        summary=f"{dim_title}「{lbl}」完成率 {_fmt_pct(c_rate)}，领先序时进度 {item_gap:.2f} 个百分点（达成 {_fmt_wan(sales_w)}）。",
                        suggested_action=f"提炼「{lbl}」领先序时进度的打法供其他团队借鉴。",
                        impact_score=380.0 + float(sales_w),
                    )
                elif y_rate is not None and y_rate <= warn_yoy:
                    _push_anomaly(
                        severity="amber",
                        page="overview",
                        dimension=dim_key,
                        target_name=lbl,
                        metric_label=f"{dim_title}销售同比",
                        actual_text=_fmt_pct(y_rate, signed=True),
                        threshold_text=f"预警线 <= {warn_yoy:.1f}%",
                        fact_id=fid,
                        summary=f"{dim_title}「{lbl}」销售同比 {_fmt_pct(y_rate, signed=True)}，下滑明显。",
                        suggested_action=f"核查「{lbl}」同比下滑主力门店的客流、大单与新老客结构。",
                        impact_score=660.0 + float(abs(y_rate)),
                    )
            elif c_rate is not None and c_rate < warn_comp:
                sev = "red" if c_rate < warn_comp - Decimal("15") else "amber"
                gap = max(Decimal("0"), tar_w - sales_w)
                _push_anomaly(
                    severity=sev,
                    page="overview",
                    dimension=dim_key,
                    target_name=lbl,
                    metric_label=f"{dim_title}完成率",
                    actual_text=_fmt_pct(c_rate),
                    threshold_text=f"预警线 < {warn_comp:.1f}%",
                    fact_id=fid,
                    summary=f"{dim_title}「{lbl}」完成率 {_fmt_pct(c_rate)}（达成 {_fmt_wan(sales_w)} / 目标 {_fmt_wan(tar_w)}，缺口 {_fmt_wan(gap)}）。",
                    suggested_action=f"重点复盘「{lbl}」旗下大缺口门店，下钻跟踪连带率与重点会员回访。",
                    impact_score=700.0 + float(gap),
                )
            elif c_rate is not None and c_rate >= good_comp:
                _push_anomaly(
                    severity="green",
                    page="overview",
                    dimension=dim_key,
                    target_name=lbl,
                    metric_label=f"{dim_title}完成率",
                    actual_text=_fmt_pct(c_rate),
                    threshold_text=f"达标 >= {good_comp:.1f}%",
                    fact_id=fid,
                    summary=f"{dim_title}「{lbl}」完成率 {_fmt_pct(c_rate)}，达成 {_fmt_wan(sales_w)}，表现突出。",
                    suggested_action=f"提炼「{lbl}」高完成率执行经验供其他团队借鉴。",
                    impact_score=380.0 + float(sales_w),
                )
            elif y_rate is not None and y_rate <= warn_yoy:
                _push_anomaly(
                    severity="amber",
                    page="overview",
                    dimension=dim_key,
                    target_name=lbl,
                    metric_label=f"{dim_title}销售同比",
                    actual_text=_fmt_pct(y_rate, signed=True),
                    threshold_text=f"预警线 <= {warn_yoy:.1f}%",
                    fact_id=fid,
                    summary=f"{dim_title}「{lbl}」销售同比 {_fmt_pct(y_rate, signed=True)}，下滑明显。",
                    suggested_action=f"核查「{lbl}」同比下滑主力门店的客流、大单与新老客结构。",
                    impact_score=660.0 + float(abs(y_rate)),
                )

    # 3.5 单店层精准抓手（Top 缺口滞后店、Top 标杆店、线上/企微短板店）
    ov_stores = [r for r in (overview.get("store_rows") or []) if not r.get("is_closed")]
    lagging_stores: list[tuple[Decimal, dict[str, Any]]] = []
    star_stores: list[tuple[Decimal, dict[str, Any]]] = []
    for st in ov_stores:
        tar = _d(st.get("target_wan")) or Decimal("0")
        sal = _d(st.get("sales_wan")) or Decimal("0")
        cr = _d(st.get("completion_rate_pct"))
        st_gap = _d(st.get("pace_gap_pp"))
        if tar <= 0 or cr is None:
            continue
        if use_time_pace and st_gap is not None:
            if st_gap < -pace_warn_buffer:
                lagging_stores.append((abs(st_gap), st))
            elif st_gap >= Decimal("0"):
                star_stores.append((st_gap, st))
        else:
            if cr < warn_comp:
                lagging_stores.append((max(Decimal("0"), tar - sal), st))
            elif cr >= good_comp:
                star_stores.append((cr, st))

    lagging_stores.sort(key=lambda x: x[0], reverse=True)
    for lag_metric, st in lagging_stores[:6]:
        sname = str(st["store_name"])
        cr = _d(st.get("completion_rate_pct")) or Decimal("0")
        st_gap = _d(st.get("pace_gap_pp"))
        if use_time_pace and st_gap is not None and time_pace_val is not None:
            fid = fb.add(
                category="store_lagging",
                page="overview",
                label=f"滞后门店·{sname}",
                value=float(cr),
                formatted=(
                    f"完成率{_fmt_pct(cr)}（欠序时进度{abs(st_gap):.2f}个百分点），"
                    f"达成{_fmt_wan(st.get('sales_wan'))}/目标{_fmt_wan(st.get('target_wan'))}"
                    f"（同比{_fmt_pct(st.get('yoy_pct'), signed=True)}，负责人：{st.get('supervisor') or '未分配'}）"
                ),
                unit="%",
                scope=sname,
            )
            _push_anomaly(
                severity="red" if st_gap < -(pace_warn_buffer + Decimal("15")) else "amber",
                page="overview",
                dimension="store",
                target_name=sname,
                metric_label="单店序时达成进度",
                actual_text=f"{_fmt_pct(cr)}（欠{abs(st_gap):.2f}个百分点）",
                threshold_text=f"序时进度 {_fmt_pct(time_pace_val)}",
                fact_id=fid,
                summary=f"门店「{sname}」（负责人：{st.get('supervisor') or '—'}）完成率 {_fmt_pct(cr)}，落后序时进度 {abs(st_gap):.2f} 个百分点。",
                suggested_action="点击门店下钻检查客单价、大单、企微与金卡回购短板，制定日度追赶计划。",
                impact_score=580.0 + float(abs(st_gap)),
            )
        else:
            gap_wan = lag_metric
            fid = fb.add(
                category="store_lagging",
                page="overview",
                label=f"滞后门店·{sname}",
                value=float(cr),
                formatted=(
                    f"完成率{_fmt_pct(cr)}，达成{_fmt_wan(st.get('sales_wan'))}/目标{_fmt_wan(st.get('target_wan'))}"
                    f"（缺口{_fmt_wan(gap_wan)}，同比{_fmt_pct(st.get('yoy_pct'), signed=True)}，负责人：{st.get('supervisor') or '未分配'}）"
                ),
                unit="%",
                scope=sname,
            )
            _push_anomaly(
                severity="red" if cr < warn_comp - Decimal("20") else "amber",
                page="overview",
                dimension="store",
                target_name=sname,
                metric_label="单店目标完成率",
                actual_text=_fmt_pct(cr),
                threshold_text=f"预警线 < {warn_comp:.1f}%",
                fact_id=fid,
                summary=f"门店「{sname}」（负责人：{st.get('supervisor') or '—'}）完成率 {_fmt_pct(cr)}，目标缺口 {_fmt_wan(gap_wan)}。",
                suggested_action="点击门店下钻检查客单价、大单、企微与金卡回购短板，制定日度追赶计划。",
                impact_score=580.0 + float(gap_wan),
            )

    star_stores.sort(key=lambda x: x[0], reverse=True)
    for star_metric, st in star_stores[:3]:
        sname = str(st["store_name"])
        cr = _d(st.get("completion_rate_pct")) or Decimal("0")
        st_gap = _d(st.get("pace_gap_pp"))
        if use_time_pace and st_gap is not None and time_pace_val is not None:
            fid = fb.add(
                category="store_star",
                page="overview",
                label=f"标杆门店·{sname}",
                value=float(cr),
                formatted=(
                    f"完成率{_fmt_pct(cr)}（领先序时进度+{st_gap:.2f}个百分点），达成{_fmt_wan(st.get('sales_wan'))}"
                    f"（同比{_fmt_pct(st.get('yoy_pct'), signed=True)}，负责人：{st.get('supervisor') or '未分配'}）"
                ),
                unit="%",
                scope=sname,
            )
            _push_anomaly(
                severity="green",
                page="overview",
                dimension="store",
                target_name=sname,
                metric_label="单店序时达成进度",
                actual_text=f"{_fmt_pct(cr)}（超+{st_gap:.2f}个百分点）",
                threshold_text=f"序时进度 >= {_fmt_pct(time_pace_val)}",
                fact_id=fid,
                summary=f"标杆门店「{sname}」（负责人：{st.get('supervisor') or '—'}）完成率 {_fmt_pct(cr)}，领先序时进度 {st_gap:.2f} 个百分点。",
                suggested_action="沉淀该店高转化经验用于晨会分享与案例复制。",
                impact_score=260.0 + float(star_metric),
            )
        else:
            fid = fb.add(
                category="store_star",
                page="overview",
                label=f"标杆门店·{sname}",
                value=float(cr),
                formatted=(
                    f"完成率{_fmt_pct(cr)}，达成{_fmt_wan(st.get('sales_wan'))}"
                    f"（同比{_fmt_pct(st.get('yoy_pct'), signed=True)}，负责人：{st.get('supervisor') or '未分配'}）"
                ),
                unit="%",
                scope=sname,
            )
            _push_anomaly(
                severity="green",
                page="overview",
                dimension="store",
                target_name=sname,
                metric_label="单店目标完成率",
                actual_text=_fmt_pct(cr),
                threshold_text=f"达标 >= {good_comp:.1f}%",
                fact_id=fid,
                summary=f"标杆门店「{sname}」（负责人：{st.get('supervisor') or '—'}）完成率达 {_fmt_pct(cr)}，达成 {_fmt_wan(st.get('sales_wan'))}。",
                suggested_action="沉淀该店高转化经验用于晨会分享与案例复制。",
                impact_score=260.0 + float(cr),
            )

    # 线上短板门店（企微或执行率明显低于预警线且有业务基数）
    online_stores = online.get("store_rows") or []
    wecom_lags = [
        r
        for r in online_stores
        if (r.get("new_member_paid_cnt") or 0) >= 10
        and _d(r.get("wecom_rate_pct")) is not None
        and (_d(r.get("wecom_rate_pct")) or Decimal("0")) < warn_wecom
    ]
    wecom_lags.sort(key=lambda r: float(r.get("wecom_rate_pct") or 0))
    for st in wecom_lags[:3]:
        sname = str(st["store_name"])
        wr = _d(st.get("wecom_rate_pct")) or Decimal("0")
        fid = fb.add(
            category="store_online_lag",
            page="online_sales",
            label=f"企微短板门店·{sname}",
            value=float(wr),
            formatted=f"企微添加率{_fmt_pct(wr)}（新增有消费{_fmt_int(st.get('new_member_paid_cnt'), '人')}，负责人：{st.get('supervisor') or '—'}）",
            unit="%",
            scope=sname,
        )
        _push_anomaly(
            severity="amber",
            page="online_sales",
            dimension="store",
            target_name=sname,
            metric_label="单店企微添加率",
            actual_text=_fmt_pct(wr),
            threshold_text=f"预警线 < {warn_wecom:.1f}%",
            fact_id=fid,
            summary=f"门店「{sname}」新增有消费 {_fmt_int(st.get('new_member_paid_cnt'), '人')}，企微添加率仅 {_fmt_pct(wr)}。",
            suggested_action="检查收银台企微活码与导购添加激励，补加近期成交新客。",
            impact_score=510.0 + float(warn_wecom - wr),
        )

    exec_lags = [
        r
        for r in online_stores
        if (r.get("exec_target_cnt") or 0) >= 5
        and _d(r.get("exec_rate_pct")) is not None
        and (_d(r.get("exec_rate_pct")) or Decimal("0")) < warn_exec
    ]
    exec_lags.sort(key=lambda r: float(r.get("exec_rate_pct") or 0))
    for st in exec_lags[:3]:
        sname = str(st["store_name"])
        er = _d(st.get("exec_rate_pct")) or Decimal("0")
        fid = fb.add(
            category="store_exec_lag",
            page="online_sales",
            label=f"任务执行短板门店·{sname}",
            value=float(er),
            formatted=f"任务执行率{_fmt_pct(er)}（应执行{_fmt_int(st.get('exec_target_cnt'))}/已执行{_fmt_int(st.get('exec_done_cnt'))}）",
            unit="%",
            scope=sname,
        )
        _push_anomaly(
            severity="amber",
            page="online_sales",
            dimension="store",
            target_name=sname,
            metric_label="单店任务执行率",
            actual_text=_fmt_pct(er),
            threshold_text=f"预警线 < {warn_exec:.1f}%",
            fact_id=fid,
            summary=f"门店「{sname}」企微朋友圈/群发任务执行率 {_fmt_pct(er)}，存在待补发任务。",
            suggested_action="由运营负责人定向提醒店长每日巡检 EC 任务进度。",
            impact_score=500.0 + float(warn_exec - er),
        )

    # 礼品高库存零/低核销门店提醒
    asset_stores = member_assets.get("store_rows") or []
    gift_lags = [
        r
        for r in asset_stores
        if (r.get("gift_closing_stock") or 0) >= 80 and (r.get("gift_redeemed_cnt") or 0) <= 5
    ]
    gift_lags.sort(key=lambda r: int(r.get("gift_closing_stock") or 0), reverse=True)
    for st in gift_lags[:2]:
        sname = str(st["store_name"])
        fid = fb.add(
            category="store_gift_lag",
            page="member_assets",
            label=f"礼品滞销门店·{sname}",
            value=int(st.get("gift_closing_stock") or 0),
            formatted=f"期末库存{_fmt_int(st.get('gift_closing_stock'), '件')}，本期仅核销{_fmt_int(st.get('gift_redeemed_cnt'), '件')}",
            unit="件",
            scope=sname,
        )
        _push_anomaly(
            severity="amber",
            page="member_assets",
            dimension="store",
            target_name=sname,
            metric_label="礼品库存核销比",
            actual_text=f"库存{st.get('gift_closing_stock')} / 核销{st.get('gift_redeemed_cnt')}",
            threshold_text="高库存低核销提醒",
            fact_id=fid,
            summary=f"门店「{sname}」礼品期末库存 {_fmt_int(st.get('gift_closing_stock'), '件')}，但本期仅核销 {_fmt_int(st.get('gift_redeemed_cnt'), '件')}。",
            suggested_action="结合当月生日/金卡邀约推进到店领礼转化，避免礼品积压。",
            impact_score=460.0,
        )

    # 排序并赋确定性 anomaly_id
    sev_order = {"red": 0, "amber": 1, "green": 2}
    anomalies.sort(key=lambda x: (sev_order.get(x["severity"], 9), -float(x.get("_impact") or 0.0), x["target_name"]))
    clean_anomalies: list[dict[str, Any]] = []
    for idx, item in enumerate(anomalies, start=1):
        rec = {k: v for k, v in item.items() if k != "_impact"}
        rec["anomaly_id"] = f"ANM{idx:03d}"
        clean_anomalies.append(rec)

    summary_counts = {
        "red": sum(1 for a in clean_anomalies if a["severity"] == "red"),
        "amber": sum(1 for a in clean_anomalies if a["severity"] == "amber"),
        "green": sum(1 for a in clean_anomalies if a["severity"] == "green"),
        "total": len(clean_anomalies),
    }

    fact_bundle: dict[str, Any] = {
        "schema_version": "r06.fact_bundle.v1",
        "scope": filter_summary,
        "meta": {
            "version_id": meta.get("version_id") or "",
            "title": meta.get("title") or "",
            "region": meta.get("region") or "",
            "target_month": meta.get("target_month") or "",
            "period_start": meta.get("period_start") or "",
            "period_end": meta.get("period_end") or "",
            "rule_name": meta.get("rule_name") or "",
            "rule_hash": meta.get("rule_hash") or "",
            "matched_store_count": meta.get("matched_store_count") or 0,
        },
        "thresholds": {
            "completion_benchmark_mode": benchmark_mode,
            "completion_good_pct": str(good_comp),
            "completion_warn_pct": str(warn_comp),
            "yoy_warn_pct": str(warn_yoy),
            "wecom_warn_pct": str(warn_wecom),
            "task_exec_warn_pct": str(warn_exec),
            "invite_warn_pct": str(warn_invite),
        },
        "anomaly_counts": summary_counts,
        "facts": fb.entries,
        "fact_map": {e["fact_id"]: e for e in fb.entries},
        "key_fact_ids": {
            "sales": f_sales,
            "target": f_target,
            "completion": f_comp,
            "prior_sales": f_prior,
            "yoy": f_yoy,
            "atv": f_atv,
            "upt": f_upt,
            "big_orders": f_big,
            "four_plus": f_four,
            "new_customer": f_new_sales,
            "old_customer": f_old_sales,
            "mall_sales": f_mall,
            "mall_yoy": f_mall_yoy,
            "wecom": f_wecom,
            "task_exec": f_task,
            "invite": f_invite,
            "member_total": f_mem_total,
            "member_buyers": f_mem_buy,
            "member_sales": f_mem_sales,
            "birthday": f_bday,
            "recharge": f_rech,
            "pickup": f_pick,
            "stored_balance": f_bal,
            "points_digestion": f_pts_dig,
            "gift_conversion": f_gift,
        },
        "caliber_notes": [
            *(overview.get("caliber_notes") or [])[:1],
            *(online.get("caliber_notes") or [])[:1],
            *(member_structure.get("caliber_notes") or [])[:1],
            *(member_assets.get("caliber_notes") or [])[:1],
        ],
    }
    return fact_bundle, clean_anomalies
