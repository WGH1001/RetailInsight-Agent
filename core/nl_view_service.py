# -*- coding: utf-8 -*-
"""R07 · AI 自然语言驱动分析视图（NL → ViewPatchSpec）与常用视角持久化服务（零明文 PII、严格防越权）。"""
from __future__ import annotations

from decimal import Decimal
import json
import re
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import or_, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.db_models import AuditLogORM, SavedViewORM
from core.llm_gateway import (
    InnerModelHostForbiddenError,
    LLMGateway,
    LLMGatewayError,
    LLMNotConfiguredError,
    StructuredRepairError,
)
from core.metrics_engine import MetricsEngine
from core.rules_store import RuleProfileConfig, RuleStore
from core.time_utils import format_cn_iso

DashboardPageKey = Literal["overview", "online_sales", "member_structure", "member_assets"]
HighlightOp = Literal["lt", "lte", "gt", "gte", "eq"]
HighlightTone = Literal["warn", "good", "accent"]

PAGE_LABELS: dict[str, str] = {
    "overview": "数据概览",
    "online_sales": "线上销售",
    "member_structure": "会员结构",
    "member_assets": "会员资产",
}

# 各页面单店明细合法排序列名白名单（严格对齐 MetricsEngine 与前端四页表头）
PAGE_NUMERIC_COLUMNS: dict[str, tuple[str, ...]] = {
    "overview": (
        "target_wan",
        "sales_wan",
        "completion_rate_pct",
        "prior_wan",
        "yoy_pct",
        "atv_yuan",
        "atv_yoy_pct",
        "upt",
        "upt_yoy_pct",
        "big_order_cnt",
        "big_order_yoy_pct",
        "four_plus_rate_pct",
        "four_plus_yoy_pct",
    ),
    "online_sales": (
        "total_sales_wan",
        "eeka_mall_qty",
        "eeka_mall_sales_wan",
        "eeka_mall_share_pct",
        "brand_mall_qty",
        "brand_mall_sales_wan",
        "brand_mall_share_pct",
        "new_member_paid_cnt",
        "wecom_added_cum_cnt",
        "wecom_added_period_cnt",
        "wecom_rate_pct",
        "exec_target_cnt",
        "exec_done_cnt",
        "exec_rate_pct",
        "invite_target_cnt",
        "invite_done_cnt",
        "invite_rate_pct",
    ),
    "member_structure": (
        "member_total",
        "tier_black_gold",
        "tier_gold",
        "tier_silver",
        "tier_points",
        "gold_plus_cnt",
        "gold_plus_buy_cnt",
        "gold_plus_repurchase_rate_pct",
        "gold_plus_contrib_wan",
        "birthday_cnt",
        "birthday_buy_cnt",
        "birthday_repurchase_rate_pct",
        "birthday_contrib_wan",
        "seg_6a_cnt",
        "seg_6a_buy_cnt",
        "seg_6a_repurchase_rate_pct",
        "seg_6a_contrib_wan",
    ),
    "member_assets": (
        "recharge_wan",
        "pickup_wan",
        "stored_balance_wan",
        "points_gain_wan",
        "points_used_wan",
        "points_digestion_rate_pct",
        "gift_opening_stock",
        "gift_closing_stock",
        "gift_redeemed_cnt",
        "gift_usage_rate_pct",
        "gift_driven_sales_wan",
    ),
}

PAGE_SORT_COLUMNS: dict[str, tuple[str, ...]] = {
    "overview": ("store_name", "supervisor", "brand", "line", "biz_type", *PAGE_NUMERIC_COLUMNS["overview"]),
    "online_sales": ("store_name", "supervisor", *PAGE_NUMERIC_COLUMNS["online_sales"]),
    "member_structure": ("store_name", "supervisor", *PAGE_NUMERIC_COLUMNS["member_structure"]),
    "member_assets": ("store_name", "supervisor", *PAGE_NUMERIC_COLUMNS["member_assets"]),
}

ALL_VALID_SORT_COLUMNS: frozenset[str] = frozenset(col for cols in PAGE_SORT_COLUMNS.values() for col in cols)
ALL_VALID_NUMERIC_COLUMNS: frozenset[str] = frozenset(col for cols in PAGE_NUMERIC_COLUMNS.values() for col in cols)

COLUMN_LABELS_CN: dict[str, str] = {
    "store_name": "店铺名称",
    "supervisor": "运营负责人",
    "brand": "品牌",
    "line": "管理条线",
    "biz_type": "业态",
    "target_wan": "销售目标",
    "sales_wan": "销售达成",
    "completion_rate_pct": "目标完成率",
    "prior_wan": "同期销售",
    "yoy_pct": "销售同比",
    "atv_yuan": "客单价",
    "upt": "客单件",
    "big_order_cnt": "5千+大单",
    "four_plus_rate_pct": "一单四+占比",
    "total_sales_wan": "总销售",
    "eeka_mall_sales_wan": "EEKA商城业绩",
    "eeka_mall_share_pct": "EEKA商城占比",
    "brand_mall_sales_wan": "品牌商城小程序业绩",
    "brand_mall_share_pct": "品牌商城小程序占比",
    "wecom_rate_pct": "企微添加率",
    "exec_rate_pct": "任务执行率",
    "invite_rate_pct": "邀约维护率",
    "member_total": "会员总人数",
    "tier_black_gold": "黑金卡人数",
    "tier_gold": "金卡人数",
    "gold_plus_repurchase_rate_pct": "金卡+回购率",
    "gold_plus_contrib_wan": "金卡+贡献",
    "birthday_repurchase_rate_pct": "生日顾客回购率",
    "seg_6a_repurchase_rate_pct": "6A顾客回购率",
    "seg_6a_contrib_wan": "6A顾客贡献",
    "recharge_wan": "储值充值金额",
    "pickup_wan": "提货金额",
    "stored_balance_wan": "储值余额",
    "points_gain_wan": "新增积分",
    "points_used_wan": "消化积分",
    "points_digestion_rate_pct": "积分消化率",
    "gift_redeemed_cnt": "礼品核销量",
    "gift_usage_rate_pct": "礼品使用率",
    "gift_driven_sales_wan": "礼品带动业绩",
}

