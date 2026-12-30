# -*- coding: utf-8 -*-
"""R03 · 确定性四页经营指标核算引擎（100% Decimal 精算、汇总后再算比率、分母为 0 返回 None）。"""
from __future__ import annotations

import calendar
from collections import OrderedDict, defaultdict
import copy
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import threading
from typing import Any, Sequence

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.db_models import (
    DatasetFileORM,
    DatasetVersionORM,
    DimStoreORM,
    FactMemberSegmentORM,
    FactStoreDailySalesORM,
    FactStoreMonthlyORM,
)
from core.etl_pipeline import CARD_TIERS, DURATION_KEYS, RetailEtlPipeline
from core.parsers.models import WAN_TO_YUAN
from core.report_catalog import EXPECTED_REPORT_COUNT
from core.rules_store import DEFAULT_CORE_INVITE_TASKS, RuleProfileConfig, RuleStore
from core.settings import AppSettings

ZERO = Decimal("0")
HUNDRED = Decimal("100")
Q2 = Decimal("0.01")
Q6 = Decimal("0.000001")

DURATION_LABELS: dict[str, str] = {
    "6A": "6A (90天内)",
    "6B": "6B (91–180天)",
    "6C": "6C (181–400天)",
    "invalid_400plus": "无效 (400天以上)",
}

LINE_ORDER = ("KR", "N", "XCEM", "其它")
BIZ_TYPE_ORDER = ("购物中心", "百货", "奥特莱斯", "其它")


class MetricsError(RuntimeError):
    """指标引擎通用错误。"""


class MetricsNotFoundError(MetricsError):
    """目标版本或门店不存在（或不在权限范围内）。"""


@dataclass(frozen=True)
class DashboardFilter:
    version_id: str | None = None
    line: str | None = None
    supervisor: str | None = None
    brand: str | None = None
    biz_type: str | None = None
    hide_closed_zero: bool = True
    keyword: str = ""
    sort_by: str | None = None
    sort_asc: bool = False
    scope_supervisors: tuple[str, ...] = ()
    rule_override: RuleProfileConfig | None = None


@dataclass
class _ResolvedStore:
    store_name: str
    store_code: str
    supervisor: str
    line: str
    brand: str
    biz_type: str
    store_level: str
    combo_type: str
    is_closed: bool
    # Monthly facts (Decimal yuan / int)
    target_yuan: Decimal
    sales_yuan: Decimal
    prior_2101_yuan: Decimal
    prior_4204_yuan: Decimal
    orders_cnt: int
    prior_orders_cnt: int
    units_cnt: int
    prior_units_cnt: int
    big_order_cnt: int
    prior_big_order_cnt: int
    four_plus_order_cnt: int
    prior_four_plus_order_cnt: int
    new_cust_sales_yuan: Decimal
    prior_new_cust_sales_yuan: Decimal
    old_cust_sales_yuan: Decimal
    prior_old_cust_sales_yuan: Decimal
    eeka_mall_sales_yuan: Decimal
    eeka_mall_qty: int
    brand_mall_sales_yuan: Decimal
    brand_mall_qty: int
    prior_mall_sales_yuan: Decimal
    new_member_paid_cnt: int
    wecom_added_cum_cnt: int
    wecom_added_period_cnt: int
    ec_moment_target_cnt: int
    ec_moment_done_cnt: int
    ec_chat_target_cnt: int
    ec_chat_done_cnt: int
    ec_invite_target_cnt: int
    ec_invite_done_cnt: int
    recharge_principal_yuan: Decimal
    recharge_prior_yuan: Decimal
    pickup_pos_yuan: Decimal
    pickup_cs_yuan: Decimal
    stored_balance_yuan: Decimal
    points_gain: int
    points_used: int
    points_total_deduct: int
    gift_opening_stock: int
    gift_closing_stock: int
    gift_redeemed_cnt: int
    gift_order_cnt: int
    gift_driven_sales_yuan: Decimal


def _d(val: Any) -> Decimal:
    if val is None or val == "":
        return ZERO
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Q2, rounding=ROUND_HALF_UP)


def _q2_float(val: Decimal) -> float:
    return float(_q2(val))


def _q2_str(val: Decimal) -> str:
    return str(_q2(val))


def _wan(yuan: Decimal) -> float:
    return float(_q2(yuan / WAN_TO_YUAN))


def _wan_exact_str(yuan: Decimal) -> str:
    return str((yuan / WAN_TO_YUAN).quantize(Q6, rounding=ROUND_HALF_UP))


def _pts_wan(points: int) -> float:
    return float(_q2(Decimal(points) / WAN_TO_YUAN))


def _pct(num: Decimal | int, den: Decimal | int) -> float | None:
    d_den = Decimal(den)
    if d_den == ZERO:
        return None
    return float(_q2(Decimal(num) / d_den * HUNDRED))


def _yoy_pct(cur: Decimal | int | None, prior: Decimal | int | None) -> float | None:
    if cur is None or prior is None:
        return None
    d_pri = Decimal(prior)
    if d_pri <= ZERO:
        return None
    return float(_q2((Decimal(cur) - d_pri) / d_pri * HUNDRED))


def _ratio_2(num: Decimal | int, den: Decimal | int) -> float | None:
    d_den = Decimal(den)
    if d_den == ZERO:
        return None
    return float(_q2(Decimal(num) / d_den))


def _compute_time_pace(period_end: str | None) -> tuple[int | None, int | None, float | None]:
    """根据快照截止日期用 Decimal 确定性计算当月序时时间进度（已过天数 ÷ 当月自然总天数 × 100）。"""
    clean = (period_end or "").strip()[:10]
    if len(clean) != 10:
        return None, None, None
    try:
        dt = date.fromisoformat(clean)
    except ValueError:
        return None, None, None
    total_days = calendar.monthrange(dt.year, dt.month)[1]
    elapsed_days = max(1, min(dt.day, total_days))
    pace_pct = float(_q2(Decimal(elapsed_days) / Decimal(total_days) * HUNDRED))
    return elapsed_days, total_days, pace_pct


def _pace_gap_pp(rate_pct: float | None, time_pace_pct: float | None) -> float | None:
    if rate_pct is None or time_pace_pct is None:
        return None
    return float(_q2(Decimal(str(rate_pct)) - Decimal(str(time_pace_pct))))


def _is_adjacent_prev_month(prev_ym: str | None, cur_ym: str | None) -> bool:
    """严格校验 prev_ym 是否为 cur_ym 的相邻上一自然月（正确处理 YYYY-01 对比 (YYYY-1)-12 跨年）。"""
    if not prev_ym or not cur_ym or len(prev_ym) != 7 or len(cur_ym) != 7:
        return False
    if prev_ym[4] != "-" or cur_ym[4] != "-":
        return False
    try:
        py, pm = int(prev_ym[:4]), int(prev_ym[5:7])
        cy, cm = int(cur_ym[:4]), int(cur_ym[5:7])
    except ValueError:
        return False
    if not (1 <= pm <= 12 and 1 <= cm <= 12):
        return False
    return (cy * 12 + cm) - (py * 12 + pm) == 1


def _sort_rows(rows: list[dict[str, Any]], sort_by: str | None, sort_asc: bool, default_key: str) -> list[dict[str, Any]]:
    key = sort_by or default_key
    asc = sort_asc if sort_by else False

    def _sort_tuple(item: dict[str, Any]) -> tuple[int, Any]:
        val = item.get(key)
        if val is None:
            return (1, "")
        if isinstance(val, str):
            return (0, val)
        return (0, val)

    # None 始终排在末尾
    non_null = [r for r in rows if r.get(key) is not None]
    nulls = [r for r in rows if r.get(key) is None]
    non_null.sort(key=lambda r: _sort_tuple(r)[1], reverse=not asc)
    return non_null + nulls


