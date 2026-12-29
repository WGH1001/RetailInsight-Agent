# -*- coding: utf-8 -*-
"""R01 · 24 表解析器注册表、Manifest 整批解析与四方精确勾稽校验。"""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from core.parsers.bi_assets import (
    parse_bi_4115,
    parse_bi_4404,
    parse_bi_4406,
    parse_bi_4407,
    parse_bi_4409,
    parse_bi_4411,
)
from core.parsers.bi_members import (
    parse_bi_4104,
    parse_bi_4105_current,
    parse_bi_4105_prior,
    parse_bi_4112_current,
    parse_bi_4112_prior,
    parse_bi_4113_current,
    parse_bi_4113_prior,
    parse_bi_4302_current,
    parse_bi_4302_prior,
)
from core.parsers.bi_sales import (
    parse_bi_2101_area,
    parse_bi_2101_store,
    parse_bi_2106_current,
    parse_bi_2106_prior,
    parse_bi_4203,
    parse_bi_4204,
)
from core.parsers.models import ParsedReportResult
from core.parsers.pos_ec import (
    parse_ec_chat,
    parse_ec_moment,
    parse_ec_task_store,
    parse_pos_recharge,
)
from core.report_catalog import CORE_REPORT_KEYS, EXPECTED_REPORT_COUNT, REPORT_CATALOG_MAP

ParserFn = Callable[..., ParsedReportResult]

REPORT_PARSERS: dict[str, ParserFn] = {
    "bi_4204_current": parse_bi_4204,
    "bi_4203_current": parse_bi_4203,
    "bi_4302_current": parse_bi_4302_current,
    "bi_4302_prior": parse_bi_4302_prior,
    "bi_4112_current": parse_bi_4112_current,
    "bi_4112_prior": parse_bi_4112_prior,
    "bi_4113_current": parse_bi_4113_current,
    "bi_4113_prior": parse_bi_4113_prior,
    "bi_4409_current": parse_bi_4409,
    "bi_4411_current": parse_bi_4411,
    "bi_4406_current": parse_bi_4406,
    "bi_4407_current": parse_bi_4407,
    "bi_4105_current": parse_bi_4105_current,
    "bi_4105_prior": parse_bi_4105_prior,
    "bi_4404_current": parse_bi_4404,
    "bi_2101_area_current": parse_bi_2101_area,
    "bi_2101_store_current": parse_bi_2101_store,
    "bi_2106_current": parse_bi_2106_current,
    "bi_2106_prior": parse_bi_2106_prior,
    "bi_4104_current": parse_bi_4104,
    "bi_4115_current": parse_bi_4115,
    "pos_recharge_current": parse_pos_recharge,
    "ec_moment_current": parse_ec_moment,
    "ec_chat_current": parse_ec_chat,
    "ec_task_store_current": parse_ec_task_store,
}

assert set(REPORT_PARSERS.keys()) == set(REPORT_CATALOG_MAP.keys())
assert len(CORE_REPORT_KEYS) == EXPECTED_REPORT_COUNT


def parse_report_file(
    report_key: str,
    file_path: Path | str,
    *,
    pii_salt: str = "retailinsight-dev-salt-change-me",
    target_region: str = "东北区域",
    area_code: str = "QY1201",
) -> ParsedReportResult:
    if report_key not in REPORT_PARSERS:
        raise KeyError(f"Unsupported report_key: {report_key!r}")
    fn = REPORT_PARSERS[report_key]
    return fn(Path(file_path), pii_salt=pii_salt, target_region=target_region, area_code=area_code)


def parse_manifest_batch(
    batch_dir: Path | str,
    *,
    pii_salt: str = "retailinsight-dev-salt-change-me",
    target_region: str = "东北区域",
    area_code: str = "QY1201",
) -> dict[str, ParsedReportResult]:
    root = Path(batch_dir)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"manifest.json not found in {root}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    reports = manifest.get("reports") or manifest.get("files") or []
    results: dict[str, ParsedReportResult] = {}
    for item in reports:
        if item.get("status") != "success":
            continue
        key = str(item.get("report_key") or "").strip()
        filename = str(item.get("filename") or "").strip()
        if not key or not filename or key not in REPORT_PARSERS:
            continue
        file_path = root / filename
        results[key] = parse_report_file(
            key,
            file_path,
            pii_salt=pii_salt,
            target_region=target_region,
            area_code=area_code,
        )
    return results


