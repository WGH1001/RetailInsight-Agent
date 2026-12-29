# -*- coding: utf-8 -*-
"""R08 · 安全 AST 派生指标四则求值引擎与自助报表布局持久化（严禁 eval/exec，全程 Decimal 精算）。"""
from __future__ import annotations

import ast
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import math
import re
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.db_models import AuditLogORM, RuleProfileORM, UserORM
from core.nl_view_service import COLUMN_LABELS_CN, DashboardPageKey, PAGE_NUMERIC_COLUMNS

SHARED_DERIVED_RULE_TYPE = "shared_derived_columns"
SHARED_DERIVED_RULE_NAME = "团队共享自定义派生指标"

_MAX_EXPR_LEN = 240
_MAX_AST_NODES = 64
_MAX_AST_DEPTH = 12
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")

# 四页单店明细内置列定义（用于列显隐、列序与导出校验；store_name 永久锁定不可隐藏）
PAGE_BUILTIN_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "overview": (
        ("store_name", "店铺"),
        ("supervisor", "运营负责人"),
        ("brand", "品牌"),
        ("biz_type", "业态"),
        ("target_wan", "目标 / 万"),
        ("sales_wan", "达成 / 万"),
        ("completion_rate_pct", "完成率"),
        ("prior_wan", "同期 / 万"),
        ("yoy_pct", "同比"),
        ("atv_yuan", "客单价 / 同比"),
        ("upt", "客单件 / 同比"),
        ("big_order_cnt", "大单 / 同比"),
        ("four_plus_rate_pct", "一单四 / 同比"),
    ),
    "online_sales": (
        ("store_name", "店铺"),
        ("supervisor", "运营负责人"),
        ("total_sales_wan", "总销售 / 万"),
        ("eeka_mall_sales_wan", "EEKA商城 件数 / 业绩(万)"),
        ("eeka_mall_share_pct", "EEKA占比总销售"),
        ("brand_mall_sales_wan", "品牌商城小程序 件数 / 业绩(万)"),
        ("brand_mall_share_pct", "品牌商城占比总销售"),
        ("new_member_paid_cnt", "新增有消费"),
        ("wecom_added_cum_cnt", "企微添加(累计/期间)"),
        ("wecom_rate_pct", "添加率"),
        ("exec_target_cnt", "应执行"),
        ("exec_done_cnt", "已执行"),
        ("exec_rate_pct", "执行率"),
    ),
    "member_structure": (
        ("store_name", "店铺"),
        ("supervisor", "运营负责人"),
        ("member_total", "会员总人数"),
        ("tier_black_gold", "黑金卡"),
        ("tier_gold", "金卡"),
        ("tier_silver", "银卡"),
        ("tier_points", "积分卡"),
        ("gold_plus_cnt", "金卡+人数"),
        ("gold_plus_buy_cnt", "金卡+回购人数"),
        ("gold_plus_repurchase_rate_pct", "金卡+回购率"),
        ("gold_plus_contrib_wan", "金卡+贡献/万"),
        ("birthday_cnt", "生日人数"),
        ("birthday_buy_cnt", "生日回购人数"),
        ("birthday_repurchase_rate_pct", "生日回购率"),
        ("birthday_contrib_wan", "生日贡献/万"),
        ("seg_6a_cnt", "6A人数"),
        ("seg_6a_buy_cnt", "6A回购人数"),
        ("seg_6a_repurchase_rate_pct", "6A回购率"),
        ("seg_6a_contrib_wan", "6A贡献/万"),
    ),
    "member_assets": (
        ("store_name", "店铺"),
        ("supervisor", "运营负责人"),
        ("recharge_wan", "储值金额 / 万"),
        ("pickup_wan", "提货金额 / 万"),
        ("stored_balance_wan", "储值余额 / 万"),
        ("points_gain_wan", "新增积分 / 万分"),
        ("points_used_wan", "消化积分 / 万分"),
        ("points_digestion_rate_pct", "积分消化率"),
        ("gift_closing_stock", "礼品数量(期初/期末)"),
        ("gift_redeemed_cnt", "发放数量(核销)"),
        ("gift_usage_rate_pct", "使用率(有礼订单占比)"),
        ("gift_driven_sales_wan", "带动金额 / 万"),
    ),
}

