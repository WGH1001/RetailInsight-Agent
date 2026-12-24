# -*- coding: utf-8 -*-
"""R01 · 解析结果数据对象与公共辅助函数。"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import re
from typing import Any, Sequence

from core.excel_reader import clean_text

WAN_TO_YUAN = Decimal("10000")
_TIER_PREFIX_RE = re.compile(r"^([^\(（]+)")


@dataclass(frozen=True)
class ParsedReportResult:
    report_key: str
    filename: str
    sha256: str
    records: tuple[dict[str, Any], ...]
    summary_rows: tuple[dict[str, Any], ...] = ()
    extra_tables: dict[str, tuple[dict[str, Any], ...]] = field(default_factory=dict)
    row_count: int = 0
    warnings: tuple[str, ...] = ()
    reconciliation: dict[str, Any] = field(default_factory=dict)


def cell_at(row: Sequence[Any], idx: int) -> Any:
    if idx < 0 or idx >= len(row):
        return None
    return row[idx]


def build_header_index(header_row: Sequence[Any]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, raw in enumerate(header_row):
        name = clean_text(raw)
        if name and name not in mapping:
            mapping[name] = idx
    return mapping


def find_col(header_map: dict[str, int], candidates: Sequence[str], *, required: bool = True) -> int:
    for cand in candidates:
        if cand in header_map:
            return header_map[cand]
    # 宽松去空格匹配
    norm_map = {re.sub(r"\s+", "", k): v for k, v in header_map.items()}
    for cand in candidates:
        nc = re.sub(r"\s+", "", cand)
        if nc in norm_map:
            return norm_map[nc]
    if required:
        raise ValueError(f"Missing required column from {list(candidates)}; available={list(header_map.keys())[:20]}")
    return -1


def normalize_card_tier(raw: Any) -> str:
    txt = clean_text(raw)
    if not txt:
        return ""
    m = _TIER_PREFIX_RE.match(txt)
    base = m.group(1).strip() if m else txt
    for std in ("黑金卡", "金卡", "银卡", "积分卡"):
        if std in base:
            return std
    return base


def classify_order_channel(order_source: str) -> str:
    src = clean_text(order_source)
    if not src:
        return "other"
    up = src.upper()
    if up == "POS":
        return "pos"
    if "EEKA" in up:
        return "eeka_mall"
    if "商城" in src or "小程序" in src:
        return "brand_mall"
    return "other"
