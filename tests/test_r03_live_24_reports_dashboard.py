# -*- coding: utf-8 -*-
"""R03 · 真实 24 表端到端入库物化与四页看板 REST API 精确对账测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

from backend.app import create_backend_app
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import DatasetVersionORM, init_database
from core.etl_pipeline import RetailEtlPipeline
from core.parsers import parse_manifest_batch, verify_batch_reconciliation
from core.settings import AppSettings
from sqlalchemy.orm import Session

DEFAULT_LIVE_BATCH_DIR = Path(r"E:\agent\5.数据分析\零售经营数据采集_2026-12_QY1201_20261224114904_2a0238")
_PHONE_RE = re.compile(r"(?<![0-9a-fA-F])1[3-9]\d{9}(?![0-9a-fA-F])")


def _resolve_live_batch_dir() -> Path:
    env_dir = os.environ.get("RETAILINSIGHT_LIVE_BATCH_DIR", "").strip()
    return Path(env_dir) if env_dir else DEFAULT_LIVE_BATCH_DIR


@pytest.mark.skipif(
    not (_resolve_live_batch_dir() / "manifest.json").is_file(),
    reason="Live 24-report batch directory not mounted locally",
)
def test_live_24_reports_materialize_and_four_page_dashboard_parity(tmp_path: Path) -> None:
    batch_dir = _resolve_live_batch_dir()
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "r03_live.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        pii_hash_salt="r03-live-verify-salt",
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)

    # 1. 解析外部只读 24 表并写入快照元数据，物化至 4 张事实/维表
    parsed = parse_manifest_batch(batch_dir, pii_salt=cfg.pii_hash_salt)
    assert len(parsed) == 24
    recon = verify_batch_reconciliation(parsed)
    assert recon["all_passed"] is True

    ver_id = "ver_live_2a0238"
    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=ver_id,
                title="2026-12 东北区域24表真机验收",
                source_type="weboperon",
                upstream_job_id="bc_20261224114904_2a0238",
                target_month="2026-12",
                period_start="2026-12-01",
                period_end="2026-12-23",
                area_code="QY1201",
                status="ready",
                is_active=True,
                snapshot_dir=str(batch_dir),
                reconciliation_json=json.dumps(recon, ensure_ascii=False),
            )
        )
        session.commit()

    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    mat = etl.materialize_version(ver_id, parsed_reports=parsed, force=True)
    assert mat.store_count >= 110
    assert mat.daily_row_count > 1000
    assert mat.segment_row_count > 500

    # 2. 通过 FastAPI 全量验真 4 页看板与单店详情
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r03-live-test-jwt-secret-key-32bytes!",
    )
    app.state.auth_service.ensure_user(
        username="admin", display_name="管理员", password="Password123!", role="ADMIN"
    )
    client = TestClient(app)
    token = client.post("/api/v1/auth/login", json={"username": "admin", "password": "Password123!"}).json()[
        "access_token"
    ]
    headers = {"Authorization": f"Bearer {token}"}

    # 筛选选项
    r_flt = client.get("/api/v1/dashboard/filters", headers=headers)
    assert r_flt.status_code == 200
    flt_body = r_flt.json()
    assert flt_body["version"]["four_way_sales_wan"] == "1757.377213"
    assert set(flt_body["options"]["lines"]) >= {"KR", "N", "XCEM"}
    assert len(flt_body["options"]["ec_all_task_names"]) >= 5

    # 第 1 页：数据概览（四方 1757.377213 万、4203 区域指标、四维按完成率降序、23 天趋势、L 并入 N）
    r_p1 = client.get("/api/v1/dashboard/overview", headers=headers)
    assert r_p1.status_code == 200
    p1 = r_p1.json()
    assert p1["kpis"]["sales"]["achieved_wan_exact"] == "1757.377213"
    assert p1["kpis"]["sales"]["four_way_reconciled"] is True
    assert p1["kpis"]["completion"]["target_wan"] == 2887.0
    assert p1["kpis"]["prior_sales"]["prior_wan"] == 1848.82
    assert p1["kpis"]["basket"]["atv_yuan"] == 3419.7
    assert p1["kpis"]["basket"]["upt"] == 2.16
    assert p1["kpis"]["orders_quality"]["big_order_cnt"] == 944
    assert p1["kpis"]["orders_quality"]["four_plus_rate_pct"] == 15.03
    assert len(p1["daily_trend"]) == 23
    brand_keys = [x["key"] for x in p1["rankings"]["brand"]]
    assert "L" not in brand_keys and "N" in brand_keys
    # 验证 4 列排名均严格按完成率降序（None 置末）
    for dim_key in ("line", "supervisor", "brand", "biz_type"):
        rates = [x["completion_rate_pct"] for x in p1["rankings"][dim_key] if x["completion_rate_pct"] is not None]
        assert rates == sorted(rates, reverse=True)

    # 第 2 页：线上销售（双商城 54.05 万 vs 同期 15.88 万、企微累计/期间、EC 朋友圈/群发/核心5类邀约）
    r_p2 = client.get("/api/v1/dashboard/online-sales", headers=headers)
    assert r_p2.status_code == 200
    p2 = r_p2.json()
    assert p2["kpis"]["mall_sales"]["total_wan"] == 54.05
    assert p2["kpis"]["mall_sales"]["prior_mall_wan"] == 15.88
    ch_map = {c["key"]: c for c in p2["mall_breakdown"]["channels"]}
    assert ch_map["eeka_mall"]["sales_wan"] == 39.61
    assert ch_map["brand_mall"]["sales_wan"] == 14.44
    assert p2["kpis"]["wecom"]["new_member_paid_cnt"] == 962
    assert p2["kpis"]["wecom"]["added_cum_cnt"] == 540
    assert p2["kpis"]["wecom"]["added_period_cnt"] == 430
    assert p2["kpis"]["task_exec"]["target_cnt"] == 1667 + 1698
    assert p2["kpis"]["task_exec"]["done_cnt"] == 1601 + 1359
    assert p2["kpis"]["invite_maintenance"]["target_cnt"] == 13280
    assert p2["kpis"]["invite_maintenance"]["done_cnt"] == 10686

    # 第 3 页：会员结构（4104 全量 437,236、4113 有消费 3,955、生日 36,514、金卡生日 None、4 档时长）
    r_p3 = client.get("/api/v1/dashboard/member-structure", headers=headers)
    assert r_p3.status_code == 200
    p3 = r_p3.json()
    assert p3["kpis"]["total_members"]["count"] == 437236
    assert p3["kpis"]["purchasing_members"]["count"] == 3955
    assert p3["kpis"]["birthday"]["count"] == 36514
    assert p3["kpis"]["birthday"]["gold_birthday_count"] is None
    assert [x["tier"] for x in p3["tier_distribution"]] == ["黑金卡", "金卡", "银卡", "积分卡"]
    assert [x["bucket"] for x in p3["duration_distribution"]] == ["6A", "6B", "6C", "invalid_400plus"]
    assert all(x["yoy_pct"] is not None for x in p3["tier_distribution"])

    # 第 4 页：会员资产（充值 648 万/同期 36 万、POS 提货 693.61 万、余额 660.06 万、积分 79.4%、4406/4407 礼品）
    r_p4 = client.get("/api/v1/dashboard/member-assets", headers=headers)
    assert r_p4.status_code == 200
    p4 = r_p4.json()
    assert p4["kpis"]["recharge"]["amount_wan"] == 648.0
    assert p4["kpis"]["recharge"]["prior_amount_wan"] == 36.0
    assert p4["kpis"]["pickup"]["amount_wan"] == 693.61
    assert p4["kpis"]["stored_balance"]["amount_wan"] == 660.06
    assert p4["kpis"]["points_gain"]["points"] == 63573822
    assert p4["kpis"]["points_used"]["points"] == 50480280
    assert p4["kpis"]["points_digestion"]["rate_pct"] == 79.4
    assert p4["gift_redemption"]["redeemed_cnt"] == 2231
    assert p4["gift_redemption"]["driven_sales_wan"] == 950.6
    assert p4["gift_redemption"]["recipient_cnt"] == 1647
    assert p4["gift_redemption"]["buyer_cnt"] == 1171
    assert p4["gold_birthday_gift"]["is_reference_caliber"] is True
    assert p4["gold_birthday_gift"]["recipient_cnt"] == 1083
    assert p4["gold_birthday_gift"]["buyer_cnt"] == 772

    # 单店综合详情
    r_st = client.get("/api/v1/dashboard/stores/沈阳盛京奥特莱斯K", headers=headers)
    assert r_st.status_code == 200
    st_body = r_st.json()
    assert st_body["overview"]["sales_wan"] == 149.09
    assert len(st_body["daily_trend"]) == 23

    # 实时规则热切换：切换全部 13 类 EC 邀约任务，目标人数应大于核心 5 类 13,280
    rule_cfg = client.get("/api/v1/rules/active", headers=headers).json()["rule"]["config"]
    rule_cfg["caliber"]["ec_invite_task_names"] = []
    assert client.put("/api/v1/rules/active", json={"config": rule_cfg}, headers=headers).status_code == 200
    p2_all_tasks = client.get("/api/v1/dashboard/online-sales", headers=headers).json()
    assert p2_all_tasks["kpis"]["invite_maintenance"]["target_cnt"] > 13280

    # 全接口响应零明文手机号 PII 核验
    for blob in (flt_body, p1, p2, p3, p4, st_body):
        raw_txt = json.dumps(blob, ensure_ascii=False)
        assert not _PHONE_RE.search(raw_txt), "Unexpected plaintext phone number in dashboard JSON"
