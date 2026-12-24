# -*- coding: utf-8 -*-
"""R01 · 24 份真机权威数据全量解析与四方精确勾稽验真（只读外部路径，绝不拷贝真数据入仓）。"""
from __future__ import annotations

from decimal import Decimal
import json
import os
from pathlib import Path
import re

import pytest

from core.parsers import parse_manifest_batch, verify_batch_reconciliation
from core.report_catalog import EXPECTED_REPORT_COUNT

DEFAULT_LIVE_DIR = Path(r"E:\agent\5.数据分析\零售经营数据采集_2026-12_QY1201_20261224114904_2a0238")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def _resolve_live_batch_dir() -> Path:
    env_val = os.environ.get("RETAILINSIGHT_LIVE_BATCH_DIR", "").strip()
    return Path(env_val) if env_val else DEFAULT_LIVE_DIR


LIVE_DIR = _resolve_live_batch_dir()
pytestmark = pytest.mark.skipif(
    not (LIVE_DIR.is_dir() and (LIVE_DIR / "manifest.json").is_file()),
    reason=f"External live 24-report batch dir not present: {LIVE_DIR}",
)


@pytest.fixture(scope="module")
def parsed_24() -> dict:
    return parse_manifest_batch(LIVE_DIR, pii_salt="r01-live-verify-salt", target_region="东北区域", area_code="QY1201")


def test_all_24_reports_parsed_and_four_way_reconciled(parsed_24: dict) -> None:
    assert len(parsed_24) == EXPECTED_REPORT_COUNT == 24

    recon = verify_batch_reconciliation(parsed_24)
    assert recon["all_passed"] is True, f"Reconciliation failed: {recon}"
    assert recon["four_way_sales_wan"]["exact_match"] is True
    for src_key in (
        "bi_2106_current",
        "bi_4203_current",
        "bi_2101_area_current",
        "bi_2101_store_current",
        "bi_4406_current",
    ):
        assert recon["four_way_sales_wan"]["sources"][src_key] == "1757.377213"


def test_2106_current_and_prior_exact_caliber(parsed_24: dict) -> None:
    cur = parsed_24["bi_2106_current"]
    assert cur.row_count == 17378
    assert Decimal(cur.reconciliation["total_sales_wan"]).quantize(Decimal("0.000001")) == Decimal("1757.377213")
    assert Decimal(cur.reconciliation["eeka_mall_sales_wan"]).quantize(Decimal("0.0001")) == Decimal("39.6073")
    assert Decimal(cur.reconciliation["brand_mall_sales_wan"]).quantize(Decimal("0.0001")) == Decimal("14.4406")
    assert Decimal(cur.reconciliation["dual_mall_sales_wan"]).quantize(Decimal("0.0001")) == Decimal("54.0479")

    pri = parsed_24["bi_2106_prior"]
    assert pri.row_count == 16938
    assert Decimal(pri.reconciliation["total_sales_wan"]).quantize(Decimal("0.000001")) == Decimal("2100.550567")
    assert Decimal(pri.reconciliation["eeka_mall_sales_wan"]).quantize(Decimal("0.0001")) == Decimal("15.8757")
    assert Decimal(pri.reconciliation["brand_mall_sales_wan"]).quantize(Decimal("0.0001")) == Decimal("0.0000")
    assert Decimal(pri.reconciliation["dual_mall_sales_wan"]).quantize(Decimal("0.0001")) == Decimal("15.8757")


def test_4406_and_4407_summary_stripped_and_zero_pii(parsed_24: dict) -> None:
    r4406 = parsed_24["bi_4406_current"]
    assert r4406.row_count == 66
    assert len(r4406.summary_rows) == 1
    assert r4406.reconciliation["sum_redeemed_cnt"] == 2231
    assert r4406.reconciliation["sum_gift_order_cnt"] == 1611
    assert r4406.reconciliation["sum_opening_stock"] == 5804
    assert r4406.reconciliation["sum_closing_stock"] == 8216
    assert Decimal(r4406.reconciliation["sum_driven_sales_yuan"]).quantize(Decimal("0.01")) == Decimal("9505952.28")

    r4407 = parsed_24["bi_4407_current"]
    assert r4407.row_count == 4261
    assert len(r4407.summary_rows) == 1
    assert r4407.reconciliation["gift_rows"] == 1647
    assert r4407.reconciliation["gift_with_purchase_rows"] == 1171
    assert r4407.reconciliation["gold_plus_gift_rows"] == 1083
    assert r4407.reconciliation["gold_plus_with_purchase_rows"] == 772
    assert Decimal(r4407.reconciliation["sum_driven_sales_yuan"]).quantize(Decimal("0.01")) == Decimal("9505952.28")

    # PII 零明文断言：
    # 1) 所有 *_hash 字段严格符合 pii_<ns>_<20位hex> 不可逆哈希格式；
    # 2) 全部非哈希字段不得残留 11 位明文手机号；
    # 3) 字段键集合绝不含明文姓名/手机号/unionId 键。
    hash_fmt = re.compile(r"^pii_[a-z]+_[0-9a-f]{20}$")
    forbidden_keys = {"phone", "mobile", "手机号", "会员手机号", "name", "姓名", "会员姓名", "unionId", "union_id"}
    for pii_key in (
        "bi_4407_current",
        "bi_4113_current",
        "bi_4113_prior",
        "pos_recharge_current",
        "bi_2106_current",
    ):
        sample = parsed_24[pii_key].records[:500]
        assert sample, f"Empty sample for {pii_key}"
        for rec in sample:
            assert forbidden_keys.isdisjoint(rec.keys()), f"Forbidden PII key in {pii_key}: {rec.keys()}"
            for k, v in rec.items():
                if k.endswith("_hash"):
                    assert v == "" or hash_fmt.match(str(v)), f"Invalid hash format in {pii_key}.{k}: {v!r}"
                else:
                    assert _PHONE_RE.search(str(v)) is None, f"Plaintext phone leaked in {pii_key}.{k}: {v!r}"


def test_4113_prior_and_4115_and_4104_exact_checks(parsed_24: dict) -> None:
    r4113_p = parsed_24["bi_4113_prior"]
    assert r4113_p.row_count == 5525

    r4115 = parsed_24["bi_4115_current"]
    assert r4115.reconciliation["gain_rows"] >= 700
    assert r4115.reconciliation["deduct_rows"] >= 650
    assert Decimal(r4115.reconciliation["gain_wan"]) > Decimal("0")
    assert Decimal(r4115.reconciliation["used_wan"]) > Decimal("0")

    r4104 = parsed_24["bi_4104_current"]
    assert r4104.reconciliation["total_members"] == r4104.reconciliation["summary_members"]
    assert r4104.reconciliation["birthday_sheet_total"] == r4104.reconciliation["birthday_summary_total"]