FORMULA_EXAMPLES_BY_PAGE: dict[str, list[dict[str, Any]]] = {
    "overview": [
        {
            "key": "sales_delta_wan",
            "label": "同比增减额",
            "expression": "sales_wan - prior_wan",
            "unit": "万元",
            "digits": 2,
        },
        {
            "key": "target_gap_wan",
            "label": "目标缺口",
            "expression": "target_wan - sales_wan",
            "unit": "万元",
            "digits": 2,
        },
    ],
    "online_sales": [
        {
            "key": "dual_mall_wan",
            "label": "双商城合计",
            "expression": "eeka_mall_sales_wan + brand_mall_sales_wan",
            "unit": "万元",
            "digits": 2,
        },
        {
            "key": "dual_mall_share",
            "label": "双商城总占比",
            "expression": "(eeka_mall_sales_wan + brand_mall_sales_wan) / total_sales_wan * 100",
            "unit": "%",
            "digits": 2,
        },
    ],
    "member_structure": [
        {
            "key": "gold_plus_share",
            "label": "金卡+占比",
            "expression": "(tier_black_gold + tier_gold) / member_total * 100",
            "unit": "%",
            "digits": 2,
        },
    ],
    "member_assets": [
        {
            "key": "recharge_net_wan",
            "label": "储值净流入",
            "expression": "recharge_wan - pickup_wan",
            "unit": "万元",
            "digits": 2,
        },
        {
            "key": "gift_per_piece_wan",
            "label": "单件礼品带动",
            "expression": "gift_driven_sales_wan / gift_redeemed_cnt",
            "unit": "万元",
            "digits": 2,
        },
    ],
}

_ALL_BUILTIN_KEYS: dict[str, frozenset[str]] = {
    page: frozenset(k for k, _ in cols) for page, cols in PAGE_BUILTIN_COLUMNS.items()
}


class FormulaValidationError(ValueError):
    """安全 AST 派生公式校验失败（中文提示）。"""


class ReportLayoutPermissionError(PermissionError):
    """共享派生列权限不足。"""


class DerivedColumnSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=2, max_length=40)
    label: str = Field(min_length=1, max_length=24)
    expression: str = Field(min_length=1, max_length=_MAX_EXPR_LEN)
    unit: str = Field(default="", max_length=12)
    digits: int = Field(default=2, ge=0, le=4)
    is_shared: bool = False

    @field_validator("key")
    @classmethod
    def _validate_key(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if not _KEY_RE.match(clean):
            raise ValueError("派生列标识须以小写字母开头，仅含小写字母、数字和下划线（2-40位）。")
        return clean

    @field_validator("label")
    @classmethod
    def _validate_label(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean:
            raise ValueError("派生列名称不能为空。")
        return clean


class PageReportLayout(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hidden_columns: list[str] = Field(default_factory=list, max_length=40)
    column_order: list[str] = Field(default_factory=list, max_length=64)
    derived_columns: list[DerivedColumnSpec] = Field(default_factory=list, max_length=8)


class ReportLayoutConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overview: PageReportLayout = Field(default_factory=PageReportLayout)
    online_sales: PageReportLayout = Field(default_factory=PageReportLayout)
    member_structure: PageReportLayout = Field(default_factory=PageReportLayout)
    member_assets: PageReportLayout = Field(default_factory=PageReportLayout)

    def get_page(self, page: DashboardPageKey) -> PageReportLayout:
        return getattr(self, page)

    def set_page(self, page: DashboardPageKey, layout: PageReportLayout) -> None:
        setattr(self, page, layout)


# ----------------------------------------------------------------------
# 安全 AST 解析、白名单校验与 Decimal 确定性求值（严禁 eval/exec）
# ----------------------------------------------------------------------
def _parse_and_validate_ast(expression: str, allowed_vars: frozenset[str]) -> tuple[ast.Expression, list[str]]:
    expr = (expression or "").strip()
    if not expr:
        raise FormulaValidationError("公式表达式不能为空。")
    if len(expr) > _MAX_EXPR_LEN:
        raise FormulaValidationError(f"公式长度超过上限（最多 {_MAX_EXPR_LEN} 字符）。")
    if "__" in expr:
        raise FormulaValidationError("公式包含非法双下划线标识符，已被安全策略拦截。")
    paren_depth = 0
    for ch in expr:
        if ch == "(":
            paren_depth += 1
            if paren_depth > _MAX_AST_DEPTH:
                raise FormulaValidationError(f"公式括号嵌套过深（最多 {_MAX_AST_DEPTH} 层）。")
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)

    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise FormulaValidationError(f"公式语法错误：{exc.msg}。") from None

    referenced: list[str] = []
    node_count = 0

    def _walk(node: ast.AST, depth: int) -> None:
        nonlocal node_count
        node_count += 1
        if node_count > _MAX_AST_NODES:
            raise FormulaValidationError(f"公式复杂度超限（最多 {_MAX_AST_NODES} 个语法节点）。")
        if depth > _MAX_AST_DEPTH:
            raise FormulaValidationError(f"公式嵌套层级过深（最多 {_MAX_AST_DEPTH} 层）。")

        if isinstance(node, ast.Expression):
            _walk(node.body, depth + 1)
            return

        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Pow):
                raise FormulaValidationError("安全策略禁止幂运算（**），仅支持加减乘除四则运算。")
            if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
                raise FormulaValidationError("仅支持 +、-、*、/ 四则运算符。")
            _walk(node.left, depth + 1)
            _walk(node.right, depth + 1)
            return

        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.UAdd, ast.USub)):
                raise FormulaValidationError("一元运算符仅支持正负号（+ / -）。")
            _walk(node.operand, depth + 1)
            return

        if isinstance(node, ast.Constant):
            # 注意：Python 中 bool 是 int 的子类，必须显式拦截 bool 及 NaN/Infinity
            if type(node.value) not in (int, float):
                raise FormulaValidationError("公式常量仅允许整数或小数，禁止字符串或布尔值。")
            if isinstance(node.value, float) and not math.isfinite(node.value):
                raise FormulaValidationError("公式常量不允许 NaN 或无穷大数值。")
            return

        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                raise FormulaValidationError("公式禁止赋值操作。")
            if node.id not in allowed_vars:
                raise FormulaValidationError(f"字段「{node.id}」不在当前页面允许的数值列白名单内。")
            if node.id not in referenced:
                referenced.append(node.id)
            return

        if isinstance(node, ast.Call):
            raise FormulaValidationError("安全策略禁止任何函数调用。")
        if isinstance(node, ast.Attribute):
            raise FormulaValidationError("安全策略禁止属性访问（.）。")
        if isinstance(node, ast.Subscript):
            raise FormulaValidationError("安全策略禁止下标访问（[]）。")
        raise FormulaValidationError(f"公式包含不受支持的语法元素（{type(node).__name__}），仅允许数值列、常量、括号与四则运算。")

    _walk(tree, 0)
    return tree, referenced


def validate_formula_expression(expression: str, page: DashboardPageKey) -> list[str]:
    """校验公式安全性与当前页变量白名单，通过后返回引用的变量名列表。"""
    allowed = frozenset(PAGE_NUMERIC_COLUMNS[page])
    _tree, referenced = _parse_and_validate_ast(expression, allowed)
    return referenced