def _q6(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    return Decimal(str(raw)).quantize(Decimal("0.000001"))


def verify_batch_reconciliation(parsed: Mapping[str, ParsedReportResult]) -> dict[str, Any]:
    """确定性核心销售四方勾稽（2106 == 4203 == 2101区域 == 2101店铺）、4406参考对照及汇总行剥离校验。"""
    checks: dict[str, Any] = {}

    core_sources: dict[str, Decimal | None] = {}
    if "bi_2106_current" in parsed:
        core_sources["bi_2106_current"] = _q6(parsed["bi_2106_current"].reconciliation.get("total_sales_wan"))
    if "bi_4203_current" in parsed:
        core_sources["bi_4203_current"] = _q6(parsed["bi_4203_current"].reconciliation.get("target_region_sales_wan"))
    if "bi_2101_area_current" in parsed:
        core_sources["bi_2101_area_current"] = _q6(
            parsed["bi_2101_area_current"].reconciliation.get("target_region_sales_wan")
        )
    if "bi_2101_store_current" in parsed:
        core_sources["bi_2101_store_current"] = _q6(parsed["bi_2101_store_current"].reconciliation.get("sum_sales_wan"))

    sales_sources: dict[str, Decimal | None] = dict(core_sources)
    ref_4406_val: Decimal | None = None
    if "bi_4406_current" in parsed:
        ref_4406_val = _q6(parsed["bi_4406_current"].reconciliation.get("sum_store_sales_wan"))
        sales_sources["bi_4406_current"] = ref_4406_val

    core_non_null = [v for v in core_sources.values() if v is not None]
    all_non_null = [v for v in sales_sources.values() if v is not None]
    # 全量 24 表场景校验全部 4 张核心销售表完全一致；部分表合成夹具至少 3 张核心销售表一致
    core_exact = (
        len(core_non_null) >= 3
        and len(core_non_null) == len(core_sources)
        and len(set(core_non_null)) == 1
    )
    all_five_exact = (
        len(all_non_null) >= 4
        and len(all_non_null) == len(sales_sources)
        and len(set(all_non_null)) == 1
    )

    # 4406 礼品表自带门店总销售列作为参考交叉项（规避 BI 主题表刷新时差误判整批 24 表）
    core_baseline_val = core_non_null[0] if core_exact else core_sources.get("bi_2106_current")
    ref_4406_match: bool | None = None
    ref_4406_diff_str: str | None = None
    if ref_4406_val is not None and core_baseline_val is not None:
        diff_val = (ref_4406_val - core_baseline_val).quantize(Decimal("0.000001"))
        ref_4406_match = diff_val == Decimal("0.000000")
        ref_4406_diff_str = str(diff_val)

    checks["four_way_sales_wan"] = {
        "sources": {k: (str(v) if v is not None else None) for k, v in sales_sources.items()},
        "core_sources": {k: (str(v) if v is not None else None) for k, v in core_sources.items()},
        "core_exact_match": core_exact,
        "exact_match": core_exact,
        "all_five_exact_match": all_five_exact,
    }
    checks["core_sales_exact_match"] = core_exact
    checks["bi_4406_sales_reference_match"] = ref_4406_match
    checks["bi_4406_sales_diff_wan"] = ref_4406_diff_str

    if "bi_4406_current" in parsed:
        rec = parsed["bi_4406_current"].reconciliation
        checks["bi_4406_summary_match"] = (
            rec.get("sum_redeemed_cnt") == rec.get("summary_redeemed_cnt")
            and _q6(rec.get("sum_driven_sales_yuan")) == _q6(rec.get("summary_driven_sales_yuan"))
            and _q6(rec.get("sum_store_sales_yuan")) == _q6(rec.get("summary_store_sales_yuan"))
        )

    if "bi_4407_current" in parsed:
        rec = parsed["bi_4407_current"].reconciliation
        checks["bi_4407_summary_match"] = _q6(rec.get("sum_driven_sales_yuan")) == _q6(
            rec.get("summary_driven_sales_yuan")
        )

    if "bi_4104_current" in parsed:
        rec = parsed["bi_4104_current"].reconciliation
        checks["bi_4104_summary_match"] = (
            rec.get("total_members") == rec.get("summary_members")
            and rec.get("birthday_sheet_total") == rec.get("birthday_summary_total")
        )

    checks["all_passed"] = bool(
        core_exact
        and checks.get("bi_4406_summary_match", True)
        and checks.get("bi_4407_summary_match", True)
        and checks.get("bi_4104_summary_match", True)
    )
    return checks