_BRAND_NAME_ALIASES: tuple[tuple[str, str], ...] = (
    ("珂莱蒂尔", "K"),
    ("娜尔思", "N"),
    ("拉珂蒂", "R"),
    ("珂思", "E"),
    ("卡迪黛尔", "C"),
    ("奈蔻", "X"),
    ("M所", "M"),
)


class ViewPatchError(ValueError):
    """自然语言视角解析或校验异常。"""


class SavedViewNotFoundError(LookupError):
    """常用视角不存在。"""


class SavedViewPermissionError(PermissionError):
    """常用视角权限不足或跨用户越权。"""


class ViewHighlightRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=64)
    op: HighlightOp
    value: float
    label: str = Field(default="", max_length=64)
    tone: HighlightTone = "warn"

    @model_validator(mode="after")
    def _validate_field_exists(self) -> "ViewHighlightRule":
        if self.field not in ALL_VALID_NUMERIC_COLUMNS:
            raise ValueError(f"Unsupported highlight field: {self.field}")
        return self


class ViewPatchSpec(BaseModel):
    """受限 Pydantic 自然语言分析视图补丁协议（严禁透传任意 SQL 或非法列名）。"""

    model_config = ConfigDict(extra="forbid")

    target_page: DashboardPageKey | None = None
    reset_filters: bool = False
    line: str | None = Field(default=None, max_length=32)
    supervisor: str | None = Field(default=None, max_length=64)
    brand: str | None = Field(default=None, max_length=16)
    biz_type: str | None = Field(default=None, max_length=32)
    hide_closed_zero: bool | None = None
    keyword: str | None = Field(default=None, max_length=64)
    sort_by: str | None = Field(default=None, max_length=64)
    sort_asc: bool | None = None
    highlight: ViewHighlightRule | None = None
    top_n: int | None = Field(default=None, ge=1, le=200)
    explanation: str = Field(default="", max_length=240)

    @model_validator(mode="after")
    def _validate_columns_for_page(self) -> "ViewPatchSpec":
        if self.sort_by is not None:
            allowed_sort = PAGE_SORT_COLUMNS[self.target_page] if self.target_page else ALL_VALID_SORT_COLUMNS
            if self.sort_by not in allowed_sort:
                raise ValueError(
                    f"Invalid sort_by '{self.sort_by}' for page '{self.target_page or 'any'}'"
                )
        if self.highlight is not None:
            allowed_num = (
                PAGE_NUMERIC_COLUMNS[self.target_page] if self.target_page else ALL_VALID_NUMERIC_COLUMNS
            )
            if self.highlight.field not in allowed_num:
                raise ValueError(
                    f"Invalid highlight field '{self.highlight.field}' for page '{self.target_page or 'any'}'"
                )
        return self


class SavedViewSpec(BaseModel):
    """持久化保存的看板视角配置（复用 SavedViewORM.view_spec_json）。"""

    model_config = ConfigDict(extra="forbid")

    line: str = Field(default="", max_length=32)
    supervisor: str = Field(default="", max_length=64)
    brand: str = Field(default="", max_length=16)
    biz_type: str = Field(default="", max_length=32)
    hide_closed_zero: bool = True
    keyword: str = Field(default="", max_length=64)
    sort_by: str = Field(default="", max_length=64)
    sort_asc: bool = False
    highlight: ViewHighlightRule | None = None
    top_n: int | None = Field(default=None, ge=1, le=200)
    description: str = Field(default="", max_length=240)


def _match_biz_type(raw_text: str, valid_biz_types: Sequence[str]) -> str | None:
    if not raw_text:
        return None
    for bt in valid_biz_types:
        if bt and bt in raw_text:
            return bt
    alias_groups: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
        (("奥特莱斯", "奥莱", "OUTLET"), ("奥特莱斯", "奥莱")),
        (("购物中心", "MALL", "广场"), ("购物中心",)),
        (("百货",), ("百货",)),
        (("其它", "其他"), ("其它", "其他")),
    )
    upper = raw_text.upper()
    for triggers, targets in alias_groups:
        if any(t in upper or t in raw_text for t in triggers):
            for bt in valid_biz_types:
                if any(tgt in bt for tgt in targets):
                    return bt
    return None