def evaluate_formula_decimal(
    expression: str,
    row: Mapping[str, Any],
    *,
    page: DashboardPageKey,
    digits: int = 2,
) -> float | None:
    """严格使用 Decimal 对已通过白名单校验的 AST 求值；任一变量为 None 或除零返回 None。"""
    allowed = frozenset(PAGE_NUMERIC_COLUMNS[page])
    tree, _refs = _parse_and_validate_ast(expression, allowed)
    val = _eval_node(tree.body, row)
    if val is None:
        return None
    quant = Decimal("1") if digits <= 0 else Decimal("0." + "0" * (digits - 1) + "1")
    try:
        return float(val.quantize(quant, rounding=ROUND_HALF_UP))
    except (InvalidOperation, OverflowError):
        return None


def _eval_node(node: ast.AST, row: Mapping[str, Any]) -> Decimal | None:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, float) and not math.isfinite(node.value):
            return None
        try:
            dec = Decimal(str(node.value))
            return dec if dec.is_finite() else None
        except InvalidOperation:
            return None

    if isinstance(node, ast.Name):
        raw = row.get(node.id)
        if raw is None or raw == "":
            return None
        if isinstance(raw, float) and not math.isfinite(raw):
            return None
        try:
            dec = Decimal(str(raw))
            return dec if dec.is_finite() else None
        except InvalidOperation:
            return None

    if isinstance(node, ast.UnaryOp):
        inner = _eval_node(node.operand, row)
        if inner is None:
            return None
        return -inner if isinstance(node.op, ast.USub) else inner

    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, row)
        right = _eval_node(node.right, row)
        if left is None or right is None:
            return None
        try:
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                if right == Decimal("0"):
                    return None
                return left / right
        except (InvalidOperation, ZeroDivisionError, OverflowError):
            return None
    return None


def evaluate_derived_columns_for_rows(
    page: DashboardPageKey,
    rows: Sequence[Mapping[str, Any]],
    derived_columns: Sequence[DerivedColumnSpec],
) -> list[dict[str, Any]]:
    """对单店明细行批量执行安全 AST 派生计算（纯函数，不修改原行且绝不覆盖内置列）。"""
    if not derived_columns:
        return [dict(r) for r in rows]

    allowed = frozenset(PAGE_NUMERIC_COLUMNS[page])
    builtin = _ALL_BUILTIN_KEYS[page]
    compiled: list[tuple[DerivedColumnSpec, ast.Expression]] = []
    for dc in derived_columns:
        if dc.key in builtin:
            continue
        tree, _refs = _parse_and_validate_ast(dc.expression, allowed)
        compiled.append((dc, tree))

    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        for dc, tree in compiled:
            val = _eval_node(tree.body, row)
            if val is None:
                item[dc.key] = None
            else:
                quant = Decimal("1") if dc.digits <= 0 else Decimal("0." + "0" * (dc.digits - 1) + "1")
                try:
                    item[dc.key] = float(val.quantize(quant, rounding=ROUND_HALF_UP))
                except (InvalidOperation, OverflowError):
                    item[dc.key] = None
        out.append(item)
    return out


def get_formula_variables_catalog(page: DashboardPageKey) -> list[dict[str, str]]:
    return [
        {"key": col, "label": COLUMN_LABELS_CN.get(col, col)}
        for col in PAGE_NUMERIC_COLUMNS[page]
    ]


def validate_page_layout(
    page: DashboardPageKey,
    layout: PageReportLayout,
    *,
    extra_valid_keys: Sequence[str] = (),
) -> PageReportLayout:
    """校验单页列显隐、列序与全部自定义派生公式；锁定 store_name 不可隐藏。"""
    builtin = _ALL_BUILTIN_KEYS[page]
    seen_keys: set[str] = set()
    clean_derived: list[DerivedColumnSpec] = []
    for dc in layout.derived_columns:
        if dc.key in builtin:
            raise FormulaValidationError(f"派生列标识「{dc.key}」与系统内置列冲突，请更换标识。")
        if dc.key in seen_keys:
            raise FormulaValidationError(f"派生列标识「{dc.key}」重复。")
        validate_formula_expression(dc.expression, page)
        seen_keys.add(dc.key)
        clean_derived.append(dc)

    valid_all = builtin | seen_keys | set(extra_valid_keys)
    clean_hidden = [k for k in dict.fromkeys(layout.hidden_columns) if k in valid_all and k != "store_name"]
    clean_order = [k for k in dict.fromkeys(layout.column_order) if k in valid_all]
    return PageReportLayout(
        hidden_columns=clean_hidden,
        column_order=clean_order,
        derived_columns=clean_derived,
    )