class MetricsEngine:
    """零售经营四页确定性指标核算引擎（全量聚合现算比率、零浮点漂移）。"""

    def __init__(
        self,
        *,
        engine: Engine,
        settings: AppSettings,
        rule_store: RuleStore | None = None,
        etl_pipeline: RetailEtlPipeline | None = None,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.rule_store = rule_store or RuleStore(engine=engine)
        self.etl = etl_pipeline or RetailEtlPipeline(engine=engine, settings=settings)
        self._cache_maxsize = 64
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()

    # ------------------------------------------------------------------
    # R10.7 · 线程安全有界 LRU 查询缓存（防陈旧签名 + deepcopy 防调用方原地篡改）
    # ------------------------------------------------------------------
    @staticmethod
    def _version_sig(ver: DatasetVersionORM) -> tuple[str, str, str, str, str]:
        recon_digest = hashlib.sha256((ver.reconciliation_json or "").encode("utf-8")).hexdigest()[:16]
        return (
            ver.version_id,
            recon_digest,
            str(ver.target_month or ""),
            str(ver.period_start or ""),
            str(ver.period_end or ""),
        )

    @staticmethod
    def _filter_sig(flt: DashboardFilter) -> tuple[Any, ...]:
        return (
            (flt.line or "").strip(),
            (flt.supervisor or "").strip(),
            (flt.brand or "").strip().upper(),
            (flt.biz_type or "").strip(),
            bool(flt.hide_closed_zero),
            (flt.keyword or "").strip(),
            (flt.sort_by or "").strip(),
            bool(flt.sort_asc),
        )

    @staticmethod
    def _scope_sig(flt: DashboardFilter) -> tuple[str, ...]:
        return tuple(sorted({s.strip() for s in flt.scope_supervisors if s and s.strip()}))

    def _cache_get(self, key: tuple[Any, ...]) -> dict[str, Any] | None:
        with self._cache_lock:
            val = self._cache.get(key)
            if val is None:
                return None
            self._cache.move_to_end(key)
            return copy.deepcopy(val)

    def _cache_set(self, key: tuple[Any, ...], val: dict[str, Any]) -> None:
        snap = copy.deepcopy(val)
        with self._cache_lock:
            self._cache[key] = snap
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_maxsize:
                self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def _resolve_rule_for_filter(
        self, flt: DashboardFilter
    ) -> tuple[int, str, RuleProfileConfig, RuleProfileConfig | None]:
        persisted_rule: RuleProfileConfig | None = None
        if flt.rule_override is not None:
            rule_id, rule_name, rule = 0, "试算预览规则", flt.rule_override
            if any(s and s.strip() for s in flt.scope_supervisors):
                _, _, persisted_rule = self.rule_store.get_active_profile()
        else:
            rule_id, rule_name, rule = self.rule_store.get_active_profile()
        return rule_id, rule_name, rule, persisted_rule

    @staticmethod
    def _resolve_and_filter_stores(
        dims: Sequence[DimStoreORM],
        monthlies: Sequence[FactStoreMonthlyORM],
        *,
        rule: RuleProfileConfig,
        persisted_rule: RuleProfileConfig | None,
        flt: DashboardFilter,
    ) -> tuple[list[_ResolvedStore], list[_ResolvedStore], list[_ResolvedStore], bool]:
        """共享确定性门店解析、规则覆写、行级隔离与维度过滤（单页、YTD 与多月趋势统一口径）。"""
        monthly_map = {m.store_name: m for m in monthlies}
        scope_set = {s.strip() for s in flt.scope_supervisors if s and s.strip()}

        scoped_stores: list[_ResolvedStore] = []
        for d in dims:
            m = monthly_map.get(d.store_name)
            ov = rule.store_overrides.get(d.store_name)
            sup = (ov.supervisor if ov and ov.supervisor is not None else d.supervisor) or "未分配"
            if scope_set:
                if persisted_rule is not None:
                    base_ov = persisted_rule.store_overrides.get(d.store_name)
                    auth_sup = (
                        base_ov.supervisor if base_ov and base_ov.supervisor is not None else d.supervisor
                    ) or "未分配"
                else:
                    auth_sup = sup
                if auth_sup not in scope_set:
                    continue
            raw_brand = ov.brand_code if ov and ov.brand_code is not None else d.brand_code
            brand = rule.resolve_brand(raw_brand)
            is_closed = ov.is_closed if ov and ov.is_closed is not None else bool(d.is_closed)
            if ov and ov.line_name is not None:
                line = ov.line_name.strip() or "其它"
            elif d.line_name:
                line = d.line_name
            elif not is_closed and brand in rule.line_brand_map:
                line = rule.line_brand_map[brand]
            else:
                line = "其它"
            biz_type = (ov.biz_type if ov and ov.biz_type is not None else d.biz_type) or "其它"

            scoped_stores.append(
                _ResolvedStore(
                    store_name=d.store_name,
                    store_code=d.store_code,
                    supervisor=sup,
                    line=line,
                    brand=brand,
                    biz_type=biz_type,
                    store_level=d.store_level,
                    combo_type=d.combo_type,
                    is_closed=is_closed,
                    target_yuan=_d(m.target_yuan) if m else ZERO,
                    sales_yuan=_d(m.sales_yuan) if m else ZERO,
                    prior_2101_yuan=_d(m.prior_2101_yuan) if m else ZERO,
                    prior_4204_yuan=_d(m.prior_4204_yuan) if m else ZERO,
                    orders_cnt=int(m.orders_cnt or 0) if m else 0,
                    prior_orders_cnt=int(m.prior_orders_cnt or 0) if m else 0,
                    units_cnt=int(m.units_cnt or 0) if m else 0,
                    prior_units_cnt=int(m.prior_units_cnt or 0) if m else 0,
                    big_order_cnt=int(m.big_order_cnt or 0) if m else 0,
                    prior_big_order_cnt=int(m.prior_big_order_cnt or 0) if m else 0,
                    four_plus_order_cnt=int(m.four_plus_order_cnt or 0) if m else 0,
                    prior_four_plus_order_cnt=int(m.prior_four_plus_order_cnt or 0) if m else 0,
                    new_cust_sales_yuan=_d(m.new_cust_sales_yuan) if m else ZERO,
                    prior_new_cust_sales_yuan=_d(m.prior_new_cust_sales_yuan) if m else ZERO,
                    old_cust_sales_yuan=_d(m.old_cust_sales_yuan) if m else ZERO,
                    prior_old_cust_sales_yuan=_d(m.prior_old_cust_sales_yuan) if m else ZERO,
                    eeka_mall_sales_yuan=_d(m.eeka_mall_sales_yuan) if m else ZERO,
                    eeka_mall_qty=int(m.eeka_mall_qty or 0) if m else 0,
                    brand_mall_sales_yuan=_d(m.brand_mall_sales_yuan) if m else ZERO,
                    brand_mall_qty=int(m.brand_mall_qty or 0) if m else 0,
                    prior_mall_sales_yuan=_d(m.prior_mall_sales_yuan) if m else ZERO,
                    new_member_paid_cnt=int(m.new_member_paid_cnt or 0) if m else 0,
                    wecom_added_cum_cnt=int(m.wecom_added_cum_cnt or 0) if m else 0,
                    wecom_added_period_cnt=int(m.wecom_added_period_cnt or 0) if m else 0,
                    ec_moment_target_cnt=int(m.ec_moment_target_cnt or 0) if m else 0,
                    ec_moment_done_cnt=int(m.ec_moment_done_cnt or 0) if m else 0,
                    ec_chat_target_cnt=int(m.ec_chat_target_cnt or 0) if m else 0,
                    ec_chat_done_cnt=int(m.ec_chat_done_cnt or 0) if m else 0,
                    ec_invite_target_cnt=int(m.ec_invite_target_cnt or 0) if m else 0,
                    ec_invite_done_cnt=int(m.ec_invite_done_cnt or 0) if m else 0,
                    recharge_principal_yuan=_d(m.recharge_principal_yuan) if m else ZERO,
                    recharge_prior_yuan=_d(m.recharge_prior_yuan) if m else ZERO,
                    pickup_pos_yuan=_d(m.pickup_pos_yuan) if m else ZERO,
                    pickup_cs_yuan=_d(m.pickup_cs_yuan) if m else ZERO,
                    stored_balance_yuan=_d(m.stored_balance_yuan) if m else ZERO,
                    points_gain=int(m.points_gain or 0) if m else 0,
                    points_used=int(m.points_used or 0) if m else 0,
                    points_total_deduct=int(m.points_total_deduct or 0) if m else 0,
                    gift_opening_stock=int(m.gift_opening_stock or 0) if m else 0,
                    gift_closing_stock=int(m.gift_closing_stock or 0) if m else 0,
                    gift_redeemed_cnt=int(m.gift_redeemed_cnt or 0) if m else 0,
                    gift_order_cnt=int(m.gift_order_cnt or 0) if m else 0,
                    gift_driven_sales_yuan=_d(m.gift_driven_sales_yuan) if m else ZERO,
                )
            )

        f_line = (flt.line or "").strip()
        f_sup = (flt.supervisor or "").strip()
        f_brand = (flt.brand or "").strip().upper()
        f_biz = (flt.biz_type or "").strip()

        filtered = [
            s
            for s in scoped_stores
            if (not f_line or s.line == f_line)
            and (not f_sup or s.supervisor == f_sup)
            and (not f_brand or s.brand == f_brand)
            and (not f_biz or s.biz_type == f_biz)
        ]

        kw = (flt.keyword or "").strip().lower()
        table_stores = [
            s
            for s in filtered
            if not (flt.hide_closed_zero and s.is_closed and s.sales_yuan == ZERO and s.target_yuan == ZERO)
            and (not kw or kw in s.store_name.lower() or kw in s.supervisor.lower())
        ]
        is_full_region = not f_line and not f_sup and not f_brand and not f_biz and not scope_set
        return scoped_stores, filtered, table_stores, is_full_region

    # ------------------------------------------------------------------
    # 内部上下文加载（版本解析 + 规则应用 + 行级运营负责人隔离 + 切片筛选）
    # ------------------------------------------------------------------
    def _resolve_version(self, version_id: str | None) -> DatasetVersionORM:
        with Session(self.engine) as session:
            if version_id:
                ver = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
            else:
                ver = session.execute(
                    select(DatasetVersionORM)
                    .where(DatasetVersionORM.is_active.is_(True), DatasetVersionORM.status == "ready")
                    .order_by(DatasetVersionORM.created_at.desc())
                ).scalars().first()
                if ver is None:
                    ver = session.execute(
                        select(DatasetVersionORM)
                        .where(DatasetVersionORM.status == "ready")
                        .order_by(DatasetVersionORM.created_at.desc())
                    ).scalars().first()
            if ver is None:
                raise MetricsNotFoundError(
                    f"Dataset version not found: {version_id}" if version_id else "No ready dataset version available"
                )
            session.expunge(ver)
            return ver

    def _load_context(
        self,
        flt: DashboardFilter,
        *,
        load_daily: bool = False,
        load_segments: bool = False,
    ) -> dict[str, Any]:
        ver = self._resolve_version(flt.version_id)
        if not self.etl.is_materialized(ver.version_id):
            self.etl.materialize_version(ver.version_id)
            ver = self._resolve_version(ver.version_id)

        rule_id, rule_name, rule, persisted_rule = self._resolve_rule_for_filter(flt)

        with Session(self.engine) as session:
            dims = session.execute(
                select(DimStoreORM).where(DimStoreORM.version_id == ver.version_id)
            ).scalars().all()
            monthlies = session.execute(
                select(FactStoreMonthlyORM).where(FactStoreMonthlyORM.version_id == ver.version_id)
            ).scalars().all()
            daily_rows = (
                session.execute(
                    select(FactStoreDailySalesORM).where(FactStoreDailySalesORM.version_id == ver.version_id)
                ).scalars().all()
                if load_daily
                else []
            )
            seg_rows = (
                session.execute(
                    select(FactMemberSegmentORM).where(FactMemberSegmentORM.version_id == ver.version_id)
                ).scalars().all()
                if load_segments
                else []
            )

        scoped_stores, filtered, table_stores, is_full_region = self._resolve_and_filter_stores(
            dims,
            monthlies,
            rule=rule,
            persisted_rule=persisted_rule,
            flt=flt,
        )

        f_line = (flt.line or "").strip()
        f_sup = (flt.supervisor or "").strip()
        f_brand = (flt.brand or "").strip().upper()
        f_biz = (flt.biz_type or "").strip()

        recon = json.loads(ver.reconciliation_json or "{}")
        area_baselines = recon.get("area_baselines") or {}

        # 索引切片记录：store_name -> (segment_type, segment_key) -> FactMemberSegmentORM
        seg_by_store: dict[str, dict[tuple[str, str], FactMemberSegmentORM]] = defaultdict(dict)
        for sg in seg_rows:
            seg_by_store[sg.store_name][(sg.segment_type, sg.segment_key)] = sg

        meta = {
            "version_id": ver.version_id,
            "title": ver.title,
            "region": area_baselines.get("target_region") or self.settings.default_region_name,
            "target_month": ver.target_month,
            "period_start": ver.period_start,
            "period_end": ver.period_end,
            "area_code": ver.area_code,
            "upstream_job_id": ver.upstream_job_id,
            "rule_id": rule_id,
            "rule_name": rule_name,
            "rule_hash": rule.compute_rule_hash(),
            "reconciliation_passed": bool(recon.get("all_passed")),
            "matched_store_count": len(filtered),
            "table_row_count": len(table_stores),
            "is_full_region": is_full_region,
            "filters": {
                "line": f_line or None,
                "supervisor": f_sup or None,
                "brand": f_brand or None,
                "biz_type": f_biz or None,
                "hide_closed_zero": bool(flt.hide_closed_zero),
                "keyword": flt.keyword,
            },
        }
        return {
            "ver": ver,
            "rule": rule,
            "recon": recon,
            "area_baselines": area_baselines,
            "scoped_stores": scoped_stores,
            "filtered": filtered,
            "table_stores": table_stores,
            "daily_rows": daily_rows,
            "seg_by_store": seg_by_store,
            "is_full_region": is_full_region,
            "meta": meta,
        }

    def _prior_sales_of(self, s: _ResolvedStore, rule: RuleProfileConfig) -> Decimal:
        if rule.caliber.prior_sales_source == "4204":
            return s.prior_4204_yuan
        return s.prior_2101_yuan

    def _pickup_of(self, s: _ResolvedStore, rule: RuleProfileConfig) -> Decimal:
        if rule.caliber.recharge_pickup_source == "cs_card":
            return s.pickup_cs_yuan
        return s.pickup_pos_yuan

    def _ec_invite_of(
        self,
        store_name: str,
        s: _ResolvedStore,
        seg_by_store: dict[str, dict[tuple[str, str], FactMemberSegmentORM]],
        rule: RuleProfileConfig,
    ) -> tuple[int, int]:
        """按规则白名单动态汇总单店 EC 邀约维护（空列表 = 全部任务；默认核心 6 类）。"""
        store_segs = seg_by_store.get(store_name, {})
        task_rows = [sg for (st, _sk), sg in store_segs.items() if st == "ec_invite_task"]
        if not task_rows:
            return s.ec_invite_target_cnt, s.ec_invite_done_cnt
        selected = set(rule.caliber.ec_invite_task_names or [])
        if not selected:
            return (
                sum(int(sg.member_cnt) for sg in task_rows),
                sum(int(sg.buyer_cnt) for sg in task_rows),
            )
        return (
            sum(int(sg.member_cnt) for sg in task_rows if sg.segment_key in selected),
            sum(int(sg.buyer_cnt) for sg in task_rows if sg.segment_key in selected),
        )

    # ------------------------------------------------------------------
    # 筛选选项与版本元信息
    # ------------------------------------------------------------------
    def get_filter_options(
        self,
        *,
        version_id: str | None = None,
        scope_supervisors: tuple[str, ...] = (),
        rule_override: RuleProfileConfig | None = None,
    ) -> dict[str, Any]:
        ctx = self._load_context(
            DashboardFilter(
                version_id=version_id,
                scope_supervisors=scope_supervisors,
                rule_override=rule_override,
            ),
            load_daily=False,
            load_segments=False,
        )
        rule: RuleProfileConfig = ctx["rule"]
        stores: list[_ResolvedStore] = ctx["scoped_stores"]
        recon = ctx["recon"]
        ab = ctx["area_baselines"]

        lines_seen = {s.line for s in stores if s.line}
        lines = [x for x in LINE_ORDER if x in lines_seen] + sorted(lines_seen - set(LINE_ORDER))
        sups = sorted({s.supervisor for s in stores if s.supervisor and s.supervisor != "未分配"})
        if any(s.supervisor == "未分配" for s in stores):
            sups.append("未分配")
        brand_order = ("K", "N", "R", "E", "C", "X", "M", "其它")
        brands_seen = {s.brand for s in stores if s.brand}
        brands_ordered = [b for b in brand_order if b in brands_seen] + sorted(brands_seen - set(brand_order))
        biz_seen = {s.biz_type for s in stores if s.biz_type}
        biz_types = [b for b in BIZ_TYPE_ORDER if b in biz_seen] + sorted(biz_seen - set(BIZ_TYPE_ORDER))

        scope_restricted = any(s and s.strip() for s in scope_supervisors)
        four_way_src = (recon.get("four_way_sales_wan") or {}).get("sources") or {}
        four_way_val = None if scope_restricted else next((v for v in four_way_src.values() if v is not None), None)

        return {
            "version": {
                **ctx["meta"],
                "four_way_sales_wan": four_way_val,
            },
            "rule": {
                "id": ctx["meta"]["rule_id"],
                "name": ctx["meta"]["rule_name"],
                "rule_hash": ctx["meta"]["rule_hash"],
                "caliber": rule.caliber.model_dump(mode="json"),
                "thresholds": rule.thresholds.model_dump(mode="json"),
                "brand_labels": rule.brand_labels,
            },
            "options": {
                "lines": lines,
                "supervisors": sups,
                "brands": [{"code": b, "label": rule.brand_labels.get(b, b)} for b in brands_ordered],
                "biz_types": biz_types,
                "ec_all_task_names": list(ab.get("ec_all_task_names") or DEFAULT_CORE_INVITE_TASKS),
            },
            "total_store_count": len(stores),
            "active_store_count": sum(1 for s in stores if not s.is_closed),
        }

    # ------------------------------------------------------------------
    # 第 1 页 · 数据概览
    # ------------------------------------------------------------------
    def get_overview(self, flt: DashboardFilter) -> dict[str, Any]:
        if flt.rule_override is None:
            ver_pre = self._resolve_version(flt.version_id)
            rid_pre, _rname_pre, rule_pre = self.rule_store.get_active_profile()
            cache_key = (
                "overview",
                (self._version_sig(ver_pre),),
                rid_pre,
                rule_pre.compute_rule_hash(),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        ctx = self._load_context(flt, load_daily=True, load_segments=False)
        rule: RuleProfileConfig = ctx["rule"]
        stores: list[_ResolvedStore] = ctx["filtered"]
        table_stores: list[_ResolvedStore] = ctx["table_stores"]
        is_full: bool = ctx["is_full_region"]
        ab = ctx["area_baselines"]
        area_4203 = ab.get("area_4203") or {}

        sales_yuan = sum((s.sales_yuan for s in stores), ZERO)
        target_yuan = sum((s.target_yuan for s in stores), ZERO)
        prior_yuan = sum((self._prior_sales_of(s, rule) for s in stores), ZERO)

        orders_cnt = sum(s.orders_cnt for s in stores)
        p_orders_cnt = sum(s.prior_orders_cnt for s in stores)
        units_cnt = sum(s.units_cnt for s in stores)
        p_units_cnt = sum(s.prior_units_cnt for s in stores)
        prior_4204_total = sum((s.prior_4204_yuan for s in stores), ZERO)

        if is_full and area_4203:
            atv_d = _d(area_4203.get("atv_yuan")) if area_4203.get("atv_yuan") is not None else None
            p_atv_d = _d(area_4203.get("prior_atv_yuan")) if area_4203.get("prior_atv_yuan") is not None else None
            upt_d = _d(area_4203.get("upt")) if area_4203.get("upt") is not None else None
            p_upt_d = _d(area_4203.get("prior_upt")) if area_4203.get("prior_upt") is not None else None
            big_cnt = int(area_4203.get("big_order_cnt") or 0)
            p_big_cnt = int(area_4203.get("prior_big_order_cnt") or 0)
            four_pct_d = _d(area_4203.get("four_plus_rate_pct"))
            p_four_pct_d = _d(area_4203.get("prior_four_plus_rate_pct"))
            new_sales_yuan = _d(area_4203.get("new_cust_sales_yuan"))
            p_new_sales_yuan = _d(area_4203.get("prior_new_cust_sales_yuan"))
            old_sales_yuan = _d(area_4203.get("old_cust_sales_yuan"))
            p_old_sales_yuan = _d(area_4203.get("prior_old_cust_sales_yuan"))
        else:
            atv_d = _q2(sales_yuan / Decimal(orders_cnt)) if orders_cnt > 0 else None
            p_atv_d = _q2(prior_4204_total / Decimal(p_orders_cnt)) if p_orders_cnt > 0 else None
            upt_d = _q2(Decimal(units_cnt) / Decimal(orders_cnt)) if orders_cnt > 0 else None
            p_upt_d = _q2(Decimal(p_units_cnt) / Decimal(p_orders_cnt)) if p_orders_cnt > 0 else None
            big_cnt = sum(s.big_order_cnt for s in stores)
            p_big_cnt = sum(s.prior_big_order_cnt for s in stores)
            four_cnt = sum(s.four_plus_order_cnt for s in stores)
            p_four_cnt = sum(s.prior_four_plus_order_cnt for s in stores)
            four_pct_d = _q2(Decimal(four_cnt) / Decimal(orders_cnt) * HUNDRED) if orders_cnt > 0 else None
            p_four_pct_d = _q2(Decimal(p_four_cnt) / Decimal(p_orders_cnt) * HUNDRED) if p_orders_cnt > 0 else None
            new_sales_yuan = sum((s.new_cust_sales_yuan for s in stores), ZERO)
            p_new_sales_yuan = sum((s.prior_new_cust_sales_yuan for s in stores), ZERO)
            old_sales_yuan = sum((s.old_cust_sales_yuan for s in stores), ZERO)
            p_old_sales_yuan = sum((s.prior_old_cust_sales_yuan for s in stores), ZERO)

        cust_total = new_sales_yuan + old_sales_yuan
        delta_yuan = sales_yuan - prior_yuan
        elapsed_days, total_month_days, time_pace_pct = _compute_time_pace(ctx["ver"].period_end)
        comp_rate_pct = _pct(sales_yuan, target_yuan)

        kpis = {
            "sales": {
                "achieved_wan": _wan(sales_yuan),
                "achieved_wan_exact": _wan_exact_str(sales_yuan),
                "achieved_yuan": _q2_str(sales_yuan),
                "yoy_pct": _yoy_pct(sales_yuan, prior_yuan),
                "four_way_reconciled": bool((ctx["recon"].get("four_way_sales_wan") or {}).get("exact_match")),
            },
            "completion": {
                "rate_pct": comp_rate_pct,
                "target_wan": _wan(target_yuan),
                "target_yuan": _q2_str(target_yuan),
                "time_pace_pct": time_pace_pct,
                "pace_gap_pp": _pace_gap_pp(comp_rate_pct, time_pace_pct),
                "elapsed_days": elapsed_days,
                "total_month_days": total_month_days,
                "benchmark_mode": rule.caliber.completion_benchmark_mode,
            },
            "prior_sales": {
                "prior_wan": _wan(prior_yuan),
                "prior_yuan": _q2_str(prior_yuan),
                "delta_wan": _wan(delta_yuan),
                "delta_yuan": _q2_str(delta_yuan),
                "source": rule.caliber.prior_sales_source,
            },
            "basket": {
                "atv_yuan": _q2_float(atv_d) if atv_d is not None else None,
                "prior_atv_yuan": _q2_float(p_atv_d) if p_atv_d is not None else None,
                "atv_yoy_pct": _yoy_pct(atv_d, p_atv_d),
                "upt": _q2_float(upt_d) if upt_d is not None else None,
                "prior_upt": _q2_float(p_upt_d) if p_upt_d is not None else None,
                "upt_yoy_pct": _yoy_pct(upt_d, p_upt_d),
            },
            "orders_quality": {
                "big_order_cnt": big_cnt,
                "prior_big_order_cnt": p_big_cnt,
                "big_order_yoy_pct": _yoy_pct(big_cnt, p_big_cnt),
                "four_plus_rate_pct": _q2_float(four_pct_d) if four_pct_d is not None else None,
                "prior_four_plus_rate_pct": _q2_float(p_four_pct_d) if p_four_pct_d is not None else None,
                "four_plus_yoy_pct": _yoy_pct(four_pct_d, p_four_pct_d),
            },
            "new_customer": {
                "sales_wan": _wan(new_sales_yuan),
                "prior_sales_wan": _wan(p_new_sales_yuan),
                "yoy_pct": _yoy_pct(new_sales_yuan, p_new_sales_yuan),
                "share_pct": _pct(new_sales_yuan, cust_total),
            },
            "old_customer": {
                "sales_wan": _wan(old_sales_yuan),
                "prior_sales_wan": _wan(p_old_sales_yuan),
                "yoy_pct": _yoy_pct(old_sales_yuan, p_old_sales_yuan),
                "share_pct": _pct(old_sales_yuan, cust_total),
            },
        }

        rankings = {
            "line": self._build_ranking(stores, "line", sales_yuan, rule, time_pace_pct=time_pace_pct),
            "supervisor": self._build_ranking(stores, "supervisor", sales_yuan, rule, time_pace_pct=time_pace_pct),
            "brand": self._build_ranking(stores, "brand", sales_yuan, rule, time_pace_pct=time_pace_pct),
            "biz_type": self._build_ranking(stores, "biz_type", sales_yuan, rule, time_pace_pct=time_pace_pct),
        }

        # 每日全渠道与同期对照趋势（按 MM-DD 对齐）及周环比进度
        filtered_names = {s.store_name for s in stores}
        daily_trend = self._build_daily_trend(ctx["daily_rows"], filtered_names)
        weekly_wow = self._build_weekly_wow(ctx["daily_rows"], filtered_names)

        # 13 列单店明细
        store_rows: list[dict[str, Any]] = []
        for s in table_stores:
            spri = self._prior_sales_of(s, rule)
            s_atv = _q2(s.sales_yuan / Decimal(s.orders_cnt)) if s.orders_cnt > 0 else None
            sp_atv = _q2(s.prior_4204_yuan / Decimal(s.prior_orders_cnt)) if s.prior_orders_cnt > 0 else None
            s_upt = _q2(Decimal(s.units_cnt) / Decimal(s.orders_cnt)) if s.orders_cnt > 0 else None
            sp_upt = _q2(Decimal(s.prior_units_cnt) / Decimal(s.prior_orders_cnt)) if s.prior_orders_cnt > 0 else None
            s_four = _pct(s.four_plus_order_cnt, s.orders_cnt)
            sp_four = _pct(s.prior_four_plus_order_cnt, s.prior_orders_cnt)
            s_comp = _pct(s.sales_yuan, s.target_yuan)
            store_rows.append(
                {
                    "store_name": s.store_name,
                    "supervisor": s.supervisor,
                    "brand": s.brand,
                    "line": s.line,
                    "biz_type": s.biz_type,
                    "is_closed": s.is_closed,
                    "target_wan": _wan(s.target_yuan),
                    "sales_wan": _wan(s.sales_yuan),
                    "completion_rate_pct": s_comp,
                    "pace_gap_pp": _pace_gap_pp(s_comp, time_pace_pct),
                    "prior_wan": _wan(spri),
                    "yoy_pct": _yoy_pct(s.sales_yuan, spri),
                    "atv_yuan": _q2_float(s_atv) if s_atv is not None else None,
                    "atv_yoy_pct": _yoy_pct(s_atv, sp_atv),
                    "upt": _q2_float(s_upt) if s_upt is not None else None,
                    "upt_yoy_pct": _yoy_pct(s_upt, sp_upt),
                    "big_order_cnt": s.big_order_cnt,
                    "big_order_yoy_pct": _yoy_pct(s.big_order_cnt, s.prior_big_order_cnt),
                    "four_plus_rate_pct": s_four,
                    "four_plus_yoy_pct": _yoy_pct(
                        Decimal(str(s_four)) if s_four is not None else None,
                        Decimal(str(sp_four)) if sp_four is not None else None,
                    ),
                }
            )

        store_rows = _sort_rows(store_rows, flt.sort_by, flt.sort_asc, default_key="sales_wan")

        result = {
            "meta": ctx["meta"],
            "kpis": kpis,
            "rankings": rankings,
            "daily_trend": daily_trend,
            "weekly_wow": weekly_wow,
            "store_rows": store_rows,
            "caliber_notes": [
                f"门店同期当前采用 {rule.caliber.prior_sales_source} 口径（默认 2101 店铺明细，与区域总计 100% 勾稽）。",
                "品牌 L 已按规则并入 N 品牌，管理条线统一为 KR / N / XCEM；全站统一称谓「运营负责人」。",
                "四维排名卡统一按目标完成率降序（无目标排末尾），并附业绩占比与同比。",
                "每日销售趋势统计全渠道整体业绩（2106 当期），对照去年同期（2106同期）。",
            ],
        }
        if flt.rule_override is None:
            post_key = (
                "overview",
                (self._version_sig(ctx["ver"]),),
                int(ctx["meta"]["rule_id"]),
                str(ctx["meta"]["rule_hash"]),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            self._cache_set(post_key, result)
        return result

    def _build_ranking(
        self,
        stores: list[_ResolvedStore],
        dim_attr: str,
        total_sales_yuan: Decimal,
        rule: RuleProfileConfig,
        *,
        time_pace_pct: float | None = None,
    ) -> list[dict[str, Any]]:
        buckets: dict[str, dict[str, Any]] = {}
        for s in stores:
            k = getattr(s, dim_attr) or "其它"
            if k not in buckets:
                buckets[k] = {"sales": ZERO, "target": ZERO, "prior": ZERO, "cnt": 0}
            b = buckets[k]
            b["sales"] += s.sales_yuan
            b["target"] += s.target_yuan
            b["prior"] += self._prior_sales_of(s, rule)
            b["cnt"] += 1

        items: list[dict[str, Any]] = []
        for k, b in buckets.items():
            if b["sales"] == ZERO and b["target"] == ZERO:
                continue
            rate = _pct(b["sales"], b["target"])
            label = rule.brand_labels.get(k, k) if dim_attr == "brand" else k
            items.append(
                {
                    "key": k,
                    "label": label,
                    "sales_wan": _wan(b["sales"]),
                    "target_wan": _wan(b["target"]),
                    "prior_wan": _wan(b["prior"]),
                    "completion_rate_pct": rate,
                    "pace_gap_pp": _pace_gap_pp(rate, time_pace_pct),
                    "sales_share_pct": _pct(b["sales"], total_sales_yuan),
                    "yoy_pct": _yoy_pct(b["sales"], b["prior"]),
                    "store_count": b["cnt"],
                    "_sort_rate": Decimal(str(rate)) if rate is not None else Decimal("-1"),
                    "_sort_sales": b["sales"],
                }
            )
        items.sort(key=lambda x: (x["_sort_rate"], x["_sort_sales"]), reverse=True)
        for idx, it in enumerate(items, start=1):
            it["rank"] = idx
            it.pop("_sort_rate", None)
            it.pop("_sort_sales", None)
        return items

    def _build_daily_trend(
        self,
        daily_rows: list[FactStoreDailySalesORM],
        allowed_stores: set[str],
    ) -> list[dict[str, Any]]:
        cur_total: dict[str, Decimal] = defaultdict(lambda: ZERO)
        cur_mall: dict[str, Decimal] = defaultdict(lambda: ZERO)
        cur_date_map: dict[str, str] = {}
        pri_total: dict[str, Decimal] = defaultdict(lambda: ZERO)
        pri_date_map: dict[str, str] = {}

        for row in daily_rows:
            if row.store_name not in allowed_stores:
                continue
            dt = row.sale_date or ""
            if len(dt) < 10:
                continue
            md = dt[5:10]  # MM-DD
            amt = _d(row.sales_yuan)
            if row.period_type == "current":
                cur_total[md] += amt
                cur_date_map[md] = dt
                if row.channel_group in ("eeka_mall", "brand_mall"):
                    cur_mall[md] += amt
            elif row.period_type == "prior":
                pri_total[md] += amt
                pri_date_map[md] = dt

        all_days = sorted(set(cur_total.keys()) | set(pri_total.keys()))
        out: list[dict[str, Any]] = []
        for md in all_days:
            c_amt = cur_total[md]
            p_amt = pri_total[md]
            m_amt = cur_mall[md]
            out.append(
                {
                    "day_label": md.replace("-", "/"),
                    "sale_date": cur_date_map.get(md),
                    "prior_date": pri_date_map.get(md),
                    "sales_wan": _wan(c_amt),
                    "prior_sales_wan": _wan(p_amt),
                    "mall_sales_wan": _wan(m_amt),
                    "yoy_pct": _yoy_pct(c_amt, p_amt),
                }
            )
        return out

    def _build_weekly_wow(
        self,
        daily_rows: list[FactStoreDailySalesORM],
        allowed_stores: set[str],
    ) -> dict[str, Any]:
        """R08 · 确定性周环比进度聚合（近 7 天 vs 前 7 天 + 按自然周汇总，100% Decimal）。"""
        day_total: dict[str, Decimal] = defaultdict(lambda: ZERO)
        day_mall: dict[str, Decimal] = defaultdict(lambda: ZERO)

        for row in daily_rows:
            if row.period_type != "current" or row.store_name not in allowed_stores:
                continue
            dt = (row.sale_date or "").strip()
            if len(dt) < 10:
                continue
            key = dt[:10]
            try:
                date.fromisoformat(key)
            except ValueError:
                continue
            amt = _d(row.sales_yuan)
            day_total[key] += amt
            if row.channel_group in ("eeka_mall", "brand_mall"):
                day_mall[key] += amt

        dates = sorted(day_total.keys())
        if not dates:
            return {"has_data": False, "recent_7d": None, "weeks": []}

        parsed_dates = [date.fromisoformat(d) for d in dates]
        last_dt = parsed_dates[-1]
        recent_start = last_dt - timedelta(days=6)
        prev_end = recent_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=6)

        recent_keys = [d for d, pd in zip(dates, parsed_dates) if recent_start <= pd <= last_dt]
        prev_keys = [d for d, pd in zip(dates, parsed_dates) if prev_start <= pd <= prev_end]

        r_sales = sum((day_total[d] for d in recent_keys), ZERO)
        p_sales = sum((day_total[d] for d in prev_keys), ZERO)
        r_mall = sum((day_mall[d] for d in recent_keys), ZERO)
        p_mall = sum((day_mall[d] for d in prev_keys), ZERO)
        r_days = len(recent_keys)
        p_days = len(prev_keys)
        r_avg = (r_sales / Decimal(r_days)) if r_days > 0 else None
        p_avg = (p_sales / Decimal(p_days)) if p_days > 0 else None

        def _fmt_range(ks: list[str]) -> str:
            if not ks:
                return "—"
            if len(ks) == 1:
                return ks[0][5:].replace("-", "/")
            return f"{ks[0][5:].replace('-', '/')}~{ks[-1][5:].replace('-', '/')}"

        recent_7d = {
            "recent_range": _fmt_range(recent_keys),
            "prev_range": _fmt_range(prev_keys),
            "recent_days": r_days,
            "prev_days": p_days,
            "recent_sales_wan": _wan(r_sales),
            "prev_sales_wan": _wan(p_sales),
            "delta_wan": _wan(r_sales - p_sales) if p_days > 0 else None,
            "wow_pct": _yoy_pct(r_sales, p_sales),
            "recent_avg_daily_wan": _wan(r_avg) if r_avg is not None else None,
            "prev_avg_daily_wan": _wan(p_avg) if p_avg is not None else None,
            "avg_daily_wow_pct": _yoy_pct(r_avg, p_avg),
            "recent_mall_wan": _wan(r_mall),
            "prev_mall_wan": _wan(p_mall),
            "mall_wow_pct": _yoy_pct(r_mall, p_mall),
        }

        iso_groups: dict[tuple[int, int], list[str]] = defaultdict(list)
        for d, pd in zip(dates, parsed_dates):
            iso = pd.isocalendar()
            iso_groups[(iso.year, iso.week)].append(d)

        weeks: list[dict[str, Any]] = []
        prev_w_sales: Decimal | None = None
        prev_w_avg: Decimal | None = None
        prev_w_mall: Decimal | None = None
        for idx, (_iso_key, w_keys) in enumerate(sorted(iso_groups.items()), start=1):
            w_sales = sum((day_total[d] for d in w_keys), ZERO)
            w_mall = sum((day_mall[d] for d in w_keys), ZERO)
            w_days = len(w_keys)
            w_avg = w_sales / Decimal(w_days) if w_days > 0 else ZERO
            weeks.append(
                {
                    "week_index": idx,
                    "week_label": f"第 {idx} 周",
                    "start_date": w_keys[0],
                    "end_date": w_keys[-1],
                    "date_range": _fmt_range(w_keys),
                    "days_cnt": w_days,
                    "is_partial": w_days < 7,
                    "sales_wan": _wan(w_sales),
                    "avg_daily_wan": _wan(w_avg),
                    "mall_sales_wan": _wan(w_mall),
                    "mall_share_pct": _pct(w_mall, w_sales),
                    "wow_pct": _yoy_pct(w_sales, prev_w_sales) if prev_w_sales is not None else None,
                    "avg_daily_wow_pct": _yoy_pct(w_avg, prev_w_avg) if prev_w_avg is not None else None,
                    "mall_wow_pct": _yoy_pct(w_mall, prev_w_mall) if prev_w_mall is not None else None,
                }
            )
            prev_w_sales = w_sales
            prev_w_avg = w_avg
            prev_w_mall = w_mall

        return {
            "has_data": True,
            "recent_7d": recent_7d,
            "weeks": weeks,
        }

    # ------------------------------------------------------------------
    # 第 2 页 · 线上销售
    # ------------------------------------------------------------------
    def get_online_sales(self, flt: DashboardFilter) -> dict[str, Any]:
        if flt.rule_override is None:
            ver_pre = self._resolve_version(flt.version_id)
            rid_pre, _rname_pre, rule_pre = self.rule_store.get_active_profile()
            cache_key = (
                "online_sales",
                (self._version_sig(ver_pre),),
                rid_pre,
                rule_pre.compute_rule_hash(),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        ctx = self._load_context(flt, load_daily=False, load_segments=True)
        rule: RuleProfileConfig = ctx["rule"]
        stores: list[_ResolvedStore] = ctx["filtered"]
        table_stores: list[_ResolvedStore] = ctx["table_stores"]
        seg_by_store = ctx["seg_by_store"]

        total_sales_yuan = sum((s.sales_yuan for s in stores), ZERO)
        eeka_yuan = sum((s.eeka_mall_sales_yuan for s in stores), ZERO)
        eeka_qty = sum(s.eeka_mall_qty for s in stores)
        brand_mall_yuan = sum((s.brand_mall_sales_yuan for s in stores), ZERO)
        brand_mall_qty = sum(s.brand_mall_qty for s in stores)
        mall_total_yuan = eeka_yuan + brand_mall_yuan
        mall_total_qty = eeka_qty + brand_mall_qty
        prior_mall_yuan = sum((s.prior_mall_sales_yuan for s in stores), ZERO)

        new_paid = sum(s.new_member_paid_cnt for s in stores)
        wx_cum = sum(s.wecom_added_cum_cnt for s in stores)
        wx_per = sum(s.wecom_added_period_cnt for s in stores)
        wx_cum_rate = _pct(wx_cum, new_paid)
        wx_per_rate = _pct(wx_per, new_paid)
        wx_active_rate = wx_per_rate if rule.caliber.wecom_mode == "period_new" else wx_cum_rate

        mom_t = sum(s.ec_moment_target_cnt for s in stores)
        mom_d = sum(s.ec_moment_done_cnt for s in stores)
        chat_t = sum(s.ec_chat_target_cnt for s in stores)
        chat_d = sum(s.ec_chat_done_cnt for s in stores)
        exec_t = mom_t + chat_t
        exec_d = mom_d + chat_d

        inv_t = 0
        inv_d = 0
        for s in stores:
            st_t, st_d = self._ec_invite_of(s.store_name, s, seg_by_store, rule)
            inv_t += st_t
            inv_d += st_d

        sel_tasks = rule.caliber.ec_invite_task_names
        if not sel_tasks:
            task_scope_label = "全部邀约任务"
        elif set(sel_tasks) == set(DEFAULT_CORE_INVITE_TASKS):
            task_scope_label = "核心6类"
        else:
            task_scope_label = f"自定义{len(sel_tasks)}类"

        kpis = {
            "mall_sales": {
                "total_wan": _wan(mall_total_yuan),
                "total_yuan": _q2_str(mall_total_yuan),
                "total_qty": mall_total_qty,
                "share_of_total_sales_pct": _pct(mall_total_yuan, total_sales_yuan),
                "prior_mall_wan": _wan(prior_mall_yuan),
                "yoy_pct": _yoy_pct(mall_total_yuan, prior_mall_yuan),
            },
            "wecom": {
                "active_mode": rule.caliber.wecom_mode,
                "active_rate_pct": wx_active_rate,
                "cumulative_rate_pct": wx_cum_rate,
                "period_rate_pct": wx_per_rate,
                "new_member_paid_cnt": new_paid,
                "added_cum_cnt": wx_cum,
                "added_period_cnt": wx_per,
                "unadded_cum_cnt": max(0, new_paid - wx_cum),
                "unadded_period_cnt": max(0, new_paid - wx_per),
            },
            "task_exec": {
                "rate_pct": _pct(exec_d, exec_t),
                "target_cnt": exec_t,
                "done_cnt": exec_d,
                "pending_cnt": max(0, exec_t - exec_d),
            },
            "invite_maintenance": {
                "rate_pct": _pct(inv_d, inv_t),
                "target_cnt": inv_t,
                "done_cnt": inv_d,
                "pending_cnt": max(0, inv_t - inv_d),
                "task_scope_label": task_scope_label,
                "selected_task_names": list(sel_tasks),
            },
        }

        mall_breakdown = {
            "channels": [
                {
                    "key": "eeka_mall",
                    "label": "EEKA 商城",
                    "qty": eeka_qty,
                    "sales_wan": _wan(eeka_yuan),
                    "sales_yuan": _q2_str(eeka_yuan),
                    "mall_share_pct": _pct(eeka_yuan, mall_total_yuan),
                    "total_sales_share_pct": _pct(eeka_yuan, total_sales_yuan),
                },
                {
                    "key": "brand_mall",
                    "label": "品牌商城小程序",
                    "qty": brand_mall_qty,
                    "sales_wan": _wan(brand_mall_yuan),
                    "sales_yuan": _q2_str(brand_mall_yuan),
                    "mall_share_pct": _pct(brand_mall_yuan, mall_total_yuan),
                    "total_sales_share_pct": _pct(brand_mall_yuan, total_sales_yuan),
                },
            ],
            "total": {
                "qty": mall_total_qty,
                "sales_wan": _wan(mall_total_yuan),
                "sales_yuan": _q2_str(mall_total_yuan),
                "mall_share_pct": 100.0 if mall_total_yuan != ZERO else None,
                "total_sales_share_pct": _pct(mall_total_yuan, total_sales_yuan),
            },
        }

        task_progress = [
            {"key": "moment", "label": "朋友圈", "target_cnt": mom_t, "done_cnt": mom_d, "rate_pct": _pct(mom_d, mom_t)},
            {"key": "chat", "label": "群发", "target_cnt": chat_t, "done_cnt": chat_d, "rate_pct": _pct(chat_d, chat_t)},
            {
                "key": "invite",
                "label": f"邀约维护（{task_scope_label}）",
                "target_cnt": inv_t,
                "done_cnt": inv_d,
                "rate_pct": _pct(inv_d, inv_t),
            },
        ]

        store_rows: list[dict[str, Any]] = []
        for s in table_stores:
            e_t = s.ec_moment_target_cnt + s.ec_chat_target_cnt
            e_d = s.ec_moment_done_cnt + s.ec_chat_done_cnt
            i_t, i_d = self._ec_invite_of(s.store_name, s, seg_by_store, rule)
            wx_num = s.wecom_added_period_cnt if rule.caliber.wecom_mode == "period_new" else s.wecom_added_cum_cnt
            store_rows.append(
                {
                    "store_name": s.store_name,
                    "supervisor": s.supervisor,
                    "total_sales_wan": _wan(s.sales_yuan),
                    "eeka_mall_qty": s.eeka_mall_qty,
                    "eeka_mall_sales_wan": _wan(s.eeka_mall_sales_yuan),
                    "eeka_mall_share_pct": _pct(s.eeka_mall_sales_yuan, s.sales_yuan),
                    "brand_mall_qty": s.brand_mall_qty,
                    "brand_mall_sales_wan": _wan(s.brand_mall_sales_yuan),
                    "brand_mall_share_pct": _pct(s.brand_mall_sales_yuan, s.sales_yuan),
                    "new_member_paid_cnt": s.new_member_paid_cnt,
                    "wecom_added_cum_cnt": s.wecom_added_cum_cnt,
                    "wecom_added_period_cnt": s.wecom_added_period_cnt,
                    "wecom_rate_pct": _pct(wx_num, s.new_member_paid_cnt),
                    "exec_target_cnt": e_t,
                    "exec_done_cnt": e_d,
                    "exec_rate_pct": _pct(e_d, e_t),
                    "invite_target_cnt": i_t,
                    "invite_done_cnt": i_d,
                    "invite_rate_pct": _pct(i_d, i_t),
                }
            )

        store_rows = _sort_rows(store_rows, flt.sort_by, flt.sort_asc, default_key="total_sales_wan")

        result = {
            "meta": ctx["meta"],
            "kpis": kpis,
            "mall_breakdown": mall_breakdown,
            "task_progress": task_progress,
            "store_rows": store_rows,
            "caliber_notes": [
                "商城销售额取 2106 全品牌明细拆分「EEKA 商城」与「品牌商城小程序」，同比对照去年同期（2106同期）。",
                "企微添加率同时返回「累计已加」与「期间新加」两组口径，可在规则配置自由切换主展示口径。",
                "EC 朋友圈与群发已剔除「无需发送」与「创建失败」；邀约维护默认统计核心 6 类并支持自由勾选全部 13 类。",
            ],
        }
        if flt.rule_override is None:
            post_key = (
                "online_sales",
                (self._version_sig(ctx["ver"]),),
                int(ctx["meta"]["rule_id"]),
                str(ctx["meta"]["rule_hash"]),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            self._cache_set(post_key, result)
        return result

    # ------------------------------------------------------------------
    # 第 3 页 · 会员结构
    # ------------------------------------------------------------------
    def get_member_structure(self, flt: DashboardFilter) -> dict[str, Any]:
        if flt.rule_override is None:
            ver_pre = self._resolve_version(flt.version_id)
            rid_pre, _rname_pre, rule_pre = self.rule_store.get_active_profile()
            cache_key = (
                "member_structure",
                (self._version_sig(ver_pre),),
                rid_pre,
                rule_pre.compute_rule_hash(),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        ctx = self._load_context(flt, load_daily=False, load_segments=True)
        rule: RuleProfileConfig = ctx["rule"]
        stores: list[_ResolvedStore] = ctx["filtered"]
        table_stores: list[_ResolvedStore] = ctx["table_stores"]
        seg_by_store = ctx["seg_by_store"]

        tier_mem = {t: 0 for t in CARD_TIERS}
        tier_buy = {t: 0 for t in CARD_TIERS}
        tier_amt = {t: ZERO for t in CARD_TIERS}
        tier_pbuy = {t: 0 for t in CARD_TIERS}
        tier_pamt = {t: ZERO for t in CARD_TIERS}

        dur_base = {d: 0 for d in DURATION_KEYS}
        dur_buy = {d: 0 for d in DURATION_KEYS}
        dur_amt = {d: ZERO for d in DURATION_KEYS}
        dur_pamt = {d: ZERO for d in DURATION_KEYS}

        bday_4104_cnt = 0
        bd_4302_base = 0
        bd_4302_buy = 0
        bd_4302_pbase = 0
        bd_4302_pbuy = 0

        for s in stores:
            smap = seg_by_store.get(s.store_name, {})
            for t in CARD_TIERS:
                sg = smap.get(("card_tier", t))
                if sg is not None:
                    tier_mem[t] += int(sg.member_cnt)
                    tier_buy[t] += int(sg.buyer_cnt)
                    tier_amt[t] += _d(sg.contrib_yuan)
                    tier_pbuy[t] += int(sg.prior_buyer_cnt)
                    tier_pamt[t] += _d(sg.prior_contrib_yuan)
            for dk in DURATION_KEYS:
                sg = smap.get(("duration", dk))
                if sg is not None:
                    dur_base[dk] += int(sg.member_cnt)
                    dur_buy[dk] += int(sg.buyer_cnt)
                    dur_amt[dk] += _d(sg.contrib_yuan)
                    dur_pamt[dk] += _d(sg.prior_contrib_yuan)
            sb_all = smap.get(("birthday", "4104_all"))
            if sb_all is not None:
                bday_4104_cnt += int(sb_all.member_cnt)
            sb_4302 = smap.get(("birthday", "4302_active_dormant"))
            if sb_4302 is not None:
                bd_4302_base += int(sb_4302.member_cnt)
                bd_4302_buy += int(sb_4302.buyer_cnt)
                bd_4302_pbase += int(sb_4302.prior_member_cnt)
                bd_4302_pbuy += int(sb_4302.prior_buyer_cnt)

        tot_mem = sum(tier_mem.values())
        tot_buy = sum(tier_buy.values())
        tot_pbuy = sum(tier_pbuy.values())
        tot_amt = sum(tier_amt.values(), ZERO)
        tot_pamt = sum(tier_pamt.values(), ZERO)

        avg_contrib = _q2(tot_amt / Decimal(tot_buy)) if tot_buy > 0 else None
        p_avg_contrib = _q2(tot_pamt / Decimal(tot_pbuy)) if tot_pbuy > 0 else None

        bday_display_cnt = (
            bd_4302_base if rule.caliber.birthday_source == "4302_active_dormant" else bday_4104_cnt
        )
        bd_rate = _pct(bd_4302_buy, bd_4302_base)
        bd_prate = _pct(bd_4302_pbuy, bd_4302_pbase)

        kpis = {
            "total_members": {
                "count": tot_mem,
                "buyer_ratio_pct": _pct(tot_buy, tot_mem),
                "source": "4104",
            },
            "purchasing_members": {
                "count": tot_buy,
                "prior_count": tot_pbuy,
                "yoy_pct": _yoy_pct(tot_buy, tot_pbuy),
                "source": "4113",
            },
            "member_sales": {
                "sales_wan": _wan(tot_amt),
                "sales_yuan": _q2_str(tot_amt),
                "prior_sales_wan": _wan(tot_pamt),
                "yoy_pct": _yoy_pct(tot_amt, tot_pamt),
                "source": "4113",
            },
            "avg_contrib": {
                "per_buyer_yuan": _q2_float(avg_contrib) if avg_contrib is not None else None,
                "prior_per_buyer_yuan": _q2_float(p_avg_contrib) if p_avg_contrib is not None else None,
                "yoy_pct": _yoy_pct(avg_contrib, p_avg_contrib),
            },
            "birthday": {
                "source": rule.caliber.birthday_source,
                "count": bday_display_cnt,
                "count_4104_all": bday_4104_cnt,
                "count_4302_active_dormant": bd_4302_base,
                "repurchase_buyer_cnt": bd_4302_buy,
                "repurchase_rate_pct": bd_rate,
                "prior_repurchase_rate_pct": bd_prate,
                "repurchase_rate_yoy_pct": _yoy_pct(
                    Decimal(str(bd_rate)) if bd_rate is not None else None,
                    Decimal(str(bd_prate)) if bd_prate is not None else None,
                ),
                "gold_birthday_count": None,
                "gold_birthday_note": "当前 BI 暂无卡级×生日独立交叉数据源，暂无数据（以 — 展示）",
            },
        }

        tier_distribution = [
            {
                "tier": t,
                "member_cnt": tier_mem[t],
                "member_share_pct": _pct(tier_mem[t], tot_mem),
                "buyer_cnt": tier_buy[t],
                "contrib_wan": _wan(tier_amt[t]),
                "prior_contrib_wan": _wan(tier_pamt[t]),
                "yoy_pct": _yoy_pct(tier_amt[t], tier_pamt[t]),
            }
            for t in CARD_TIERS
        ]

        tot_dur_base = sum(dur_base.values())
        duration_distribution = [
            {
                "bucket": dk,
                "label": DURATION_LABELS[dk],
                "member_cnt": dur_base[dk],
                "member_share_pct": _pct(dur_base[dk], tot_dur_base),
                "buyer_cnt": dur_buy[dk],
                "contrib_wan": _wan(dur_amt[dk]),
                "prior_contrib_wan": _wan(dur_pamt[dk]),
                "yoy_pct": _yoy_pct(dur_amt[dk], dur_pamt[dk]),
            }
            for dk in DURATION_KEYS
        ]

        # 19 列二级分组单店明细
        store_rows: list[dict[str, Any]] = []
        for s in table_stores:
            smap = seg_by_store.get(s.store_name, {})
            tm = [int(smap[("card_tier", t)].member_cnt) if ("card_tier", t) in smap else 0 for t in CARD_TIERS]
            gp = smap.get(("gold_plus", "all"))
            bd = smap.get(("birthday", "4302_active_dormant"))
            d6a = smap.get(("duration", "6A"))
            gp_base = int(gp.member_cnt) if gp else 0
            gp_buy = int(gp.buyer_cnt) if gp else 0
            gp_amt = _d(gp.contrib_yuan) if gp else ZERO
            bd_base = int(bd.member_cnt) if bd else 0
            bd_buy = int(bd.buyer_cnt) if bd else 0
            bd_amt = _d(bd.contrib_yuan) if bd else ZERO
            s6a_base = int(d6a.member_cnt) if d6a else 0
            s6a_buy = int(d6a.buyer_cnt) if d6a else 0
            s6a_amt = _d(d6a.contrib_yuan) if d6a else ZERO
            store_rows.append(
                {
                    "store_name": s.store_name,
                    "supervisor": s.supervisor,
                    "member_total": sum(tm),
                    "tier_black_gold": tm[0],
                    "tier_gold": tm[1],
                    "tier_silver": tm[2],
                    "tier_points": tm[3],
                    "gold_plus_cnt": gp_base,
                    "gold_plus_buy_cnt": gp_buy,
                    "gold_plus_repurchase_rate_pct": _pct(gp_buy, gp_base),
                    "gold_plus_contrib_wan": _wan(gp_amt),
                    "birthday_cnt": bd_base,
                    "birthday_buy_cnt": bd_buy,
                    "birthday_repurchase_rate_pct": _pct(bd_buy, bd_base),
                    "birthday_contrib_wan": _wan(bd_amt),
                    "seg_6a_cnt": s6a_base,
                    "seg_6a_buy_cnt": s6a_buy,
                    "seg_6a_repurchase_rate_pct": _pct(s6a_buy, s6a_base),
                    "seg_6a_contrib_wan": _wan(s6a_amt),
                }
            )

        store_rows = _sort_rows(store_rows, flt.sort_by, flt.sort_asc, default_key="member_total")

        result = {
            "meta": ctx["meta"],
            "kpis": kpis,
            "tier_distribution": tier_distribution,
            "duration_distribution": duration_distribution,
            "store_rows": store_rows,
            "caliber_notes": [
                "会员总量取 4104 全量会员（已剥离合计行防翻倍），消费与卡级同比取 4113 当/同期。",
                "消费时长统一将 400 天以上合并为一类「无效 (400天以上)」（与 4302 同源）。",
                "「金卡生日顾客人数」当前 BI 暂无独立交叉数据源，暂无数据（以 — 展示），不做估算推演。",
            ],
        }
        if flt.rule_override is None:
            post_key = (
                "member_structure",
                (self._version_sig(ctx["ver"]),),
                int(ctx["meta"]["rule_id"]),
                str(ctx["meta"]["rule_hash"]),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            self._cache_set(post_key, result)
        return result

    # ------------------------------------------------------------------
    # 第 4 页 · 会员资产
    # ------------------------------------------------------------------
    def _select_ytd_prev_versions(
        self, cur_ver: DatasetVersionORM
    ) -> tuple[str, list[tuple[str, DatasetVersionORM]]]:
        """选出同年 YYYY-01 至 cur_month 之前各自然月的代表完整快照（供批量 SQL YTD 与防陈旧缓存键共用）。"""
        cur_month = (cur_ver.target_month or (cur_ver.period_start[:7] if cur_ver.period_start else "")).strip()
        if not (len(cur_month) == 7 and cur_month[4] == "-" and cur_month[:4].isdigit() and cur_month[5:7].isdigit()):
            return cur_month, []

        year_prefix = cur_month[:4]
        start_month = f"{year_prefix}-01"

        with Session(self.engine) as session:
            versions = (
                session.execute(
                    select(DatasetVersionORM)
                    .where(DatasetVersionORM.status == "ready")
                    .order_by(DatasetVersionORM.created_at.desc())
                )
                .scalars()
                .all()
            )
            ok_counts_rows = session.execute(
                select(DatasetFileORM.version_id, func.count(DatasetFileORM.id))
                .where(DatasetFileORM.parse_status == "ok")
                .group_by(DatasetFileORM.version_id)
            ).all()
            ok_count_map = {str(vid): int(cnt or 0) for vid, cnt in ok_counts_rows}
            for v in versions:
                session.expunge(v)

        by_month: dict[str, list[DatasetVersionORM]] = defaultdict(list)
        for v in versions:
            mkey = (v.target_month or (v.period_start[:7] if v.period_start else "")).strip()
            if len(mkey) == 7 and mkey[4] == "-":
                by_month[mkey].append(v)

        has_any_complete_month = any(
            ok_count_map.get(v.version_id, 0) >= EXPECTED_REPORT_COUNT
            for vlist in by_month.values()
            for v in vlist
        )

        selected: list[tuple[str, DatasetVersionORM]] = []
        for mkey in sorted(by_month.keys()):
            if not (start_month <= mkey < cur_month):
                continue
            cands = by_month[mkey]
            if has_any_complete_month:
                eligible = [
                    v
                    for v in cands
                    if v.is_active or ok_count_map.get(v.version_id, 0) >= EXPECTED_REPORT_COUNT
                ]
                if not eligible:
                    continue
                cands = eligible
            cands_sorted = sorted(
                cands,
                key=lambda v: (
                    1 if v.is_active else 0,
                    1 if ok_count_map.get(v.version_id, 0) >= EXPECTED_REPORT_COUNT else 0,
                    ok_count_map.get(v.version_id, 0),
                    (v.period_end or "").strip(),
                    v.created_at.isoformat() if v.created_at else "",
                ),
                reverse=True,
            )
            selected.append((mkey, cands_sorted[0]))
        return cur_month, selected

    def _compute_ytd_recharge_pickup(
        self,
        *,
        cur_ver: DatasetVersionORM,
        cur_recharge_yuan: Decimal,
        cur_pickup_yuan: Decimal,
        flt: DashboardFilter,
        rule: RuleProfileConfig,
        persisted_rule: RuleProfileConfig | None = None,
        preselected: tuple[str, list[tuple[str, DatasetVersionORM]]] | None = None,
    ) -> dict[str, Any]:
        """R10.7 · 批量 SQL 聚合同年 YYYY-01 至当前月的年度累计储值充值与提货消费（2 次 IN 查询，Decimal 精算，严格行级隔离）。"""
        cur_month, prev_pairs = preselected if preselected is not None else self._select_ytd_prev_versions(cur_ver)
        if not (len(cur_month) == 7 and cur_month[4] == "-" and cur_month[:4].isdigit() and cur_month[5:7].isdigit()):
            return {
                "recharge_ytd_yuan": cur_recharge_yuan,
                "pickup_ytd_yuan": cur_pickup_yuan,
                "ytd_months": [cur_month] if cur_month else [],
                "ytd_month_count": 1,
            }

        ytd_recharge = cur_recharge_yuan
        ytd_pickup = cur_pickup_yuan
        included_months: list[str] = [cur_month]

        if not prev_pairs:
            return {
                "recharge_ytd_yuan": ytd_recharge,
                "pickup_ytd_yuan": ytd_pickup,
                "ytd_months": included_months,
                "ytd_month_count": 1,
            }

        prev_vids = [rep.version_id for _m, rep in prev_pairs]
        with Session(self.engine) as session:
            mat_rows = session.execute(
                select(DimStoreORM.version_id, func.count(DimStoreORM.id))
                .where(DimStoreORM.version_id.in_(prev_vids))
                .group_by(DimStoreORM.version_id)
            ).all()
        mat_set = {str(vid) for vid, cnt in mat_rows if int(cnt or 0) > 0}
        valid_pairs: list[tuple[str, DatasetVersionORM]] = []
        for mkey, rep in prev_pairs:
            if rep.version_id not in mat_set:
                try:
                    self.etl.materialize_version(rep.version_id)
                except Exception:
                    continue
            valid_pairs.append((mkey, rep))

        if valid_pairs:
            valid_vids = [rep.version_id for _m, rep in valid_pairs]
            with Session(self.engine) as session:
                all_dims = session.execute(
                    select(DimStoreORM).where(DimStoreORM.version_id.in_(valid_vids))
                ).scalars().all()
                all_monthlies = session.execute(
                    select(FactStoreMonthlyORM).where(FactStoreMonthlyORM.version_id.in_(valid_vids))
                ).scalars().all()
            dims_by_ver: dict[str, list[DimStoreORM]] = defaultdict(list)
            for d in all_dims:
                dims_by_ver[d.version_id].append(d)
            monthlies_by_ver: dict[str, list[FactStoreMonthlyORM]] = defaultdict(list)
            for m in all_monthlies:
                monthlies_by_ver[m.version_id].append(m)

            for mkey, rep in valid_pairs:
                vid = rep.version_id
                if vid not in dims_by_ver:
                    continue
                _scoped, m_stores, _tbl, _is_full = self._resolve_and_filter_stores(
                    dims_by_ver[vid],
                    monthlies_by_ver.get(vid, ()),
                    rule=rule,
                    persisted_rule=persisted_rule,
                    flt=flt,
                )
                ytd_recharge += sum((s.recharge_principal_yuan for s in m_stores), ZERO)
                ytd_pickup += sum((self._pickup_of(s, rule) for s in m_stores), ZERO)
                included_months.append(mkey)

        included_months.sort()
        return {
            "recharge_ytd_yuan": ytd_recharge,
            "pickup_ytd_yuan": ytd_pickup,
            "ytd_months": included_months,
            "ytd_month_count": len(included_months),
        }

    def get_member_assets(self, flt: DashboardFilter, *, _include_ytd: bool = True) -> dict[str, Any]:
        ytd_preselected: tuple[str, list[tuple[str, DatasetVersionORM]]] | None = None
        if flt.rule_override is None:
            ver_pre = self._resolve_version(flt.version_id)
            rid_pre, _rname_pre, rule_pre = self.rule_store.get_active_profile()
            ver_sigs: list[tuple[str, str, str, str, str]] = [self._version_sig(ver_pre)]
            if _include_ytd:
                ytd_preselected = self._select_ytd_prev_versions(ver_pre)
                for _m, rep in ytd_preselected[1]:
                    ver_sigs.append(self._version_sig(rep))
            cache_key = (
                "member_assets" if _include_ytd else "member_assets_noytd",
                tuple(ver_sigs),
                rid_pre,
                rule_pre.compute_rule_hash(),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        ctx = self._load_context(flt, load_daily=False, load_segments=True)
        rule: RuleProfileConfig = ctx["rule"]
        persisted_rule: RuleProfileConfig | None = None
        if flt.rule_override is not None and any(s and s.strip() for s in flt.scope_supervisors):
            _, _, persisted_rule = self.rule_store.get_active_profile()
        stores: list[_ResolvedStore] = ctx["filtered"]
        table_stores: list[_ResolvedStore] = ctx["table_stores"]
        seg_by_store = ctx["seg_by_store"]
        is_full: bool = ctx["is_full_region"]
        ab = ctx["area_baselines"]

        # 兼容 R08 之前的旧已物化快照：按需快速补刷 bi_4411_current 券核销切片
        has_coupon_seg = any(
            st == "coupon_4411" for smap in seg_by_store.values() for (st, _sk) in smap.keys()
        )
        if not has_coupon_seg:
            inserted_c = self.etl.ensure_coupon_4411_materialized(ctx["ver"].version_id)
            if inserted_c > 0:
                with Session(self.engine) as session:
                    c_rows = session.execute(
                        select(FactMemberSegmentORM).where(
                            FactMemberSegmentORM.version_id == ctx["ver"].version_id,
                            FactMemberSegmentORM.segment_type == "coupon_4411",
                        )
                    ).scalars().all()
                for sg in c_rows:
                    seg_by_store[sg.store_name][("coupon_4411", sg.segment_key)] = sg
                ctx["ver"] = self._resolve_version(ctx["ver"].version_id)

        # R10.5: 按需补刷可选扩展表 bi_4409_current 券发放核销切片（旧 24 表快照无此文件时静默跳过零报错）
        has_4409_seg = any(
            st == "coupon_4409" for smap in seg_by_store.values() for (st, _sk) in smap.keys()
        )
        if not has_4409_seg:
            inserted_4409 = self.etl.ensure_coupon_4409_materialized(ctx["ver"].version_id)
            if inserted_4409 > 0:
                with Session(self.engine) as session:
                    c4409_rows = session.execute(
                        select(FactMemberSegmentORM).where(
                            FactMemberSegmentORM.version_id == ctx["ver"].version_id,
                            FactMemberSegmentORM.segment_type.in_(("coupon_4409", "coupon_4409_amt")),
                        )
                    ).scalars().all()
                for sg in c4409_rows:
                    seg_by_store[sg.store_name][(sg.segment_type, sg.segment_key)] = sg
                ctx["ver"] = self._resolve_version(ctx["ver"].version_id)

        recharge_yuan = sum((s.recharge_principal_yuan for s in stores), ZERO)
        if is_full and ab.get("area_recharge_prior_yuan") is not None:
            recharge_prior_yuan = _d(ab["area_recharge_prior_yuan"])
        else:
            recharge_prior_yuan = sum((s.recharge_prior_yuan for s in stores), ZERO)

        pickup_yuan = sum((self._pickup_of(s, rule) for s in stores), ZERO)

        if _include_ytd:
            ytd_info = self._compute_ytd_recharge_pickup(
                cur_ver=ctx["ver"],
                cur_recharge_yuan=recharge_yuan,
                cur_pickup_yuan=pickup_yuan,
                flt=flt,
                rule=rule,
                persisted_rule=persisted_rule,
                preselected=ytd_preselected,
            )
        else:
            cur_m = (ctx["ver"].target_month or (ctx["ver"].period_start[:7] if ctx["ver"].period_start else "")).strip()
            ytd_info = {
                "recharge_ytd_yuan": recharge_yuan,
                "pickup_ytd_yuan": pickup_yuan,
                "ytd_months": [cur_m] if cur_m else [],
                "ytd_month_count": 1,
            }

        if is_full and ab.get("area_balance_principal_yuan") is not None:
            balance_yuan = _d(ab["area_balance_principal_yuan"])
        else:
            balance_yuan = sum((s.stored_balance_yuan for s in stores), ZERO)

        pts_gain = sum(s.points_gain for s in stores)
        pts_used = sum(s.points_used for s in stores)
        pts_total_deduct = sum(s.points_total_deduct for s in stores)
        pts_num = pts_total_deduct if rule.caliber.points_digestion_mode == "total_deduct_over_gain" else pts_used

        gift_open = sum(s.gift_opening_stock for s in stores)
        gift_close = sum(s.gift_closing_stock for s in stores)
        gift_redeemed = sum(s.gift_redeemed_cnt for s in stores)
        gift_orders = sum(s.gift_order_cnt for s in stores)
        gift_driven_4406 = sum((s.gift_driven_sales_yuan for s in stores), ZERO)

        gift_net_orders = 0
        g4407_all_rec = 0
        g4407_all_buy = 0
        g4407_all_drv = ZERO
        g4407_gp_rec = 0
        g4407_gp_buy = 0
        g4407_gp_drv = ZERO

        coupon_buckets: dict[str, dict[str, Any]] = {}
        coupon_active_stores: set[str] = set()
        issuance_buckets: dict[str, dict[str, Any]] = {}
        issuance_active_stores: set[str] = set()

        for s in stores:
            smap = seg_by_store.get(s.store_name, {})
            ga = smap.get(("gift_4407", "all"))
            if ga is not None:
                g4407_all_rec += int(ga.member_cnt)
                g4407_all_buy += int(ga.buyer_cnt)
                g4407_all_drv += _d(ga.contrib_yuan)
                gift_net_orders += int(ga.prior_member_cnt)
            gg = smap.get(("gift_4407", "gold_plus"))
            if gg is not None:
                g4407_gp_rec += int(gg.member_cnt)
                g4407_gp_buy += int(gg.buyer_cnt)
                g4407_gp_drv += _d(gg.contrib_yuan)
            for (seg_t, seg_k), sg in smap.items():
                if seg_t == "coupon_4411":
                    if seg_k not in coupon_buckets:
                        coupon_buckets[seg_k] = {
                            "redeemed_cnt": 0,
                            "coupon_yuan": ZERO,
                            "driven_yuan": ZERO,
                            "prior_redeemed_cnt": 0,
                            "prior_coupon_yuan": ZERO,
                            "prior_driven_yuan": ZERO,
                        }
                    cb = coupon_buckets[seg_k]
                    rc = int(sg.member_cnt)
                    cb["redeemed_cnt"] += rc
                    cb["coupon_yuan"] += Decimal(int(sg.buyer_cnt)) / HUNDRED
                    cb["driven_yuan"] += _d(sg.contrib_yuan)
                    cb["prior_redeemed_cnt"] += int(sg.prior_member_cnt)
                    cb["prior_coupon_yuan"] += Decimal(int(sg.prior_buyer_cnt)) / HUNDRED
                    cb["prior_driven_yuan"] += _d(sg.prior_contrib_yuan)
                    if rc > 0:
                        coupon_active_stores.add(s.store_name)
                elif seg_t in ("coupon_4409", "coupon_4409_amt"):
                    if seg_k not in issuance_buckets:
                        issuance_buckets[seg_k] = {
                            "issued_cnt": 0,
                            "issued_yuan": ZERO,
                            "redeemed_cnt": 0,
                            "coupon_yuan": ZERO,
                            "driven_yuan": ZERO,
                            "prior_issued_cnt": 0,
                            "prior_redeemed_cnt": 0,
                            "prior_driven_yuan": ZERO,
                        }
                    ib = issuance_buckets[seg_k]
                    if seg_t == "coupon_4409":
                        ic = int(sg.member_cnt)
                        rc2 = int(sg.buyer_cnt)
                        ib["issued_cnt"] += ic
                        ib["redeemed_cnt"] += rc2
                        ib["driven_yuan"] += _d(sg.contrib_yuan)
                        ib["prior_issued_cnt"] += int(sg.prior_member_cnt)
                        ib["prior_redeemed_cnt"] += int(sg.prior_buyer_cnt)
                        ib["prior_driven_yuan"] += _d(sg.prior_contrib_yuan)
                        if ic > 0 or rc2 > 0:
                            issuance_active_stores.add(s.store_name)
                    else:
                        ib["coupon_yuan"] += _d(sg.contrib_yuan)
                        ib["issued_yuan"] += _d(sg.prior_contrib_yuan)

        kpis = {
            "recharge": {
                "amount_wan": _wan(recharge_yuan),
                "amount_yuan": _q2_str(recharge_yuan),
                "prior_amount_wan": _wan(recharge_prior_yuan),
                "yoy_pct": _yoy_pct(recharge_yuan, recharge_prior_yuan),
                "ytd_wan": _wan(ytd_info["recharge_ytd_yuan"]),
                "ytd_yuan": _q2_str(ytd_info["recharge_ytd_yuan"]),
                "ytd_month_count": ytd_info["ytd_month_count"],
                "ytd_months": ytd_info["ytd_months"],
                "source": "4404_principal",
            },
            "pickup": {
                "amount_wan": _wan(pickup_yuan),
                "amount_yuan": _q2_str(pickup_yuan),
                "ratio_to_recharge_pct": _pct(pickup_yuan, recharge_yuan),
                "ytd_wan": _wan(ytd_info["pickup_ytd_yuan"]),
                "ytd_yuan": _q2_str(ytd_info["pickup_ytd_yuan"]),
                "ytd_month_count": ytd_info["ytd_month_count"],
                "ytd_months": ytd_info["ytd_months"],
                "source": rule.caliber.recharge_pickup_source,
            },
            "stored_balance": {
                "amount_wan": _wan(balance_yuan),
                "amount_yuan": _q2_str(balance_yuan),
                "net_recharge_minus_pickup_wan": _wan(recharge_yuan - pickup_yuan),
                "source": "4404_principal",
            },
            "points_gain": {
                "points": pts_gain,
                "points_wan": _pts_wan(pts_gain),
            },
            "points_used": {
                "points": pts_used,
                "points_wan": _pts_wan(pts_used),
                "total_deduct_points": pts_total_deduct,
                "total_deduct_wan": _pts_wan(pts_total_deduct),
            },
            "points_digestion": {
                "rate_pct": _pct(pts_num, pts_gain),
                "mode": rule.caliber.points_digestion_mode,
                "formula_note": "消化积分 ÷ 新增积分（不计期初积分）",
            },
        }

        # R10.5 · 4409 券发放与核销效率汇总（汇总后现算核销率与同比，除零安全返回 None）
        tot_4409_iss = sum(b["issued_cnt"] for b in issuance_buckets.values())
        tot_4409_red = sum(b["redeemed_cnt"] for b in issuance_buckets.values())
        tot_4409_piss = sum(b["prior_issued_cnt"] for b in issuance_buckets.values())
        tot_4409_pred = sum(b["prior_redeemed_cnt"] for b in issuance_buckets.values())
        tot_4409_iss_yuan = sum((b["issued_yuan"] for b in issuance_buckets.values()), ZERO)
        tot_4409_cpn_yuan = sum((b["coupon_yuan"] for b in issuance_buckets.values()), ZERO)
        tot_4409_drv_yuan = sum((b["driven_yuan"] for b in issuance_buckets.values()), ZERO)
        tot_4409_pdrv_yuan = sum((b["prior_driven_yuan"] for b in issuance_buckets.values()), ZERO)

        cur_4409_rate = _pct(tot_4409_red, tot_4409_iss)
        pri_4409_rate = _pct(tot_4409_pred, tot_4409_piss)
        rate_4409_diff_pp = (
            float(_q2(Decimal(str(cur_4409_rate)) - Decimal(str(pri_4409_rate))))
            if (cur_4409_rate is not None and pri_4409_rate is not None)
            else None
        )

        issuance_categories: list[dict[str, Any]] = []
        for cat, b in sorted(
            issuance_buckets.items(),
            key=lambda kv: (kv[1]["driven_yuan"], kv[1]["issued_cnt"], kv[1]["redeemed_cnt"], kv[0]),
            reverse=True,
        ):
            issuance_categories.append(
                {
                    "category": cat,
                    "issued_cnt": b["issued_cnt"],
                    "issued_amount_wan": _wan(b["issued_yuan"]),
                    "redeemed_cnt": b["redeemed_cnt"],
                    "redemption_rate_pct": _pct(b["redeemed_cnt"], b["issued_cnt"]),
                    "coupon_amount_wan": _wan(b["coupon_yuan"]),
                    "driven_sales_wan": _wan(b["driven_yuan"]),
                    "prior_issued_cnt": b["prior_issued_cnt"],
                    "prior_redeemed_cnt": b["prior_redeemed_cnt"],
                    "prior_redemption_rate_pct": _pct(b["prior_redeemed_cnt"], b["prior_issued_cnt"]),
                    "prior_driven_sales_wan": _wan(b["prior_driven_yuan"]),
                    "driven_yoy_pct": _yoy_pct(b["driven_yuan"], b["prior_driven_yuan"]),
                }
            )

        coupon_issuance = {
            "has_data": bool(issuance_categories),
            "source": "4409",
            "active_store_cnt": len(issuance_active_stores),
            "issued_cnt": tot_4409_iss,
            "issued_amount_wan": _wan(tot_4409_iss_yuan),
            "redeemed_cnt": tot_4409_red,
            "redemption_rate_pct": cur_4409_rate,
            "coupon_amount_wan": _wan(tot_4409_cpn_yuan),
            "driven_sales_wan": _wan(tot_4409_drv_yuan),
            "prior_issued_cnt": tot_4409_piss,
            "prior_redeemed_cnt": tot_4409_pred,
            "prior_redemption_rate_pct": pri_4409_rate,
            "redemption_rate_diff_pp": rate_4409_diff_pp,
            "prior_driven_sales_wan": _wan(tot_4409_pdrv_yuan),
            "issued_yoy_pct": _yoy_pct(tot_4409_iss, tot_4409_piss),
            "redeemed_yoy_pct": _yoy_pct(tot_4409_red, tot_4409_pred),
            "driven_yoy_pct": _yoy_pct(tot_4409_drv_yuan, tot_4409_pdrv_yuan),
            "categories": issuance_categories,
        }

        gift_redemption = {
            "opening_stock": gift_open,
            "closing_stock": gift_close,
            "redeemed_cnt": gift_redeemed,
            "gift_order_cnt": gift_orders,
            "store_net_order_cnt": gift_net_orders,
            "gift_order_rate_pct": _pct(gift_orders, gift_net_orders),
            "recipient_cnt": g4407_all_rec,
            "buyer_cnt": g4407_all_buy,
            "conversion_rate_pct": _pct(g4407_all_buy, g4407_all_rec),
            "driven_sales_wan": _wan(gift_driven_4406 if gift_driven_4406 != ZERO else g4407_all_drv),
            "source": "4406/4407",
        }

        gold_birthday_gift = {
            "is_reference_caliber": True,
            "reference_label": "金卡+礼品参考（BI 暂无单独生日礼品维度）",
            "recipient_cnt": g4407_gp_rec,
            "buyer_cnt": g4407_gp_buy,
            "conversion_rate_pct": _pct(g4407_gp_buy, g4407_gp_rec),
            "driven_sales_wan": _wan(g4407_gp_drv),
            "source": "4407_gold_plus",
        }

        tot_c_red = sum(b["redeemed_cnt"] for b in coupon_buckets.values())
        tot_c_pred = sum(b["prior_redeemed_cnt"] for b in coupon_buckets.values())
        tot_c_amt = sum((b["coupon_yuan"] for b in coupon_buckets.values()), ZERO)
        tot_c_pamt = sum((b["prior_coupon_yuan"] for b in coupon_buckets.values()), ZERO)
        tot_c_drv = sum((b["driven_yuan"] for b in coupon_buckets.values()), ZERO)
        tot_c_pdrv = sum((b["prior_driven_yuan"] for b in coupon_buckets.values()), ZERO)

        coupon_categories: list[dict[str, Any]] = []
        for cat, b in sorted(
            coupon_buckets.items(),
            key=lambda kv: (kv[1]["driven_yuan"], kv[1]["redeemed_cnt"], kv[0]),
            reverse=True,
        ):
            coupon_categories.append(
                {
                    "category": cat,
                    "redeemed_cnt": b["redeemed_cnt"],
                    "prior_redeemed_cnt": b["prior_redeemed_cnt"],
                    "redeemed_share_pct": _pct(b["redeemed_cnt"], tot_c_red),
                    "redeemed_yoy_pct": _yoy_pct(b["redeemed_cnt"], b["prior_redeemed_cnt"]),
                    "coupon_amount_wan": _wan(b["coupon_yuan"]),
                    "driven_sales_wan": _wan(b["driven_yuan"]),
                    "prior_driven_sales_wan": _wan(b["prior_driven_yuan"]),
                    "driven_share_pct": _pct(b["driven_yuan"], tot_c_drv),
                    "driven_yoy_pct": _yoy_pct(b["driven_yuan"], b["prior_driven_yuan"]),
                    "leverage_ratio": _ratio_2(b["driven_yuan"], b["coupon_yuan"]),
                }
            )

        coupon_redemption = {
            "has_data": bool(coupon_categories),
            "source": "4411",
            "active_store_cnt": len(coupon_active_stores),
            "total_redeemed_cnt": tot_c_red,
            "prior_total_redeemed_cnt": tot_c_pred,
            "redeemed_yoy_pct": _yoy_pct(tot_c_red, tot_c_pred),
            "total_coupon_amount_wan": _wan(tot_c_amt),
            "prior_coupon_amount_wan": _wan(tot_c_pamt),
            "total_driven_sales_wan": _wan(tot_c_drv),
            "prior_driven_sales_wan": _wan(tot_c_pdrv),
            "driven_sales_yoy_pct": _yoy_pct(tot_c_drv, tot_c_pdrv),
            "leverage_ratio": _ratio_2(tot_c_drv, tot_c_amt),
            "categories": coupon_categories,
        }

        store_rows: list[dict[str, Any]] = []
        for s in table_stores:
            smap = seg_by_store.get(s.store_name, {})
            ga = smap.get(("gift_4407", "all"))
            net_ord = int(ga.prior_member_cnt) if ga is not None else 0
            p_num = s.points_total_deduct if rule.caliber.points_digestion_mode == "total_deduct_over_gain" else s.points_used
            store_rows.append(
                {
                    "store_name": s.store_name,
                    "supervisor": s.supervisor,
                    "recharge_wan": _wan(s.recharge_principal_yuan),
                    "pickup_wan": _wan(self._pickup_of(s, rule)),
                    "stored_balance_wan": _wan(s.stored_balance_yuan),
                    "points_gain_wan": _pts_wan(s.points_gain),
                    "points_used_wan": _pts_wan(s.points_used),
                    "points_digestion_rate_pct": _pct(p_num, s.points_gain),
                    "gift_opening_stock": s.gift_opening_stock,
                    "gift_closing_stock": s.gift_closing_stock,
                    "gift_redeemed_cnt": s.gift_redeemed_cnt,
                    "gift_usage_rate_pct": _pct(s.gift_order_cnt, net_ord),
                    "gift_driven_sales_wan": _wan(s.gift_driven_sales_yuan),
                }
            )

        store_rows = _sort_rows(store_rows, flt.sort_by, flt.sort_asc, default_key="recharge_wan")

        result = {
            "meta": ctx["meta"],
            "kpis": kpis,
            "coupon_issuance": coupon_issuance,
            "gift_redemption": gift_redemption,
            "gold_birthday_gift": gold_birthday_gift,
            "coupon_redemption": coupon_redemption,
            "store_rows": store_rows,
            "caliber_notes": [
                "储值充值取 4404 本金账户，提货消费默认取 POS 本金消费（支持切换 CS 卡），储值余额取 4404 余额表；年度累计按库内同年 01 月至当前月各月代表完整快照精确累加。",
                "积分消化率统一执行「消化积分 ÷ 新增积分」（不再使用期初积分）。",
                "券发放与核销效率取 4409 开发门店及券类别报表（可选扩展表），核销率按「核销数量 ÷ 发券数量」汇总后现算。",
                "礼品核销取 4406/4407（已物理剥离「整体 - 汇总」末行防翻倍）；金卡生日礼品板块明确标注为金卡+整体领礼参考口径。",
                "券核销统计取 4411 门店及券类别报表，撬动倍数按「带动销售额 ÷ 用券金额」汇总后现算。",
            ],
        }
        if flt.rule_override is None:
            ver_sigs_post: list[tuple[str, str, str, str, str]] = [self._version_sig(ctx["ver"])]
            if _include_ytd and ytd_preselected is not None:
                for _m, rep in ytd_preselected[1]:
                    ver_sigs_post.append(self._version_sig(rep))
            post_key = (
                "member_assets" if _include_ytd else "member_assets_noytd",
                tuple(ver_sigs_post),
                int(ctx["meta"]["rule_id"]),
                str(ctx["meta"]["rule_hash"]),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            self._cache_set(post_key, result)
        return result

    # ------------------------------------------------------------------
    # 单店四页综合详情（支持单店抽屉与下钻）
    # ------------------------------------------------------------------
    def get_store_detail(self, store_name: str, flt: DashboardFilter) -> dict[str, Any]:
        ctx = self._load_context(
            DashboardFilter(
                version_id=flt.version_id,
                scope_supervisors=flt.scope_supervisors,
                rule_override=flt.rule_override,
            ),
            load_daily=True,
            load_segments=True,
        )
        rule: RuleProfileConfig = ctx["rule"]
        target = next((s for s in ctx["scoped_stores"] if s.store_name == store_name), None)
        if target is None:
            raise MetricsNotFoundError(f"Store not found or out of scope: {store_name}")

        smap = ctx["seg_by_store"].get(store_name, {})
        spri = self._prior_sales_of(target, rule)
        mall_total = target.eeka_mall_sales_yuan + target.brand_mall_sales_yuan
        inv_t, inv_d = self._ec_invite_of(store_name, target, ctx["seg_by_store"], rule)
        exec_t = target.ec_moment_target_cnt + target.ec_chat_target_cnt
        exec_d = target.ec_moment_done_cnt + target.ec_chat_done_cnt
        ga = smap.get(("gift_4407", "all"))
        net_ord = int(ga.prior_member_cnt) if ga else 0

        tiers = []
        tot_mem = 0
        for t in CARD_TIERS:
            sg = smap.get(("card_tier", t))
            mc = int(sg.member_cnt) if sg else 0
            tot_mem += mc
            tiers.append(
                {
                    "tier": t,
                    "member_cnt": mc,
                    "buyer_cnt": int(sg.buyer_cnt) if sg else 0,
                    "contrib_wan": _wan(_d(sg.contrib_yuan)) if sg else 0.0,
                    "yoy_pct": _yoy_pct(_d(sg.contrib_yuan), _d(sg.prior_contrib_yuan)) if sg else None,
                }
            )

        durations = []
        for dk in DURATION_KEYS:
            sg = smap.get(("duration", dk))
            durations.append(
                {
                    "bucket": dk,
                    "label": DURATION_LABELS[dk],
                    "member_cnt": int(sg.member_cnt) if sg else 0,
                    "buyer_cnt": int(sg.buyer_cnt) if sg else 0,
                    "contrib_wan": _wan(_d(sg.contrib_yuan)) if sg else 0.0,
                }
            )

        wecom_mode = rule.caliber.wecom_mode
        wecom_active_cnt = target.wecom_added_period_cnt if wecom_mode == "period_new" else target.wecom_added_cum_cnt
        pts_mode = rule.caliber.points_digestion_mode
        pts_num = target.points_total_deduct if pts_mode == "total_deduct_over_gain" else target.points_used

        return {
            "meta": ctx["meta"],
            "profile": {
                "store_name": target.store_name,
                "store_code": target.store_code,
                "supervisor": target.supervisor,
                "line": target.line,
                "brand": target.brand,
                "brand_label": rule.brand_labels.get(target.brand, target.brand),
                "biz_type": target.biz_type,
                "store_level": target.store_level,
                "is_closed": target.is_closed,
            },
            "overview": {
                "sales_wan": _wan(target.sales_yuan),
                "target_wan": _wan(target.target_yuan),
                "completion_rate_pct": _pct(target.sales_yuan, target.target_yuan),
                "prior_wan": _wan(spri),
                "yoy_pct": _yoy_pct(target.sales_yuan, spri),
                "atv_yuan": _ratio_2(target.sales_yuan, target.orders_cnt),
                "upt": _ratio_2(target.units_cnt, target.orders_cnt),
                "big_order_cnt": target.big_order_cnt,
                "four_plus_rate_pct": _pct(target.four_plus_order_cnt, target.orders_cnt),
            },
            "online": {
                "mall_total_wan": _wan(mall_total),
                "mall_share_pct": _pct(mall_total, target.sales_yuan),
                "eeka_mall_wan": _wan(target.eeka_mall_sales_yuan),
                "brand_mall_wan": _wan(target.brand_mall_sales_yuan),
                "new_member_paid_cnt": target.new_member_paid_cnt,
                "wecom_mode": wecom_mode,
                "wecom_added_cum_cnt": target.wecom_added_cum_cnt,
                "wecom_added_period_cnt": target.wecom_added_period_cnt,
                "wecom_added_active_cnt": wecom_active_cnt,
                "wecom_cum_rate_pct": _pct(target.wecom_added_cum_cnt, target.new_member_paid_cnt),
                "wecom_period_rate_pct": _pct(target.wecom_added_period_cnt, target.new_member_paid_cnt),
                "wecom_active_rate_pct": _pct(wecom_active_cnt, target.new_member_paid_cnt),
                "exec_rate_pct": _pct(exec_d, exec_t),
                "invite_rate_pct": _pct(inv_d, inv_t),
            },
            "members": {
                "total_members": tot_mem,
                "tiers": tiers,
                "durations": durations,
            },
            "assets": {
                "recharge_wan": _wan(target.recharge_principal_yuan),
                "pickup_wan": _wan(self._pickup_of(target, rule)),
                "stored_balance_wan": _wan(target.stored_balance_yuan),
                "points_gain_wan": _pts_wan(target.points_gain),
                "points_used_wan": _pts_wan(target.points_used),
                "points_total_deduct_wan": _pts_wan(target.points_total_deduct),
                "points_digestion_mode": pts_mode,
                "points_digestion_rate_pct": _pct(pts_num, target.points_gain),
                "gift_redeemed_cnt": target.gift_redeemed_cnt,
                "gift_usage_rate_pct": _pct(target.gift_order_cnt, net_ord),
                "gift_driven_sales_wan": _wan(target.gift_driven_sales_yuan),
            },
            "daily_trend": self._build_daily_trend(ctx["daily_rows"], {store_name}),
        }

    # ------------------------------------------------------------------
    # R05 · 门店原始/生效维度清单与自助规则实时试算对比（不写库、零重读）
    # ------------------------------------------------------------------
    def list_store_dimensions(
        self,
        *,
        version_id: str | None = None,
        scope_supervisors: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        ver = self._resolve_version(version_id)
        if not self.etl.is_materialized(ver.version_id):
            self.etl.materialize_version(ver.version_id)
            ver = self._resolve_version(ver.version_id)

        rule_id, rule_name, rule = self.rule_store.get_active_profile()
        recon = json.loads(ver.reconciliation_json or "{}")
        ab = recon.get("area_baselines") or {}
        scope_set = {s.strip() for s in scope_supervisors if s and s.strip()}

        with Session(self.engine) as session:
            dims = session.execute(
                select(DimStoreORM).where(DimStoreORM.version_id == ver.version_id)
            ).scalars().all()
            monthlies = session.execute(
                select(FactStoreMonthlyORM).where(FactStoreMonthlyORM.version_id == ver.version_id)
            ).scalars().all()

        monthly_map = {m.store_name: m for m in monthlies}
        rows: list[dict[str, Any]] = []
        sup_set: set[str] = set()

        for d in dims:
            m = monthly_map.get(d.store_name)
            ov = rule.store_overrides.get(d.store_name)
            eff_sup = (ov.supervisor if ov and ov.supervisor is not None else d.supervisor) or "未分配"
            if scope_set and eff_sup not in scope_set:
                continue
            raw_brand = d.brand_code or "其它"
            eff_brand = rule.resolve_brand(ov.brand_code if ov and ov.brand_code is not None else raw_brand)
            eff_closed = ov.is_closed if ov and ov.is_closed is not None else bool(d.is_closed)
            if ov and ov.line_name is not None:
                eff_line = ov.line_name.strip() or "其它"
            elif d.line_name:
                eff_line = d.line_name
            elif not eff_closed and eff_brand in rule.line_brand_map:
                eff_line = rule.line_brand_map[eff_brand]
            else:
                eff_line = "其它"
            eff_biz = (ov.biz_type if ov and ov.biz_type is not None else d.biz_type) or "其它"

            if eff_sup and eff_sup != "未分配":
                sup_set.add(eff_sup)
            if d.supervisor and d.supervisor != "未分配":
                sup_set.add(d.supervisor)

            sales_y = _d(m.sales_yuan) if m else ZERO
            target_y = _d(m.target_yuan) if m else ZERO
            rows.append(
                {
                    "store_name": d.store_name,
                    "store_code": d.store_code,
                    "sales_wan": _wan(sales_y),
                    "target_wan": _wan(target_y),
                    "raw_supervisor": d.supervisor or "未分配",
                    "raw_line": d.line_name or "其它",
                    "raw_brand": raw_brand,
                    "raw_biz_type": d.biz_type or "其它",
                    "raw_is_closed": bool(d.is_closed),
                    "effective_supervisor": eff_sup,
                    "effective_line": eff_line,
                    "effective_brand": eff_brand,
                    "effective_biz_type": eff_biz,
                    "effective_is_closed": eff_closed,
                    "has_override": ov is not None,
                    "override": ov.model_dump(mode="json") if ov is not None else None,
                }
            )

        rows.sort(key=lambda r: (r["sales_wan"], r["target_wan"], r["store_name"]), reverse=True)
        return {
            "version_id": ver.version_id,
            "target_month": ver.target_month,
            "rule_id": rule_id,
            "rule_name": rule_name,
            "rule_hash": rule.compute_rule_hash(),
            "store_count": len(rows),
            "overridden_count": sum(1 for r in rows if r["has_override"]),
            "supervisors": sorted(sup_set),
            "lines": list(LINE_ORDER),
            "brands": ["K", "N", "L", "R", "E", "C", "X", "M", "其它"],
            "biz_types": list(BIZ_TYPE_ORDER),
            "ec_all_task_names": list(ab.get("ec_all_task_names") or DEFAULT_CORE_INVITE_TASKS),
            "core_invite_tasks": list(DEFAULT_CORE_INVITE_TASKS),
            "stores": rows,
        }

    def preview_rule_diff(
        self,
        draft_config: RuleProfileConfig,
        *,
        version_id: str | None = None,
        scope_supervisors: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """不落库、不重读 Excel，毫秒级对比「当前生效规则」与「草稿规则」四页 KPI 与排名差异。"""
        base_flt = DashboardFilter(version_id=version_id, scope_supervisors=scope_supervisors)
        draft_flt = DashboardFilter(
            version_id=version_id,
            scope_supervisors=scope_supervisors,
            rule_override=draft_config,
        )

        b_p1 = self.get_overview(base_flt)
        d_p1 = self.get_overview(draft_flt)
        b_p2 = self.get_online_sales(base_flt)
        d_p2 = self.get_online_sales(draft_flt)
        b_p3 = self.get_member_structure(base_flt)
        d_p3 = self.get_member_structure(draft_flt)
        b_p4 = self.get_member_assets(base_flt)
        d_p4 = self.get_member_assets(draft_flt)

        metric_specs: list[tuple[str, str, str, float | int | None, float | int | None, str]] = [
            ("sales_wan", "数据概览", "销售达成", b_p1["kpis"]["sales"]["achieved_wan"], d_p1["kpis"]["sales"]["achieved_wan"], "万元"),
            ("completion_pct", "数据概览", "目标完成率", b_p1["kpis"]["completion"]["rate_pct"], d_p1["kpis"]["completion"]["rate_pct"], "%"),
            ("prior_sales_wan", "数据概览", "同期销售", b_p1["kpis"]["prior_sales"]["prior_wan"], d_p1["kpis"]["prior_sales"]["prior_wan"], "万元"),
            ("sales_yoy_pct", "数据概览", "销售同比", b_p1["kpis"]["sales"]["yoy_pct"], d_p1["kpis"]["sales"]["yoy_pct"], "%"),
            ("mall_sales_wan", "线上销售", "双商城销售额", b_p2["kpis"]["mall_sales"]["total_wan"], d_p2["kpis"]["mall_sales"]["total_wan"], "万元"),
            ("wecom_rate_pct", "线上销售", "企微添加率(主展示)", b_p2["kpis"]["wecom"]["active_rate_pct"], d_p2["kpis"]["wecom"]["active_rate_pct"], "%"),
            ("invite_target_cnt", "线上销售", "邀约维护目标人数", b_p2["kpis"]["invite_maintenance"]["target_cnt"], d_p2["kpis"]["invite_maintenance"]["target_cnt"], "人"),
            ("invite_done_cnt", "线上销售", "邀约已维护人数", b_p2["kpis"]["invite_maintenance"]["done_cnt"], d_p2["kpis"]["invite_maintenance"]["done_cnt"], "人"),
            ("invite_rate_pct", "线上销售", "邀约维护率", b_p2["kpis"]["invite_maintenance"]["rate_pct"], d_p2["kpis"]["invite_maintenance"]["rate_pct"], "%"),
            ("birthday_cnt", "会员结构", "本月生日顾客人数", b_p3["kpis"]["birthday"]["count"], d_p3["kpis"]["birthday"]["count"], "人"),
            ("pickup_wan", "会员资产", "提货消费金额", b_p4["kpis"]["pickup"]["amount_wan"], d_p4["kpis"]["pickup"]["amount_wan"], "万元"),
            ("points_digestion_pct", "会员资产", "积分消化率", b_p4["kpis"]["points_digestion"]["rate_pct"], d_p4["kpis"]["points_digestion"]["rate_pct"], "%"),
        ]

        metrics_diff: list[dict[str, Any]] = []
        for key, page_label, label, before, after, unit in metric_specs:
            delta: float | None = None
            if before is not None and after is not None:
                delta = float(_q2(Decimal(str(after)) - Decimal(str(before))))
            changed = before != after
            metrics_diff.append(
                {
                    "key": key,
                    "page": page_label,
                    "label": label,
                    "before": before,
                    "after": after,
                    "delta": delta,
                    "unit": unit,
                    "changed": changed,
                }
            )

        def _diff_ranking(dim: str) -> list[dict[str, Any]]:
            bm = {x["key"]: x for x in b_p1["rankings"][dim]}
            dm = {x["key"]: x for x in d_p1["rankings"][dim]}
            all_keys = list(dict.fromkeys([x["key"] for x in d_p1["rankings"][dim]] + [x["key"] for x in b_p1["rankings"][dim]]))
            out_list: list[dict[str, Any]] = []
            for k in all_keys:
                bi = bm.get(k)
                di = dm.get(k)
                b_sales = bi["sales_wan"] if bi else 0.0
                d_sales = di["sales_wan"] if di else 0.0
                b_rate = bi["completion_rate_pct"] if bi else None
                d_rate = di["completion_rate_pct"] if di else None
                b_cnt = bi["store_count"] if bi else 0
                d_cnt = di["store_count"] if di else 0
                out_list.append(
                    {
                        "key": k,
                        "label": (di or bi)["label"],
                        "before_sales_wan": b_sales,
                        "after_sales_wan": d_sales,
                        "delta_sales_wan": float(_q2(Decimal(str(d_sales)) - Decimal(str(b_sales)))),
                        "before_rate_pct": b_rate,
                        "after_rate_pct": d_rate,
                        "before_store_count": b_cnt,
                        "after_store_count": d_cnt,
                        "changed": (b_sales != d_sales or b_rate != d_rate or b_cnt != d_cnt),
                    }
                )
            return out_list

        ranking_diffs = {
            "line": _diff_ranking("line"),
            "supervisor": _diff_ranking("supervisor"),
            "brand": _diff_ranking("brand"),
        }

        return {
            "version_id": b_p1["meta"]["version_id"],
            "active_rule_hash": b_p1["meta"]["rule_hash"],
            "draft_rule_hash": draft_config.compute_rule_hash(),
            "changed_metric_count": sum(1 for m in metrics_diff if m["changed"]),
            "overridden_store_count": len(draft_config.store_overrides),
            "metrics": metrics_diff,
            "ranking_diffs": ranking_diffs,
        }

    # ------------------------------------------------------------------
    # R09 · 已知运营负责人名单（供管理员账号权限分配勾选）与跨月趋势对比
    # ------------------------------------------------------------------
    def list_known_supervisors(self) -> list[str]:
        sup_set: set[str] = set()
        try:
            ver = self._resolve_version(None)
            if not self.etl.is_materialized(ver.version_id):
                self.etl.materialize_version(ver.version_id)
            with Session(self.engine) as session:
                dims = session.execute(
                    select(DimStoreORM.supervisor).where(DimStoreORM.version_id == ver.version_id).distinct()
                ).scalars().all()
            for s in dims:
                clean = (s or "").strip()
                if clean and clean != "未分配":
                    sup_set.add(clean)
        except MetricsNotFoundError:
            pass
        _rid, _rname, rule = self.rule_store.get_active_profile()
        for ov in rule.store_overrides.values():
            clean = (ov.supervisor or "").strip()
            if clean and clean != "未分配":
                sup_set.add(clean)
        return sorted(sup_set)

    def get_multi_month_trend(
        self,
        flt: DashboardFilter,
        *,
        months: Sequence[str] = (),
    ) -> dict[str, Any]:
        """R09 / R10.7 · 批量 SQL 跨月历史快照确定性趋势对比（3 次 IN 查询，零每日流水扫描，Decimal 现算环比 MoM 与同比 YoY）。"""
        with Session(self.engine) as session:
            versions = (
                session.execute(
                    select(DatasetVersionORM)
                    .where(DatasetVersionORM.status == "ready")
                    .order_by(DatasetVersionORM.created_at.desc())
                )
                .scalars()
                .all()
            )
            ok_counts_rows = session.execute(
                select(DatasetFileORM.version_id, func.count(DatasetFileORM.id))
                .where(DatasetFileORM.parse_status == "ok")
                .group_by(DatasetFileORM.version_id)
            ).all()
            ok_count_map = {str(vid): int(cnt or 0) for vid, cnt in ok_counts_rows}
            for v in versions:
                session.expunge(v)

        if not versions:
            raise MetricsNotFoundError("No ready dataset version available")

        by_month: dict[str, list[DatasetVersionORM]] = defaultdict(list)
        for v in versions:
            mkey = (v.target_month or (v.period_start[:7] if v.period_start else "")).strip()
            if len(mkey) == 7 and mkey[4] == "-":
                by_month[mkey].append(v)

        if not by_month:
            v0 = versions[0]
            fallback_m = (v0.target_month or "current").strip() or "current"
            by_month[fallback_m] = [v0]

        has_any_complete_month = any(
            ok_count_map.get(v.version_id, 0) >= EXPECTED_REPORT_COUNT
            for vlist in by_month.values()
            for v in vlist
        )

        rep_by_month: dict[str, DatasetVersionORM] = {}
        available_months: list[dict[str, Any]] = []
        for mkey in sorted(by_month.keys()):
            cands = by_month[mkey]
            if has_any_complete_month:
                eligible = [
                    v
                    for v in cands
                    if v.is_active or ok_count_map.get(v.version_id, 0) >= EXPECTED_REPORT_COUNT
                ]
                if not eligible:
                    continue
                cands = eligible
            cands_sorted = sorted(
                cands,
                key=lambda v: (
                    1 if v.is_active else 0,
                    1 if ok_count_map.get(v.version_id, 0) >= EXPECTED_REPORT_COUNT else 0,
                    ok_count_map.get(v.version_id, 0),
                    (v.period_end or "").strip(),
                    v.created_at.isoformat() if v.created_at else "",
                ),
                reverse=True,
            )
            best = cands_sorted[0]
            rep_by_month[mkey] = best
            available_months.append(
                {
                    "month": mkey,
                    "version_id": best.version_id,
                    "title": best.title,
                    "period_start": best.period_start,
                    "period_end": best.period_end,
                    "is_active": bool(best.is_active),
                    "parsed_ok_count": ok_count_map.get(best.version_id, 0),
                }
            )

        requested = [m.strip() for m in months if m and m.strip() in rep_by_month]
        if requested:
            selected_months = sorted(dict.fromkeys(requested))
        else:
            # R10.7: 默认返回全量可用月份，供前端多选下拉本地秒级裁剪重算；仍完全兼容显式 ?months= 参数
            selected_months = sorted(rep_by_month.keys())

        rule_id, _rule_name, rule, persisted_rule = self._resolve_rule_for_filter(flt)
        selected_vids = [rep_by_month[m].version_id for m in selected_months]

        # 防陈旧 LRU 缓存命中检测（基于各选定月份版本签名 + 规则哈希 + 筛选 + 行级范围）
        if flt.rule_override is None:
            ver_sigs = tuple(self._version_sig(rep_by_month[m]) for m in selected_months)
            cache_key = (
                "multi_month_trend",
                ver_sigs,
                rule_id,
                rule.compute_rule_hash(),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        # 1. 一次性校验已物化状态，仅对极少数未物化版本按需补物化
        with Session(self.engine) as session:
            mat_rows = session.execute(
                select(DimStoreORM.version_id, func.count(DimStoreORM.id))
                .where(DimStoreORM.version_id.in_(selected_vids))
                .group_by(DimStoreORM.version_id)
            ).all()
        mat_set = {str(vid) for vid, cnt in mat_rows if int(cnt or 0) > 0}
        for mkey in selected_months:
            rep = rep_by_month[mkey]
            if rep.version_id not in mat_set:
                self.etl.materialize_version(rep.version_id)
                rep_by_month[mkey] = self._resolve_version(rep.version_id)

        # 2. 一次性 3 次 IN 批量查询（严禁加载 FactStoreDailySalesORM 每日流水及无关切片）
        trend_seg_types = ("card_tier", "ec_invite_task", "gift_4407", "coupon_4411")
        with Session(self.engine) as session:
            all_dims = session.execute(
                select(DimStoreORM).where(DimStoreORM.version_id.in_(selected_vids))
            ).scalars().all()
            all_monthlies = session.execute(
                select(FactStoreMonthlyORM).where(FactStoreMonthlyORM.version_id.in_(selected_vids))
            ).scalars().all()
            all_segs = session.execute(
                select(FactMemberSegmentORM).where(
                    FactMemberSegmentORM.version_id.in_(selected_vids),
                    FactMemberSegmentORM.segment_type.in_(trend_seg_types),
                )
            ).scalars().all()

        dims_by_ver: dict[str, list[DimStoreORM]] = defaultdict(list)
        for d in all_dims:
            dims_by_ver[d.version_id].append(d)
        monthlies_by_ver: dict[str, list[FactStoreMonthlyORM]] = defaultdict(list)
        for m in all_monthlies:
            monthlies_by_ver[m.version_id].append(m)
        segs_by_ver: dict[str, dict[str, dict[tuple[str, str], FactMemberSegmentORM]]] = defaultdict(
            lambda: defaultdict(dict)
        )
        has_4411_by_ver: set[str] = set()
        for sg in all_segs:
            segs_by_ver[sg.version_id][sg.store_name][(sg.segment_type, sg.segment_key)] = sg
            if sg.segment_type == "coupon_4411":
                has_4411_by_ver.add(sg.version_id)

        # 兼容 R08 之前未补刷 4411 的历史快照：仅对缺少 coupon_4411 且未标记 checked 的版本按需补刷
        backfilled_vids: list[str] = []
        for mkey in selected_months:
            rep = rep_by_month[mkey]
            if rep.version_id not in has_4411_by_ver:
                recon_m = json.loads(rep.reconciliation_json or "{}")
                if recon_m.get("coupon_4411_checked") is not True:
                    if self.etl.ensure_coupon_4411_materialized(rep.version_id) > 0:
                        backfilled_vids.append(rep.version_id)
                    rep_by_month[mkey] = self._resolve_version(rep.version_id)
        if backfilled_vids:
            with Session(self.engine) as session:
                bf_segs = session.execute(
                    select(FactMemberSegmentORM).where(
                        FactMemberSegmentORM.version_id.in_(backfilled_vids),
                        FactMemberSegmentORM.segment_type == "coupon_4411",
                    )
                ).scalars().all()
            for sg in bf_segs:
                segs_by_ver[sg.version_id][sg.store_name][(sg.segment_type, sg.segment_key)] = sg

        # 3. 内存按月确定性 Decimal 聚合（与四页核算 100% 同口径同精度）
        series: list[dict[str, Any]] = []
        raw_sales_yuan_list: list[Decimal] = []
        prev_mkey: str | None = None
        prev_sales_yuan: Decimal | None = None
        prev_mall_yuan: Decimal | None = None
        prev_recharge_yuan: Decimal | None = None
        prev_completion_pct: Decimal | None = None
        prev_wecom_pct: Decimal | None = None
        prev_pts_pct: Decimal | None = None

        def _pp_delta(cur_val: float | None, prev_dec: Decimal | None) -> float | None:
            if cur_val is None or prev_dec is None:
                return None
            return float(_q2(Decimal(str(cur_val)) - prev_dec))

        for mkey in selected_months:
            rep = rep_by_month[mkey]
            vid = rep.version_id
            _scoped, stores, _tbl, is_full = self._resolve_and_filter_stores(
                dims_by_ver.get(vid, ()),
                monthlies_by_ver.get(vid, ()),
                rule=rule,
                persisted_rule=persisted_rule,
                flt=flt,
            )
            seg_by_store = segs_by_ver.get(vid, {})
            recon_m = json.loads(rep.reconciliation_json or "{}")
            ab = recon_m.get("area_baselines") or {}

            sales_yuan = sum((s.sales_yuan for s in stores), ZERO)
            target_yuan = sum((s.target_yuan for s in stores), ZERO)
            prior_yuan = sum((self._prior_sales_of(s, rule) for s in stores), ZERO)
            cur_comp_pct = _pct(sales_yuan, target_yuan)

            eeka_yuan = sum((s.eeka_mall_sales_yuan for s in stores), ZERO)
            brand_mall_yuan = sum((s.brand_mall_sales_yuan for s in stores), ZERO)
            mall_total_yuan = eeka_yuan + brand_mall_yuan
            prior_mall_yuan = sum((s.prior_mall_sales_yuan for s in stores), ZERO)

            new_paid = sum(s.new_member_paid_cnt for s in stores)
            wx_cum = sum(s.wecom_added_cum_cnt for s in stores)
            wx_per = sum(s.wecom_added_period_cnt for s in stores)
            cur_wecom_pct = (
                _pct(wx_per, new_paid) if rule.caliber.wecom_mode == "period_new" else _pct(wx_cum, new_paid)
            )

            exec_t = sum(s.ec_moment_target_cnt + s.ec_chat_target_cnt for s in stores)
            exec_d = sum(s.ec_moment_done_cnt + s.ec_chat_done_cnt for s in stores)
            inv_t = 0
            inv_d = 0

            tot_mem = 0
            tot_buy = 0
            tot_mem_amt = ZERO
            g4407_all_drv = ZERO
            tot_c_drv = ZERO

            for s in stores:
                st_t, st_d = self._ec_invite_of(s.store_name, s, seg_by_store, rule)
                inv_t += st_t
                inv_d += st_d
                smap = seg_by_store.get(s.store_name, {})
                for tier in CARD_TIERS:
                    sg_t = smap.get(("card_tier", tier))
                    if sg_t is not None:
                        tot_mem += int(sg_t.member_cnt)
                        tot_buy += int(sg_t.buyer_cnt)
                        tot_mem_amt += _d(sg_t.contrib_yuan)
                ga = smap.get(("gift_4407", "all"))
                if ga is not None:
                    g4407_all_drv += _d(ga.contrib_yuan)
                for (seg_t, _seg_k), sg in smap.items():
                    if seg_t == "coupon_4411":
                        tot_c_drv += _d(sg.contrib_yuan)

            recharge_yuan = sum((s.recharge_principal_yuan for s in stores), ZERO)
            pickup_yuan = sum((self._pickup_of(s, rule) for s in stores), ZERO)
            if is_full and ab.get("area_balance_principal_yuan") is not None:
                balance_yuan = _d(ab["area_balance_principal_yuan"])
            else:
                balance_yuan = sum((s.stored_balance_yuan for s in stores), ZERO)

            pts_gain = sum(s.points_gain for s in stores)
            pts_used = sum(s.points_used for s in stores)
            pts_total_deduct = sum(s.points_total_deduct for s in stores)
            pts_num = pts_total_deduct if rule.caliber.points_digestion_mode == "total_deduct_over_gain" else pts_used
            cur_pts_pct = _pct(pts_num, pts_gain)

            gift_driven_4406 = sum((s.gift_driven_sales_yuan for s in stores), ZERO)
            gift_driven_eff = gift_driven_4406 if gift_driven_4406 != ZERO else g4407_all_drv

            is_adj = _is_adjacent_prev_month(prev_mkey, mkey)
            raw_sales_yuan_list.append(sales_yuan)
            series.append(
                {
                    "month": mkey,
                    "version_id": vid,
                    "version_title": rep.title,
                    "period_start": rep.period_start,
                    "period_end": rep.period_end,
                    "matched_store_count": len(stores),
                    "sales_wan": _wan(sales_yuan),
                    "target_wan": _wan(target_yuan),
                    "completion_rate_pct": cur_comp_pct,
                    "prior_sales_wan": _wan(prior_yuan),
                    "sales_yoy_pct": _yoy_pct(sales_yuan, prior_yuan),
                    "sales_mom_pct": _yoy_pct(sales_yuan, prev_sales_yuan) if (is_adj and prev_sales_yuan is not None) else None,
                    "completion_mom_pp": _pp_delta(cur_comp_pct, prev_completion_pct) if is_adj else None,
                    "mall_sales_wan": _wan(mall_total_yuan),
                    "eeka_mall_wan": _wan(eeka_yuan),
                    "brand_mall_wan": _wan(brand_mall_yuan),
                    "mall_share_pct": _pct(mall_total_yuan, sales_yuan),
                    "mall_yoy_pct": _yoy_pct(mall_total_yuan, prior_mall_yuan),
                    "mall_mom_pct": _yoy_pct(mall_total_yuan, prev_mall_yuan) if (is_adj and prev_mall_yuan is not None) else None,
                    "wecom_rate_pct": cur_wecom_pct,
                    "wecom_mom_pp": _pp_delta(cur_wecom_pct, prev_wecom_pct) if is_adj else None,
                    "task_exec_rate_pct": _pct(exec_d, exec_t),
                    "invite_rate_pct": _pct(inv_d, inv_t),
                    "total_members": tot_mem,
                    "purchasing_members": tot_buy,
                    "member_sales_wan": _wan(tot_mem_amt),
                    "recharge_wan": _wan(recharge_yuan),
                    "recharge_mom_pct": _yoy_pct(recharge_yuan, prev_recharge_yuan) if (is_adj and prev_recharge_yuan is not None) else None,
                    "pickup_wan": _wan(pickup_yuan),
                    "stored_balance_wan": _wan(balance_yuan),
                    "points_digestion_rate_pct": cur_pts_pct,
                    "points_digestion_mom_pp": _pp_delta(cur_pts_pct, prev_pts_pct) if is_adj else None,
                    "gift_driven_sales_wan": _wan(gift_driven_eff),
                    "coupon_driven_sales_wan": _wan(tot_c_drv),
                }
            )
            prev_mkey = mkey
            prev_sales_yuan = sales_yuan
            prev_mall_yuan = mall_total_yuan
            prev_recharge_yuan = recharge_yuan
            prev_completion_pct = Decimal(str(cur_comp_pct)) if cur_comp_pct is not None else None
            prev_wecom_pct = Decimal(str(cur_wecom_pct)) if cur_wecom_pct is not None else None
            prev_pts_pct = Decimal(str(cur_pts_pct)) if cur_pts_pct is not None else None

        cum_sales_yuan = sum(raw_sales_yuan_list, ZERO)
        avg_sales_yuan = (cum_sales_yuan / Decimal(len(series))) if series else ZERO
        latest = series[-1]
        prev_item = series[-2] if len(series) >= 2 else None
        is_single = len(series) <= 1

        result = {
            "meta": {
                "selected_months": selected_months,
                "month_count": len(series),
                "matched_store_count": latest["matched_store_count"],
                "filters": {
                    "line": (flt.line or "").strip() or None,
                    "supervisor": (flt.supervisor or "").strip() or None,
                    "brand": (flt.brand or "").strip().upper() or None,
                    "biz_type": (flt.biz_type or "").strip() or None,
                    "hide_closed_zero": bool(flt.hide_closed_zero),
                },
                "scope_supervisors": list(flt.scope_supervisors),
            },
            "available_months": available_months,
            "summary": {
                "month_count": len(series),
                "is_single_month": is_single,
                "single_month_hint": (
                    "当前仅入库 1 个月份快照，已展示当月经营基线；入库多个月份快照后将自动呈现跨月环比曲线。"
                    if is_single
                    else ""
                ),
                "latest_month": latest["month"],
                "prev_month": prev_item["month"] if prev_item else None,
                "latest_sales_wan": latest["sales_wan"],
                "latest_sales_mom_pct": latest["sales_mom_pct"],
                "latest_sales_yoy_pct": latest["sales_yoy_pct"],
                "latest_completion_rate_pct": latest["completion_rate_pct"],
                "latest_completion_mom_pp": latest["completion_mom_pp"],
                "latest_mall_wan": latest["mall_sales_wan"],
                "latest_mall_mom_pct": latest["mall_mom_pct"],
                "latest_mall_share_pct": latest["mall_share_pct"],
                "cumulative_sales_wan": _wan(cum_sales_yuan),
                "avg_monthly_sales_wan": _wan(avg_sales_yuan),
            },
            "series": series,
            "caliber_notes": [
                "跨月对比按目标月份自动选取当月已激活或最新完整的 24/24 就绪快照（非激活月份自动过滤残缺草稿），支持自由勾选对比月份。",
                "月度环比（MoM）仅在相邻自然月间基于精确 Decimal 销售额（元）汇总后现算（支持跨年 12 月对比次年 1 月），非相邻跳月或首月显示 —。",
                "所有多月聚合指标严格服从顶栏筛选维度及当前账号的运营负责人行级权限范围。",
            ],
        }
        if flt.rule_override is None:
            post_sigs = tuple(self._version_sig(rep_by_month[m]) for m in selected_months)
            post_key = (
                "multi_month_trend",
                post_sigs,
                rule_id,
                rule.compute_rule_hash(),
                self._filter_sig(flt),
                self._scope_sig(flt),
            )
            self._cache_set(post_key, result)
        return result