def _extract_highlight_rule(
    query: str,
    effective_page: DashboardPageKey,
    rule_cfg: RuleProfileConfig,
) -> ViewHighlightRule | None:
    # 1. 显式数值阈值：如 "高亮完成率低于60%"、"同比小于-15%"、"企微添加率低于50%"
    metric_patterns: list[tuple[tuple[str, ...], str, str]] = [
        (("目标完成率", "完成率"), "completion_rate_pct", "%"),
        (("销售同比", "同比"), "yoy_pct", "%"),
        (("客单价",), "atv_yuan", "元"),
        (("客单件",), "upt", "件"),
        (("一单四",), "four_plus_rate_pct", "%"),
        (("企微添加率", "添加率"), "wecom_rate_pct", "%"),
        (("任务执行率", "执行率"), "exec_rate_pct", "%"),
        (("邀约维护率", "维护率", "邀约率"), "invite_rate_pct", "%"),
        (("金卡回购率", "金卡+回购率"), "gold_plus_repurchase_rate_pct", "%"),
        (("生日回购率",), "birthday_repurchase_rate_pct", "%"),
        (("6A回购率",), "seg_6a_repurchase_rate_pct", "%"),
        (("积分消化率", "消化率"), "points_digestion_rate_pct", "%"),
        (("礼品使用率", "使用率"), "gift_usage_rate_pct", "%"),
        (("EEKA商城占比",), "eeka_mall_share_pct", "%"),
        (("品牌商城占比",), "brand_mall_share_pct", "%"),
        (("储值金额", "储值充值", "充值"), "recharge_wan", "万元"),
        (("储值余额", "余额"), "stored_balance_wan", "万元"),
        (("销售达成", "销售额", "业绩", "达成"), "sales_wan", "万元"),
    ]
    op_map: dict[str, HighlightOp] = {
        "低于": "lt",
        "小于": "lt",
        "不足": "lt",
        "<": "lt",
        "不超过": "lte",
        "<=": "lte",
        "≤": "lte",
        "高于": "gt",
        "大于": "gt",
        "超过": "gt",
        ">": "gt",
        "不低于": "gte",
        "至少": "gte",
        ">=": "gte",
        "≥": "gte",
    }
    valid_nums = set(PAGE_NUMERIC_COLUMNS[effective_page])
    for names, field, unit in metric_patterns:
        if field not in valid_nums:
            continue
        name_pat = "|".join(re.escape(n) for n in names)
        m = re.search(
            rf"(?:{name_pat})\s*(低于|小于|不足|不超过|高于|大于|超过|不低于|至少|<=|>=|≤|≥|<|>)\s*([+\-−]?\d+(?:\.\d+)?)\s*(%|万元|万|元|件)?",
            query,
        )
        if m:
            op_txt, num_txt = m.group(1), m.group(2).replace("−", "-")
            op_code = op_map[op_txt]
            val = float(num_txt)
            tone: HighlightTone = "warn" if op_code in ("lt", "lte") else "good"
            lbl = f"{COLUMN_LABELS_CN.get(field, field)} {op_txt} {num_txt}{unit}"
            return ViewHighlightRule(field=field, op=op_code, value=val, label=lbl, tone=tone)

    # 2. 常见业务语义高亮
    if effective_page == "overview":
        if any(k in query for k in ("同比负增长", "同比下滑", "负增长")):
            return ViewHighlightRule(field="yoy_pct", op="lt", value=0.0, label="同比负增长门店", tone="warn")
        if any(k in query for k in ("红灯", "未达标", "预警门店", "滞后门店")):
            thr = float(rule_cfg.thresholds.completion_warn_pct)
            return ViewHighlightRule(
                field="completion_rate_pct",
                op="lt",
                value=thr,
                label=f"完成率低于预警线 {thr:.0f}%",
                tone="warn",
            )
        if any(k in query for k in ("绿灯", "达标门店", "超额完成", "标杆门店")):
            thr = float(rule_cfg.thresholds.completion_good_pct)
            return ViewHighlightRule(
                field="completion_rate_pct",
                op="gte",
                value=thr,
                label=f"完成率达标 ≥ {thr:.0f}%",
                tone="good",
            )
    elif effective_page == "online_sales":
        if "企微" in query and any(k in query for k in ("预警", "偏低", "高亮")):
            thr = float(rule_cfg.thresholds.wecom_warn_pct)
            return ViewHighlightRule(field="wecom_rate_pct", op="lt", value=thr, label=f"企微添加率 < {thr:.0f}%", tone="warn")
        if any(k in query for k in ("执行率", "朋友圈", "群发")) and any(k in query for k in ("预警", "偏低", "高亮")):
            thr = float(rule_cfg.thresholds.task_exec_warn_pct)
            return ViewHighlightRule(field="exec_rate_pct", op="lt", value=thr, label=f"任务执行率 < {thr:.0f}%", tone="warn")
    return None


def _detect_target_page(query: str, current_page: DashboardPageKey) -> DashboardPageKey | None:
    if any(k in query for k in ("线上销售", "线上", "双商城", "EEKA商城", "品牌商城", "小程序", "企微", "朋友圈", "群发", "邀约维护", "任务执行")):
        return "online_sales"
    if any(k in query for k in ("会员结构", "会员等级", "黑金卡", "金卡+", "银卡", "积分卡", "消费时长", "6A", "6B", "6C", "生日顾客", "生日回购", "金卡回购")):
        return "member_structure"
    if any(k in query for k in ("会员资产", "储值", "充值", "提货", "积分消化", "新增积分", "消化积分", "礼品核销", "礼品库存", "礼品使用")):
        return "member_assets"
    if any(k in query for k in ("数据概览", "概览", "完成率", "销售排名", "客单价", "客单件", "大单", "一单四", "同比负增长")):
        return "overview"
    return None