# ----------------------------------------------------------------------
# 自助报表布局持久化服务（复用 UserORM.preferences_json + RuleProfileORM）
# ----------------------------------------------------------------------
class ReportLayoutService:
    """管理个人报表列显隐/列序/个人派生列，以及管理员/分析师发布的团队共享派生列。"""

    def __init__(self, *, engine: Engine) -> None:
        self.engine = engine

    def get_shared_derived_map(self) -> dict[DashboardPageKey, list[DerivedColumnSpec]]:
        result: dict[DashboardPageKey, list[DerivedColumnSpec]] = {
            "overview": [],
            "online_sales": [],
            "member_structure": [],
            "member_assets": [],
        }
        with Session(self.engine) as session:
            row = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == SHARED_DERIVED_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            if row is None:
                return result
            raw = json.loads(row.config_json or "{}")
            for p in ("overview", "online_sales", "member_structure", "member_assets"):
                items = raw.get(p) or []
                parsed_list: list[DerivedColumnSpec] = []
                for it in items:
                    try:
                        dc = DerivedColumnSpec.model_validate({**it, "is_shared": True})
                        validate_formula_expression(dc.expression, p)
                        parsed_list.append(dc)
                    except Exception:
                        continue
                result[p] = parsed_list
        return result

    def get_personal_layout(self, user_id: int) -> ReportLayoutConfig:
        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user_id)).scalar_one_or_none()
            if row is None:
                return ReportLayoutConfig()
            prefs = json.loads(row.preferences_json or "{}")
            raw_layout = prefs.get("report_layout")
            if not isinstance(raw_layout, dict):
                return ReportLayoutConfig()
            try:
                return ReportLayoutConfig.model_validate(raw_layout)
            except Exception:
                return ReportLayoutConfig()

    def get_effective_page_bundle(
        self,
        *,
        user_id: int,
        page: DashboardPageKey,
    ) -> tuple[PageReportLayout, list[DerivedColumnSpec]]:
        personal = self.get_personal_layout(user_id).get_page(page)
        shared = self.get_shared_derived_map()[page]
        merged: list[DerivedColumnSpec] = []
        seen: set[str] = set()
        for dc in shared:
            if dc.key not in seen:
                merged.append(dc.model_copy(update={"is_shared": True}))
                seen.add(dc.key)
        for dc in personal.derived_columns:
            if dc.key not in seen:
                merged.append(dc.model_copy(update={"is_shared": False}))
                seen.add(dc.key)
        return personal, merged

    def get_full_layout_payload(self, *, user_id: int, role: str) -> dict[str, Any]:
        personal = self.get_personal_layout(user_id)
        shared_map = self.get_shared_derived_map()
        effective_derived: dict[str, list[dict[str, Any]]] = {}
        for p in ("overview", "online_sales", "member_structure", "member_assets"):
            _pers, merged = self.get_effective_page_bundle(user_id=user_id, page=p)
            effective_derived[p] = [d.model_dump(mode="json") for d in merged]
        return {
            "personal": personal.model_dump(mode="json"),
            "shared_derived": {p: [d.model_dump(mode="json") for d in lst] for p, lst in shared_map.items()},
            "effective_derived": effective_derived,
            "builtin_columns": {
                p: [{"key": k, "label": lbl, "locked": k == "store_name"} for k, lbl in cols]
                for p, cols in PAGE_BUILTIN_COLUMNS.items()
            },
            "formula_variables": {
                p: get_formula_variables_catalog(p)
                for p in ("overview", "online_sales", "member_structure", "member_assets")
            },
            "formula_examples": FORMULA_EXAMPLES_BY_PAGE,
            "can_manage_shared": role in ("ADMIN", "ANALYST"),
        }

    def update_personal_page_layout(
        self,
        *,
        user_id: int,
        role: str,
        page: DashboardPageKey,
        layout: PageReportLayout,
    ) -> dict[str, Any]:
        shared_keys = [d.key for d in self.get_shared_derived_map()[page]]
        # 强制个人派生列 is_shared=False
        sanitized_input = PageReportLayout(
            hidden_columns=layout.hidden_columns,
            column_order=layout.column_order,
            derived_columns=[d.model_copy(update={"is_shared": False}) for d in layout.derived_columns],
        )
        validated = validate_page_layout(page, sanitized_input, extra_valid_keys=shared_keys)

        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user_id)).scalar_one_or_none()
            if row is None:
                raise FormulaValidationError("用户不存在。")
            prefs = json.loads(row.preferences_json or "{}")
            try:
                cfg = ReportLayoutConfig.model_validate(prefs.get("report_layout") or {})
            except Exception:
                cfg = ReportLayoutConfig()
            cfg.set_page(page, validated)
            prefs["report_layout"] = cfg.model_dump(mode="json")
            row.preferences_json = json.dumps(prefs, ensure_ascii=False)
            session.commit()

        return self.get_full_layout_payload(user_id=user_id, role=role)

    def reset_personal_layout(
        self,
        *,
        user_id: int,
        role: str,
        page: DashboardPageKey | None = None,
    ) -> dict[str, Any]:
        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user_id)).scalar_one_or_none()
            if row is None:
                raise FormulaValidationError("用户不存在。")
            prefs = json.loads(row.preferences_json or "{}")
            if page is None:
                prefs["report_layout"] = ReportLayoutConfig().model_dump(mode="json")
            else:
                try:
                    cfg = ReportLayoutConfig.model_validate(prefs.get("report_layout") or {})
                except Exception:
                    cfg = ReportLayoutConfig()
                cfg.set_page(page, PageReportLayout())
                prefs["report_layout"] = cfg.model_dump(mode="json")
            row.preferences_json = json.dumps(prefs, ensure_ascii=False)
            session.commit()
        return self.get_full_layout_payload(user_id=user_id, role=role)

    def update_shared_derived_columns(
        self,
        *,
        page: DashboardPageKey,
        derived_columns: Sequence[DerivedColumnSpec],
        actor_username: str,
        actor_role: str,
        user_id: int,
    ) -> dict[str, Any]:
        if actor_role not in ("ADMIN", "ANALYST"):
            raise ReportLayoutPermissionError("仅管理员或分析师可发布或修改团队共享派生指标。")
        if len(derived_columns) > 8:
            raise FormulaValidationError("单页最多支持发布 8 个团队共享派生指标。")

        validated_page = validate_page_layout(
            page,
            PageReportLayout(derived_columns=[d.model_copy(update={"is_shared": True}) for d in derived_columns]),
        )
        shared_map = self.get_shared_derived_map()
        shared_map[page] = validated_page.derived_columns
        payload = {p: [d.model_dump(mode="json") for d in lst] for p, lst in shared_map.items()}

        with Session(self.engine) as session:
            session.execute(
                update(RuleProfileORM)
                .where(RuleProfileORM.rule_type == SHARED_DERIVED_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .values(is_active=False)
            )
            new_row = RuleProfileORM(
                rule_type=SHARED_DERIVED_RULE_TYPE,
                name=SHARED_DERIVED_RULE_NAME,
                config_json=json.dumps(payload, ensure_ascii=False, sort_keys=True),
                is_active=True,
                updated_by=actor_username,
            )
            session.add(new_row)
            session.flush()
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="SHARED_DERIVED_COLUMNS_UPDATED",
                    target_type="report_layout",
                    target_id=page,
                    detail_json=json.dumps(
                        {"page": page, "count": len(validated_page.derived_columns)},
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()

        return self.get_full_layout_payload(user_id=user_id, role=actor_role)