def _detect_sort(query: str, effective_page: DashboardPageKey) -> tuple[str | None, bool | None]:
    explicit_desc = any(k in query for k in ("降序", "从高到低", "由高到低", "从大到小", "最高", "最好"))
    explicit_asc = any(k in query for k in ("升序", "从低到高", "由低到高", "从小到大", "倒数", "最低", "最差", "最滞后"))
    negative_intent = any(k in query for k in ("负增长", "下滑", "预警", "滞后", "低于", "小于", "不足", "倒数", "最低", "最差"))
    has_rank_cue = any(k in query for k in ("前", "TOP", "Top", "top", "排序", "排名"))

    if explicit_desc:
        sort_asc: bool | None = False
    elif explicit_asc or negative_intent:
        sort_asc = True
    elif has_rank_cue:
        sort_asc = False
    else:
        sort_asc = None

    page_metric_map: dict[str, list[tuple[tuple[str, ...], str]]] = {
        "overview": [
            (("完成率",), "completion_rate_pct"),
            (("销售同比", "同比"), "yoy_pct"),
            (("目标",), "target_wan"),
            (("同期",), "prior_wan"),
            (("客单价",), "atv_yuan"),
            (("客单件",), "upt"),
            (("大单",), "big_order_cnt"),
            (("一单四",), "four_plus_rate_pct"),
            (("销售达成", "销售额", "销售", "达成", "业绩"), "sales_wan"),
        ],
        "online_sales": [
            (("EEKA商城占比",), "eeka_mall_share_pct"),
            (("品牌商城占比", "小程序占比"), "brand_mall_share_pct"),
            (("品牌商城", "小程序"), "brand_mall_sales_wan"),
            (("EEKA商城", "双商城", "商城业绩", "商城"), "eeka_mall_sales_wan"),
            (("企微", "添加率"), "wecom_rate_pct"),
            (("执行率", "朋友圈", "群发"), "exec_rate_pct"),
            (("邀约", "维护率"), "invite_rate_pct"),
            (("总销售", "销售额", "业绩"), "total_sales_wan"),
        ],
        "member_structure": [
            (("金卡回购", "金卡+回购"), "gold_plus_repurchase_rate_pct"),
            (("金卡贡献", "金卡+贡献"), "gold_plus_contrib_wan"),
            (("生日回购",), "birthday_repurchase_rate_pct"),
            (("6A回购",), "seg_6a_repurchase_rate_pct"),
            (("6A贡献",), "seg_6a_contrib_wan"),
            (("黑金卡",), "tier_black_gold"),
            (("金卡",), "tier_gold"),
            (("会员总数", "会员数", "会员"), "member_total"),
        ],
        "member_assets": [
            (("积分消化率", "消化率"), "points_digestion_rate_pct"),
            (("新增积分",), "points_gain_wan"),
            (("消化积分",), "points_used_wan"),
            (("礼品使用率", "使用率"), "gift_usage_rate_pct"),
            (("带动金额", "带动业绩", "带动"), "gift_driven_sales_wan"),
            (("礼品核销", "核销量", "发放"), "gift_redeemed_cnt"),
            (("提货",), "pickup_wan"),
            (("余额",), "stored_balance_wan"),
            (("储值", "充值"), "recharge_wan"),
        ],
    }

    metrics = page_metric_map[effective_page]
    sort_by: str | None = None

    # 1. 优先匹配显式「按<指标> / 根据<指标> / 依据<指标>」子句，防止被前文指标词抢占
    for m_clause in re.finditer(r"(?:按|根据|依据)\s*([^，。；,;]+)", query):
        clause = m_clause.group(1)
        for aliases, col in metrics:
            if any(a in clause for a in aliases):
                sort_by = col
                break
        if sort_by is not None:
            break

    # 2. 未显式写「按<指标>」时，按句中排序/负向线索匹配默认排序列
    if sort_by is None and (sort_asc is not None or any(k in query for k in ("按", "排", "看", "前", "倒数"))):
        for aliases, col in metrics:
            if any(a in query for a in aliases):
                sort_by = col
                break

    if sort_by is not None and sort_asc is None:
        sort_asc = False
    return sort_by, sort_asc


def parse_nl_view_deterministic(
    *,
    query: str,
    current_page: DashboardPageKey,
    filter_options: Mapping[str, Any],
    rule_cfg: RuleProfileConfig,
    all_supervisors_known: Sequence[str] = (),
) -> ViewPatchSpec:
    """无 LLM 密钥 / 降级兜底时的确定性中文自然语言意图解析器（100% 确定性，零幻觉）。"""
    q = (query or "").strip()
    if not q:
        return ViewPatchSpec(explanation="未输入分析指令，保持当前视角。")

    opts = filter_options.get("options") or {}
    valid_lines: list[str] = list(opts.get("lines") or [])
    valid_sups: list[str] = list(opts.get("supervisors") or [])
    valid_biz: list[str] = list(opts.get("biz_types") or [])

    # 1. 恢复默认视角
    if any(k in q for k in ("恢复默认", "重置视图", "重置筛选", "清空筛选", "回到默认", "默认视角")):
        return ViewPatchSpec(
            reset_filters=True,
            hide_closed_zero=True,
            explanation="已恢复默认经营视角（清空全部筛选、排序与行高亮）。",
        )

    target_page = _detect_target_page(q, current_page)
    effective_page: DashboardPageKey = target_page or current_page

    reset_filters = any(k in q for k in ("只看", "仅看", "单独看", "切到", "切换到", "看全区", "全部门店"))

    # 2. 条线提取（严格区分 N组/N条线 与 N品牌）
    line_val: str | None = None
    for ln in valid_lines:
        if ln in ("KR", "XCEM") and re.search(rf"(?<![A-Za-z]){re.escape(ln)}(?![A-Za-z])", q, re.IGNORECASE):
            line_val = ln
            break
    if line_val is None and re.search(r"(?<![A-Za-z])N\s*(?:组|条线)", q, re.IGNORECASE):
        if "N" in valid_lines:
            line_val = "N"

    # 3. 运营负责人提取（先匹配已知负责人全集含全部人员，便于后续防越权校验给出精准中文提示）
    sup_val: str | None = None
    sup_candidates = sorted(set([*valid_sups, *all_supervisors_known]), key=len, reverse=True)
    for sup in sup_candidates:
        if sup and sup in q:
            sup_val = sup
            break
    if sup_val is None:
        m_sup = re.search(r"(?:运营负责人|负责人|督导)\s*[:：]?\s*([\u4e00-\u9fa5]{2,4})", q)
        if m_sup:
            sup_val = m_sup.group(1)

    # 4. 品牌提取（支持简码与中文名，自动按品牌合并规则如 L -> N 归并）
    brand_val: str | None = None
    m_brand = re.search(r"(?<![A-Za-z])([KNRLEXCM])\s*品牌|品牌\s*[:：]?\s*([KNRLEXCM])(?![A-Za-z])", q, re.IGNORECASE)
    if m_brand:
        raw_b = (m_brand.group(1) or m_brand.group(2) or "").upper()
        brand_val = rule_cfg.resolve_brand(raw_b)
    else:
        for alias_cn, code in _BRAND_NAME_ALIASES:
            if alias_cn in q:
                brand_val = rule_cfg.resolve_brand(code)
                break

    # 5. 业态提取
    biz_val = _match_biz_type(q, valid_biz)

    # 6. 撤店显示控制
    hide_closed: bool | None = None
    if any(k in q for k in ("显示撤店", "包含撤店", "含撤店", "显示零业绩")):
        hide_closed = False
    elif any(k in q for k in ("隐藏撤店", "剔除撤店", "不含撤店")):
        hide_closed = True

    # 7. 城市/门店关键词
    kw_val: str | None = None
    m_kw = re.search(r"(?:搜索|包含|门店名含|关键词)\s*[:：\"“]?([\u4e00-\u9fa5A-Za-z0-9]{2,12})", q)
    if m_kw:
        kw_val = m_kw.group(1)
    else:
        for city in ("沈阳", "大连", "长春", "哈尔滨", "吉林", "鞍山", "大庆", "齐齐哈尔", "抚顺", "锦州", "丹东"):
            if city in q:
                kw_val = city
                break

    # 8. 排序与高亮与 Top N
    sort_by, sort_asc = _detect_sort(q, effective_page)
    highlight = _extract_highlight_rule(q, effective_page, rule_cfg)
    if highlight is not None and sort_by is None:
        sort_by = highlight.field
        sort_asc = highlight.op in ("lt", "lte")

    top_n: int | None = None
    m_top = re.search(r"(?:前|Top|TOP|top|倒数)\s*(\d{1,3})\s*(?:家|名|个|条|店)?", q)
    if m_top:
        n = int(m_top.group(1))
        if 1 <= n <= 200:
            top_n = n

    parts: list[str] = []
    if target_page and target_page != current_page:
        parts.append(f"切换至「{PAGE_LABELS[target_page]}」")
    if line_val:
        parts.append(f"条线={line_val}组")
    if sup_val:
        parts.append(f"运营负责人={sup_val}")
    if brand_val:
        parts.append(f"品牌={brand_val}")
    if biz_val:
        parts.append(f"业态={biz_val}")
    if kw_val:
        parts.append(f"门店搜索「{kw_val}」")
    if sort_by:
        parts.append(f"按{COLUMN_LABELS_CN.get(sort_by, sort_by)}{'升序' if sort_asc else '降序'}")
    if highlight:
        parts.append(f"高亮「{highlight.label}」")
    if top_n:
        parts.append(f"聚焦前 {top_n} 家门店")

    explanation = "已按指令应用：" + "，".join(parts) + "。" if parts else "未能识别出明确的筛选或排序条件，请尝试指定运营负责人、品牌、业态或排序指标。"
    return ViewPatchSpec(
        target_page=target_page,
        reset_filters=reset_filters,
        line=line_val,
        supervisor=sup_val,
        brand=brand_val,
        biz_type=biz_val,
        hide_closed_zero=hide_closed,
        keyword=kw_val,
        sort_by=sort_by,
        sort_asc=sort_asc,
        highlight=highlight,
        top_n=top_n,
        explanation=explanation[:240],
    )


def validate_and_clamp_patch(
    *,
    patch: ViewPatchSpec,
    current_page: DashboardPageKey,
    filter_options: Mapping[str, Any],
    rule_cfg: RuleProfileConfig,
    scope_supervisors: Sequence[str] = (),
) -> tuple[ViewPatchSpec, DashboardPageKey, list[str], bool]:
    """对任意来源（LLM 或规则）产出的 ViewPatchSpec 执行严格白名单校准与防越权校验。"""
    warnings: list[str] = []
    scope_blocked = False
    effective_page: DashboardPageKey = patch.target_page or current_page

    opts = filter_options.get("options") or {}
    valid_lines = set(opts.get("lines") or [])
    valid_sups = set(opts.get("supervisors") or [])
    valid_brands = {str(b.get("code") or "") for b in (opts.get("brands") or []) if b.get("code")}
    valid_biz = list(opts.get("biz_types") or [])

    data = patch.model_dump(mode="python")

    # 1. 条线白名单
    if data["line"]:
        raw_ln = str(data["line"]).replace("组", "").replace("条线", "").strip()
        if raw_ln in valid_lines:
            data["line"] = raw_ln
        else:
            warnings.append(f"未找到管理条线「{data['line']}」，已自动忽略该条件。")
            data["line"] = None

    # 2. 运营负责人白名单 + 行级 scope_supervisors 硬防越权
    scope_set = {s.strip() for s in scope_supervisors if s and s.strip()}
    if data["supervisor"]:
        req_sup = str(data["supervisor"]).strip()
        if scope_set and req_sup not in scope_set:
            scope_blocked = True
            allowed_txt = "、".join(sorted(scope_set))
            warnings.append(
                f"当前账号仅授权查看运营负责人「{allowed_txt}」所辖门店，已拦截越权筛选「{req_sup}」。"
            )
            data["supervisor"] = sorted(scope_set)[0] if len(scope_set) == 1 else None
        elif req_sup not in valid_sups:
            warnings.append(f"当前数据版本中未找到运营负责人「{req_sup}」，已自动忽略该条件。")
            data["supervisor"] = None

    # 3. 品牌白名单 + 品牌合并规则（如 L -> N）
    if data["brand"]:
        raw_b = str(data["brand"]).strip().upper()
        merged_b = rule_cfg.resolve_brand(raw_b)
        if merged_b != raw_b and merged_b in valid_brands:
            warnings.append(f"已按当前规则将品牌 {raw_b} 自动归并至 {merged_b} 品牌展示。")
            data["brand"] = merged_b
        elif merged_b in valid_brands:
            data["brand"] = merged_b
        else:
            warnings.append(f"未找到品牌「{data['brand']}」，已自动忽略该条件。")
            data["brand"] = None

    # 4. 业态白名单（支持常用别名对齐真实维度值）
    if data["biz_type"]:
        raw_bt = str(data["biz_type"]).strip()
        matched_bt = _match_biz_type(raw_bt, valid_biz)
        if matched_bt:
            data["biz_type"] = matched_bt
        else:
            warnings.append(f"未找到业态「{raw_bt}」，已自动忽略该条件。")
            data["biz_type"] = None

    # 5. 排序列名按 effective_page 强校验
    if data["sort_by"] and data["sort_by"] not in PAGE_SORT_COLUMNS[effective_page]:
        warnings.append(f"排序列「{data['sort_by']}」不属于「{PAGE_LABELS[effective_page]}」页面，已恢复默认排序。")
        data["sort_by"] = None
        data["sort_asc"] = None

    # 6. 高亮字段按 effective_page 强校验
    if data["highlight"] is not None:
        h_field = data["highlight"]["field"]
        if h_field not in PAGE_NUMERIC_COLUMNS[effective_page]:
            warnings.append(f"高亮指标「{h_field}」不属于「{PAGE_LABELS[effective_page]}」页面，已忽略高亮规则。")
            data["highlight"] = None

    clamped = ViewPatchSpec.model_validate(data)
    return clamped, effective_page, warnings, scope_blocked


def _build_nl_view_llm_messages(
    *,
    query: str,
    current_page: DashboardPageKey,
    filter_options: Mapping[str, Any],
) -> list[dict[str, str]]:
    opts = filter_options.get("options") or {}
    schema_hint = {
        "valid_pages": list(PAGE_LABELS.keys()),
        "current_page": current_page,
        "valid_lines": opts.get("lines") or [],
        "valid_supervisors": opts.get("supervisors") or [],
        "valid_brands": [b.get("code") for b in (opts.get("brands") or [])],
        "valid_biz_types": opts.get("biz_types") or [],
        "page_sort_columns": PAGE_SORT_COLUMNS,
        "page_numeric_columns_for_highlight": PAGE_NUMERIC_COLUMNS,
        "highlight_ops": ["lt", "lte", "gt", "gte", "eq"],
        "highlight_tones": ["warn", "good", "accent"],
    }
    sys_prompt = (
        "你是零售经营看板的自然语言视图配置助手。你的唯一任务是将用户的中文分析需求转换为受限 JSON 补丁 ViewPatchSpec。\n"
        "【严守红线】：\n"
        "1. 严禁输出任何 SQL、代码或未列在候选清单中的字段名；严禁估算或捏造经营数字；\n"
        "2. 仅输出合法 JSON 对象，字段严格限定为：\n"
        "   target_page(overview|online_sales|member_structure|member_assets|null), reset_filters(bool),\n"
        "   line(string|null), supervisor(string|null), brand(string|null), biz_type(string|null),\n"
        "   hide_closed_zero(bool|null), keyword(string|null), sort_by(string|null), sort_asc(bool|null),\n"
        "   highlight({field, op, value, label, tone}|null), top_n(int|null), explanation(中文简短解释)；\n"
        "3. 注意页面标识统一为 online_sales（不是 online）；品牌 L 默认并入 N；称谓统一使用「运营负责人」；\n"
        "4. 若用户说“只看XX”“切到XX”，请设 reset_filters=true 避免与旧筛选冲突。\n"
        f"当前看板合法枚举字典：{json.dumps(schema_hint, ensure_ascii=False)}"
    )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": f"用户自然语言分析指令：{query}"},
    ]


class NLViewService:
    """R07 · 自然语言视图补丁解析 + 常用视角 CRUD 服务。"""

    def __init__(
        self,
        *,
        engine: Engine,
        metrics_engine: MetricsEngine,
        rule_store: RuleStore,
        llm_gateway: LLMGateway,
    ) -> None:
        self.engine = engine
        self.metrics_engine = metrics_engine
        self.rule_store = rule_store
        self.llm_gateway = llm_gateway

    def parse_view_patch(
        self,
        *,
        query: str,
        current_page: DashboardPageKey = "overview",
        version_id: str | None = None,
        force_deterministic: bool = False,
        scope_supervisors: Sequence[str] = (),
        actor_username: str = "system",
        actor_role: str = "VIEWER",
    ) -> dict[str, Any]:
        clean_query = (query or "").strip()
        if not clean_query:
            raise ViewPatchError("请输入自然语言分析指令。")

        # 获取当前用户权限范围内的合法筛选候选（仅枚举，零明细/零 PII）
        filter_options = self.metrics_engine.get_filter_options(
            version_id=version_id,
            scope_supervisors=tuple(scope_supervisors),
        )
        # 仅用于在确定性解析时识别受限用户是否提及了其他运营负责人，以便精准给出防越权提示（绝不对外透传名单）
        all_sups_internal: list[str] = []
        if scope_supervisors:
            full_opts = self.metrics_engine.get_filter_options(version_id=version_id, scope_supervisors=())
            all_sups_internal = list((full_opts.get("options") or {}).get("supervisors") or [])

        _rid, _rname, rule_cfg = self.rule_store.get_active_profile()

        parse_mode = "deterministic"
        fallback_reason = ""
        model_name = "deterministic-nl-v1"
        prompt_tokens = 0
        completion_tokens = 0
        cost_rmb = Decimal("0.0000")
        raw_patch: ViewPatchSpec | None = None

        if force_deterministic:
            raw_patch = parse_nl_view_deterministic(
                query=clean_query,
                current_page=current_page,
                filter_options=filter_options,
                rule_cfg=rule_cfg,
                all_supervisors_known=all_sups_internal,
            )
            parse_mode = "deterministic"
        else:
            messages = _build_nl_view_llm_messages(
                query=clean_query,
                current_page=current_page,
                filter_options=filter_options,
            )
            try:
                raw_patch, llm_resp = self.llm_gateway.chat_structured_with_repair(
                    messages,
                    ViewPatchSpec,
                    temperature=0.05,
                    max_tokens=2048,
                    max_retries=2,
                )
                parse_mode = "llm"
                model_name = llm_resp.model_name
                prompt_tokens = llm_resp.prompt_tokens
                completion_tokens = llm_resp.completion_tokens
                cost_rmb = llm_resp.cost_rmb
            except LLMNotConfiguredError:
                parse_mode = "deterministic_fallback"
                fallback_reason = "未配置大模型密钥，已自动切换为确定性中文指令解析。"
                raw_patch = parse_nl_view_deterministic(
                    query=clean_query,
                    current_page=current_page,
                    filter_options=filter_options,
                    rule_cfg=rule_cfg,
                    all_supervisors_known=all_sups_internal,
                )
            except InnerModelHostForbiddenError:
                parse_mode = "deterministic_fallback"
                fallback_reason = "仅内网模型策略已拦截外部端点，已自动降级为确定性中文指令解析。"
                raw_patch = parse_nl_view_deterministic(
                    query=clean_query,
                    current_page=current_page,
                    filter_options=filter_options,
                    rule_cfg=rule_cfg,
                    all_supervisors_known=all_sups_internal,
                )
            except (StructuredRepairError, LLMGatewayError) as exc:
                parse_mode = "deterministic_fallback"
                fallback_reason = f"大模型解析暂不可用（{str(exc)[:80]}），已自动降级为确定性中文指令解析。"
                raw_patch = parse_nl_view_deterministic(
                    query=clean_query,
                    current_page=current_page,
                    filter_options=filter_options,
                    rule_cfg=rule_cfg,
                    all_supervisors_known=all_sups_internal,
                )

        assert raw_patch is not None
        clamped, effective_page, warnings, scope_blocked = validate_and_clamp_patch(
            patch=raw_patch,
            current_page=current_page,
            filter_options=filter_options,
            rule_cfg=rule_cfg,
            scope_supervisors=scope_supervisors,
        )

        # 写入操作与费用审计日志（仅记录脱敏摘要与补丁，绝不记录密钥或 PII）
        with Session(self.engine) as session:
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="NL_VIEW_PATCH",
                    target_type="dashboard_view",
                    target_id=effective_page,
                    detail_json=json.dumps(
                        {
                            "parse_mode": parse_mode,
                            "model_name": model_name,
                            "effective_page": effective_page,
                            "scope_blocked": scope_blocked,
                            "warning_count": len(warnings),
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                        },
                        ensure_ascii=False,
                    ),
                    cost_rmb=cost_rmb,
                )
            )
            session.commit()

        return {
            "effective_page": effective_page,
            "patch": clamped.model_dump(mode="json"),
            "explanation": clamped.explanation,
            "warnings": warnings,
            "scope_blocked": scope_blocked,
            "parse_mode": parse_mode,
            "fallback_reason": fallback_reason,
            "model_name": model_name,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_rmb": str(cost_rmb),
        }

    # ------------------------------------------------------------------
    # 常用视角持久化（复用 SavedViewORM，零表结构变更）
    # ------------------------------------------------------------------
    def _validate_saved_spec_for_page(
        self,
        page_key: DashboardPageKey,
        spec: SavedViewSpec,
        *,
        scope_supervisors: Sequence[str] = (),
        allowed_extra_sort_cols: Sequence[str] = (),
    ) -> None:
        allowed_sort = set(PAGE_SORT_COLUMNS[page_key]) | {str(c).strip() for c in allowed_extra_sort_cols if c}
        if spec.sort_by and spec.sort_by not in allowed_sort:
            raise ViewPatchError(f"排序列「{spec.sort_by}」不适用于「{PAGE_LABELS[page_key]}」页面。")
        if spec.highlight and spec.highlight.field not in PAGE_NUMERIC_COLUMNS[page_key]:
            raise ViewPatchError(f"高亮指标「{spec.highlight.field}」不适用于「{PAGE_LABELS[page_key]}」页面。")
        scope_set = {s.strip() for s in scope_supervisors if s and s.strip()}
        req_sup = (spec.supervisor or "").strip()
        if scope_set and req_sup and req_sup not in scope_set:
            allowed_txt = "、".join(sorted(scope_set))
            raise SavedViewPermissionError(
                f"当前账号仅授权查看运营负责人「{allowed_txt}」所辖门店，无法保存或修改指向「{req_sup}」的视角。"
            )

    def list_saved_views(
        self,
        *,
        actor_username: str,
        actor_role: str,
        page_key: DashboardPageKey | None = None,
    ) -> list[dict[str, Any]]:
        with Session(self.engine) as session:
            stmt = (
                select(SavedViewORM)
                .where(or_(SavedViewORM.owner_username == actor_username, SavedViewORM.is_shared.is_(True)))
                .order_by(SavedViewORM.is_shared.desc(), SavedViewORM.id.desc())
            )
            if page_key:
                stmt = stmt.where(SavedViewORM.page_key == page_key)
            rows = session.execute(stmt).scalars().all()
            return [self._view_to_dict(r, actor_username=actor_username, actor_role=actor_role) for r in rows]

    def create_saved_view(
        self,
        *,
        name: str,
        page_key: DashboardPageKey,
        view_spec: SavedViewSpec,
        is_shared: bool,
        actor_username: str,
        actor_role: str,
        scope_supervisors: Sequence[str] = (),
        allowed_extra_sort_cols: Sequence[str] = (),
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ViewPatchError("视角名称不能为空。")
        if is_shared and actor_role not in ("ADMIN", "ANALYST"):
            raise SavedViewPermissionError("仅管理员或分析师可发布全员共享视角。")
        self._validate_saved_spec_for_page(
            page_key,
            view_spec,
            scope_supervisors=scope_supervisors,
            allowed_extra_sort_cols=allowed_extra_sort_cols,
        )

        with Session(self.engine) as session:
            row = SavedViewORM(
                name=clean_name[:96],
                page_key=page_key,
                owner_username=actor_username,
                is_shared=bool(is_shared),
                view_spec_json=json.dumps(view_spec.model_dump(mode="json"), ensure_ascii=False),
            )
            session.add(row)
            session.flush()
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="SAVED_VIEW_CREATED",
                    target_type="saved_view",
                    target_id=str(row.id),
                    detail_json=json.dumps(
                        {"name": row.name, "page_key": row.page_key, "is_shared": bool(row.is_shared)},
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()
            session.refresh(row)
            return self._view_to_dict(row, actor_username=actor_username, actor_role=actor_role)

    def update_saved_view(
        self,
        view_id: int,
        *,
        name: str | None = None,
        view_spec: SavedViewSpec | None = None,
        is_shared: bool | None = None,
        actor_username: str,
        actor_role: str,
        scope_supervisors: Sequence[str] = (),
        allowed_extra_sort_cols: Sequence[str] = (),
    ) -> dict[str, Any]:
        with Session(self.engine) as session:
            row = session.execute(select(SavedViewORM).where(SavedViewORM.id == view_id)).scalar_one_or_none()
            if row is None:
                raise SavedViewNotFoundError(f"常用视角不存在：{view_id}")
            is_owner = row.owner_username == actor_username
            if not is_owner and not (actor_role == "ADMIN" and row.is_shared):
                raise SavedViewPermissionError("无权修改他人创建的常用视角。")
            if is_shared is not None and bool(is_shared) != bool(row.is_shared):
                if actor_role not in ("ADMIN", "ANALYST"):
                    raise SavedViewPermissionError("仅管理员或分析师可调整视角的共享状态。")
                row.is_shared = bool(is_shared)
            if name is not None:
                clean_name = name.strip()
                if not clean_name:
                    raise ViewPatchError("视角名称不能为空。")
                row.name = clean_name[:96]
            if view_spec is not None:
                self._validate_saved_spec_for_page(
                    row.page_key,  # type: ignore[arg-type]
                    view_spec,
                    scope_supervisors=scope_supervisors,
                    allowed_extra_sort_cols=allowed_extra_sort_cols,
                )
                row.view_spec_json = json.dumps(view_spec.model_dump(mode="json"), ensure_ascii=False)
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="SAVED_VIEW_UPDATED",
                    target_type="saved_view",
                    target_id=str(row.id),
                    detail_json=json.dumps(
                        {"name": row.name, "page_key": row.page_key, "is_shared": bool(row.is_shared)},
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()
            session.refresh(row)
            return self._view_to_dict(row, actor_username=actor_username, actor_role=actor_role)

    def delete_saved_view(
        self,
        view_id: int,
        *,
        actor_username: str,
        actor_role: str,
    ) -> dict[str, Any]:
        with Session(self.engine) as session:
            row = session.execute(select(SavedViewORM).where(SavedViewORM.id == view_id)).scalar_one_or_none()
            if row is None:
                raise SavedViewNotFoundError(f"常用视角不存在：{view_id}")
            is_owner = row.owner_username == actor_username
            if not is_owner and not (actor_role == "ADMIN" and row.is_shared):
                raise SavedViewPermissionError("无权删除他人创建的常用视角。")
            del_name = row.name
            del_page = row.page_key
            session.delete(row)
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="SAVED_VIEW_DELETED",
                    target_type="saved_view",
                    target_id=str(view_id),
                    detail_json=json.dumps({"name": del_name, "page_key": del_page}, ensure_ascii=False),
                )
            )
            session.commit()
            return {"deleted": True, "view_id": view_id}

    def _view_to_dict(
        self,
        row: SavedViewORM,
        *,
        actor_username: str,
        actor_role: str,
    ) -> dict[str, Any]:
        raw_spec = json.loads(row.view_spec_json or "{}")
        spec = SavedViewSpec.model_validate(raw_spec)
        is_owner = row.owner_username == actor_username
        can_manage = is_owner or (actor_role == "ADMIN" and bool(row.is_shared))
        return {
            "id": row.id,
            "name": row.name,
            "page_key": row.page_key,
            "page_label": PAGE_LABELS.get(row.page_key, row.page_key),
            "owner_username": row.owner_username,
            "is_shared": bool(row.is_shared),
            "is_owner": is_owner,
            "can_edit": can_manage,
            "can_delete": can_manage,
            "view_spec": spec.model_dump(mode="json"),
            "created_at": format_cn_iso(row.created_at),
        }
