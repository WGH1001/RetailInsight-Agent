# -*- coding: utf-8 -*-
"""R10.4 · 红队安全与多 Worker 并发加固 + 实用功能增强（方案 B）全量回归测试。

覆盖清单：
- P0.1: 单表原件下载行级权限隔离（受限运营负责人 403，全区只读 200）
- P0.2: 规则试算预览阻断受限账号/只读角色 403 + MetricsEngine._load_context() 纵深防御阻断 store_overrides 越权套数
- P0.3: 快照与筛选接口对受限账号脱敏全区汇总金额（four_way_sales_wan / sources / area_baselines）
- P0.4: 3 Worker 写锁 + 先物化再原子激活 + 保留策略清理二次红线核验
- P0.5: 模型探测自定义 base_url 仅 ADMIN + 严禁借用 DB/env 密钥 + 改通道/改地址未填新 Key 清空旧加密 Key
- P0.6: 统一 _purge_version_db_rows 清理 7 张关联表含 AiReportORM 零孤儿
- P1.1: 自动同步 state-only 保存不覆盖管理员并发修改配置 + PG pg_locks 运行态检测
- P1.2: 3 Worker 冷启动 DDL 咨询锁可重入 + ensure_user / ensure_default_profile 并发 IntegrityError 幂等
- P1.3: ensure_coupon_4411_materialized 统一锁键 version_id + coupon_4411_checked 标记防重复扫盘 + 先删后插防冲突
- P1.4: 跨月 1 号（元旦）激活月同享 keep_current_month 滚动窗口 + (period_end, created_cn, version_id) 选留锚点
- P1.5: 多月趋势过滤非激活残缺草稿 + 严格相邻自然月月环比（含跨年 12->01，跳月返回 None）
- P1.6: 单店详情与线上销售页严格响应 wecom_mode / points_digestion_mode / unadded_period_cnt
- P1.7: LLM TimeoutException 零重试快速失败 + generate_brief 120s 总预算熔断 + 主密钥轮换后 list_upstream_connections 不崩溃
- P1.8: NLViewService 接受用户生效 AST 派生列作为常用视角排序列 + 前端状态同步静态核验
- P1.9: 非空 scope_supervisors 仅允许 VIEWER 角色 + 全局规则写接口/审计日志受限账号 403 + 渠道只读中文标签
- P2.1-P2.5: 工作时段输入框、list_history 游标分批防截断、金卡生日透明横杠、探测 max_tokens=128 与空正文拒收、NaN/Inf 拦截、4404 本金含优惠本金
- 方案 B.1: 多月历史趋势导出 Excel（3 Sheet 精确核对 + 行级隔离 + 零 PII）
- 方案 B.2: 全角色自助修改密码（旧密校验/新旧不能同/长度>=8/审计/登录后旧密失效新密生效 + 禁点遮罩）
- 方案 B.3: 序时进度参考线与月度目标/序时进度告警切换开关（Decimal 精算 + 红黄绿基准切换 + 默认兼容）
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import io
import json
from pathlib import Path
import re
from typing import Any

from fastapi.testclient import TestClient
import httpx
import openpyxl
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import create_backend_app, pg_startup_advisory_lock
from backend.version import APP_VERSION
from core.ai_brief_service import AiBriefService
from core.anomaly_detector import build_fact_bundle_and_anomalies
from core.ast_formula import FormulaValidationError, evaluate_formula_decimal
from core.auto_sync_scheduler import AutoSyncConfig, AutoSyncScheduler
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import (
    AiReportORM,
    AuditLogORM,
    DatasetFileORM,
    DatasetVersionORM,
    DimStoreORM,
    FactMemberSegmentORM,
    FactStoreDailySalesORM,
    FactStoreMonthlyORM,
    init_database,
)
from core.etl_pipeline import RetailEtlPipeline
from core.excel_reader import parse_decimal
from core.llm_gateway import LLMGateway, LLMGatewayError, LLMRuntimeConfigStore
from core.metrics_engine import DashboardFilter, MetricsEngine
from core.parsers.bi_assets import parse_bi_4404
from core.report_catalog import EXPECTED_REPORT_COUNT
from core.rules_store import CaliberSwitches, RuleProfileConfig, RuleStore, StoreOverrideRule
from core.settings import AppSettings
from core.snapshot_service import SnapshotService
from core.time_utils import CN_TZ, now_cn
from tests.test_r02_weboperon_and_snapshots import _xlsx_bytes
from tests.test_r03_metrics_and_rules import _make_synthetic_parsed, _seed_version
from tests.test_r10_2_incomplete_sync_guard import (
    _build_manifest_and_zip,
    _login_hdr,
    _make_24_mock_files,
    _make_mock_parse_report_fn,
)
from tests.test_r10_3_snapshot_retention_cleanup import _seed_snapshot_with_facts_and_disk

_REPO_ROOT = Path(__file__).resolve().parents[1]
_PHONE_RE = re.compile(r"(?<![0-9a-fA-F])1[3-9]\d{9}(?![0-9a-fA-F])")


def _make_app_and_users(tmp_path: Path, **app_kwargs: Any) -> tuple[Any, Any, TestClient, str, dict[str, dict[str, str]]]:
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r104-hardening-jwt-secret-key-at-least-32b!",
        **app_kwargs,
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")
    auth.ensure_user(username="viewer_all", display_name="全区只读", password="ViewerPass#2026", role="VIEWER")
    auth.ensure_user(
        username="sup_wangyu",
        display_name="王宇",
        password="WangPass#2026",
        role="VIEWER",
        scope_supervisors=["王宇"],
    )
    tc = TestClient(app)
    hdrs = {
        "admin": _login_hdr(tc, "admin", "AdminPass#2026"),
        "analyst": _login_hdr(tc, "analyst", "AnalystPass#2026"),
        "viewer_all": _login_hdr(tc, "viewer_all", "ViewerPass#2026"),
        "wangyu": _login_hdr(tc, "sup_wangyu", "WangPass#2026"),
    }
    return engine, app, tc, ver_id, hdrs


# ======================================================================
# P0.1 / P0.2 / P0.3: 行级权限隔离与全区汇总脱敏
# ======================================================================
def test_p0_1_2_3_row_scope_download_rules_preview_and_reconciliation_masking(tmp_path: Path) -> None:
    engine, app, tc, ver_id, hdrs = _make_app_and_users(tmp_path)

    # 在磁盘放一个测试原件文件并登记到 DatasetFileORM
    with Session(engine) as session:
        ver = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == ver_id)).scalar_one()
        raw_dir = Path(ver.snapshot_dir)
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_file = raw_dir / "2106_当期.xlsx"
        raw_file.write_bytes(_xlsx_bytes({"Sheet1": [["a"], [1]]}))
        ver.reconciliation_json = json.dumps(
            {
                "all_passed": True,
                "core_sales_exact_match": True,
                "four_way_sales_wan": {
                    "exact_match": True,
                    "core_exact_match": True,
                    "bi_4406_sales_reference_match": True,
                    "bi_4406_sales_diff_wan": "0.000000",
                    "sources": {"bi_2106_current": "1757.377213", "bi_4203_current": "1757.377213"},
                    "core_sources": {"bi_2106_current": "1757.377213"},
                },
                "area_baselines": {"bi_2101_area_current": {"sales_wan": "1757.377213"}},
            },
            ensure_ascii=False,
        )
        session.add(
            DatasetFileORM(
                version_id=ver_id,
                report_key="bi_2106_current",
                filename="2106_当期.xlsx",
                sha256="a" * 64,
                size_bytes=raw_file.stat().st_size,
                row_count=1,
                parse_status="ok",
                warnings_json="[]",
            )
        )
        session.commit()

    # P0.1: 受限运营负责人下载单表原件 -> 403；全区只读 -> 200
    r_denied = tc.get(f"/api/v1/snapshots/{ver_id}/files/bi_2106_current", headers=hdrs["wangyu"])
    assert r_denied.status_code == 403
    assert "无权" in r_denied.json()["detail"]
    r_ok = tc.get(f"/api/v1/snapshots/{ver_id}/files/bi_2106_current", headers=hdrs["viewer_all"])
    assert r_ok.status_code == 200

    # P0.2 API 层: 受限账号与 VIEWER 调用 /api/v1/rules/preview -> 403
    preview_payload = {
        "version_id": ver_id,
        "config": {
            "store_overrides": {
                "长春测试B店L": {"supervisor": "王宇", "line_name": "N", "brand_code": "N", "biz_type": "奥莱"}
            }
        },
    }
    assert tc.post("/api/v1/rules/preview", json=preview_payload, headers=hdrs["wangyu"]).status_code == 403
    assert tc.post("/api/v1/rules/preview", json=preview_payload, headers=hdrs["viewer_all"]).status_code == 403
    assert tc.post("/api/v1/rules/preview", json=preview_payload, headers=hdrs["analyst"]).status_code == 200

    # P0.2 纵深防御（MetricsEngine._load_context）: 即便底层直接传入 rule_override 把长春测试B店L 改挂到王宇，受限集合仍按已生效规则隔离
    draft_rule = RuleProfileConfig(
        store_overrides={"长春测试B店L": StoreOverrideRule(supervisor="王宇")}
    )
    ov_scoped = app.state.metrics_engine.get_overview(
        DashboardFilter(version_id=ver_id, scope_supervisors=("王宇",), rule_override=draft_rule)
    )
    assert [r["store_name"] for r in ov_scoped["store_rows"]] == ["沈阳测试A店K"]

    # P0.3: 受限账号访问 /dashboard/filters、/snapshots、/snapshots/{vid} 时全区总额被脱敏
    flt_w = tc.get(f"/api/v1/dashboard/filters?version_id={ver_id}", headers=hdrs["wangyu"]).json()
    assert flt_w["version"]["four_way_sales_wan"] is None
    flt_a = tc.get(f"/api/v1/dashboard/filters?version_id={ver_id}", headers=hdrs["admin"]).json()
    assert flt_a["version"]["four_way_sales_wan"] is not None

    snaps_w = tc.get("/api/v1/snapshots", headers=hdrs["wangyu"]).json()
    s0 = snaps_w["versions"][0]
    assert s0["reconciliation"]["scope_masked"] is True
    assert s0["reconciliation"]["all_passed"] is True
    assert "area_baselines" not in s0["reconciliation"]
    assert "sources" not in s0["reconciliation"]["four_way_sales_wan"]
    assert "core_sources" not in s0["reconciliation"]["four_way_sales_wan"]
    assert "1757.377213" not in json.dumps(snaps_w, ensure_ascii=False)

    snap_detail_w = tc.get(f"/api/v1/snapshots/{ver_id}", headers=hdrs["wangyu"]).json()["version"]
    assert "1757.377213" not in json.dumps(snap_detail_w, ensure_ascii=False)
    assert snap_detail_w["reconciliation"]["scope_masked"] is True

    # 全区账号仍能看到精确四方总额
    snap_detail_a = tc.get(f"/api/v1/snapshots/{ver_id}", headers=hdrs["admin"]).json()["version"]
    assert snap_detail_a["reconciliation"]["four_way_sales_wan"]["sources"]["bi_2106_current"] == "1757.377213"

    engine.dispose()


# ======================================================================
# P0.4 / P0.6: 先物化再原子激活 + 7 表统一彻底清理防 AiReportORM 孤儿
# ======================================================================
def test_p0_4_and_6_materialize_before_atomic_activate_and_zero_orphan_purge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_parse = _make_mock_parse_report_fn()
    monkeypatch.setattr("core.snapshot_service.parse_report_file", fake_parse)
    monkeypatch.setattr("core.etl_pipeline.parse_report_file", fake_parse)

    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "p04.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        snapshot_auto_cleanup_enabled=False,
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)

    files_24 = _make_24_mock_files("p04_atomic")
    m24, z24 = _build_manifest_and_zip(job_id="bc_p04_atomic", files_map=files_24)
    m24["target_month"] = "2026-12"

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": m24["job_id"], "target_month": "2026-12", "area_code": "QY1201"})
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m24['job_id']}/manifest":
            return httpx.Response(200, json=m24)
        if req.url.path == f"/api/v1/bulk-collect/jobs/{m24['job_id']}/archive.zip":
            return httpx.Response(200, content=z24, headers={"content-type": "application/zip"})
        return httpx.Response(404)

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r104-p04-jwt-secret-key-at-least-32-bytes!",
        transport_factory=lambda _u: httpx.MockTransport(_handler),
    )
    snap_svc: SnapshotService = app.state.snapshot_service
    etl: RetailEtlPipeline = app.state.etl_pipeline

    # 记录物化执行瞬间数据库里该版本的 is_active 状态（必须为 False，绝不提前激活暴露未物化数据）
    observed_active_during_mat: list[bool] = []
    orig_mat = etl.materialize_version

    def _spy_materialize(version_id: str, **kwargs: Any):
        with Session(engine) as session:
            ver_row = session.execute(
                select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
            ).scalar_one()
            observed_active_during_mat.append(bool(ver_row.is_active))
        return orig_mat(version_id, **kwargs)

    monkeypatch.setattr(etl, "materialize_version", _spy_materialize)

    snap_svc.upsert_upstream_connection(
        name="wo-p04",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        api_key="wo_ro_p04_key",
        default_area_code="QY1201",
        is_default=True,
    )
    outcome = snap_svc.sync_from_weboperon(target_month="2026-12", activate=True)
    vid = outcome.version["version_id"]
    assert observed_active_during_mat == [False], "新快照必须先完成物化再原子切换 is_active=True"
    assert outcome.version["is_active"] is True

    # 为另一个非激活版本写入 AiReportORM + 事实表，验证 delete_version 清理全部 7 表零孤儿
    other_vid = "sync_orphan_check"
    _seed_snapshot_with_facts_and_disk(
        engine,
        Path(cfg.snapshots_dir).resolve(),
        version_id=other_vid,
        title="2026-11 待删版本",
        source_type="weboperon",
        target_month="2026-11",
        ok_count=24,
        is_active=False,
        created_at_cn=now_cn() - timedelta(days=10),
    )
    with Session(engine) as session:
        session.add(
            AiReportORM(
                version_id=other_vid,
                rule_hash="rh1",
                filter_hash="all",
                model_name="deterministic",
                prompt_tokens=0,
                completion_tokens=0,
                cost_rmb="0.0000",
                summary_markdown="# test",
                anomalies_json="[]",
                facts_json="{}",
                created_by="admin",
            )
        )
        session.commit()

    snap_svc.delete_version(other_vid, actor_username="admin", actor_role="ADMIN")
    with Session(engine) as session:
        for orm_cls in (
            DatasetVersionORM,
            DatasetFileORM,
            DimStoreORM,
            FactStoreMonthlyORM,
            FactStoreDailySalesORM,
            FactMemberSegmentORM,
            AiReportORM,
        ):
            cnt = int(
                session.execute(
                    select(func.count()).select_from(orm_cls).where(orm_cls.version_id == other_vid)
                ).scalar_one()
                or 0
            )
            assert cnt == 0, f"{orm_cls.__tablename__} 残留孤儿记录"

    # 再验证 execute_retention_cleanup 同样清理 AiReportORM 零孤儿
    old_inc = "sync_inc_orphan_ai"
    _seed_snapshot_with_facts_and_disk(
        engine,
        Path(cfg.snapshots_dir).resolve(),
        version_id=old_inc,
        title="超期残缺草稿含AI简报",
        source_type="weboperon",
        target_month="2026-12",
        ok_count=22,
        is_active=False,
        created_at_cn=now_cn() - timedelta(days=10),
    )
    with Session(engine) as session:
        session.add(
            AiReportORM(
                version_id=old_inc,
                rule_hash="rh2",
                filter_hash="all",
                model_name="deterministic",
                prompt_tokens=0,
                completion_tokens=0,
                cost_rmb="0.0000",
                summary_markdown="# test2",
                anomalies_json="[]",
                facts_json="{}",
                created_by="admin",
            )
        )
        session.commit()

    res_clean = snap_svc.execute_retention_cleanup(dry_run=False, actor_username="admin", actor_role="ADMIN")
    assert old_inc in res_clean["deleted_version_ids"]
    with Session(engine) as session:
        assert (
            session.execute(select(AiReportORM).where(AiReportORM.version_id == old_inc)).scalar_one_or_none()
            is None
        )

    engine.dispose()


# ======================================================================
# P0.5 / P1.7 / P2.4: 防密钥挟持外泄 + TimeoutException 零重试 + 探测 max_tokens=128 & 空正文拒收
# ======================================================================
def test_p0_5_p1_7_p2_4_llm_anti_key_hijack_timeout_fast_fail_and_probe(tmp_path: Path) -> None:
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "llm_sec.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        model_env="prod",
        strict_inner_model_only=False,
        private_api_key=SecretStr("sk-prod-env-secret-999999"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    mkey = generate_master_key()

    seen_auth_headers: list[str] = []
    seen_payloads: list[dict[str, Any]] = []

    def _ok_transport(req: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(req.headers.get("authorization", ""))
        seen_payloads.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=mkey,
        jwt_secret="r104-llm-jwt-secret-key-at-least-32-bytes!",
    )
    app.state.llm_gateway._transport = httpx.MockTransport(_ok_transport)
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    app.state.auth_service.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")
    tc = TestClient(app)
    h_admin = _login_hdr(tc, "admin", "AdminPass#2026")
    h_analyst = _login_hdr(tc, "analyst", "AnalystPass#2026")

    # 1. 管理员保存 prod 加密密钥
    r_save = tc.put(
        "/api/v1/ai/model-config",
        json={
            "env": "prod",
            "base_url": "http://10.0.2.81:3000/v1",
            "model_name": "DeepSeek-V4.1-Flash-1214",
            "api_key": "sk-db-saved-prod-secret-8888",
        },
        headers=h_admin,
    )
    assert r_save.status_code == 200
    assert r_save.json()["config"]["has_api_key"] is True

    # 2. P0.5: ANALYST 携带自定义 base_url 探测 -> 403
    r_analyst_custom = tc.post(
        "/api/v1/ai/model-config/probe",
        json={"env": "prod", "base_url": "http://10.0.2.99:9999/v1"},
        headers=h_analyst,
    )
    assert r_analyst_custom.status_code == 403

    # 3. P0.5: ADMIN 携带自定义 base_url 但未传新 api_key -> 拒绝借用 DB/env 密钥，绝不发请求到新地址！
    seen_auth_headers.clear()
    r_admin_custom_nokey = tc.post(
        "/api/v1/ai/model-config/probe",
        json={"env": "prod", "base_url": "http://10.0.2.99:9999/v1"},
        headers=h_admin,
    )
    assert r_admin_custom_nokey.status_code == 400
    assert seen_auth_headers == [], "自定义 base_url 未提供新 api_key 时绝不可发送任何请求或泄露旧密钥"

    # 4. P2.4: 合法探测发送 max_tokens=128 并返回 finish_reason
    r_probe_ok = tc.post("/api/v1/ai/model-config/probe", json={}, headers=h_admin)
    assert r_probe_ok.status_code == 200
    probe_body = r_probe_ok.json()
    assert probe_body["ok"] is True
    assert probe_body["finish_reason"] == "stop"
    assert seen_payloads[-1]["max_tokens"] == 128

    # 5. P2.4: 空正文探测必须判定失败（不能假绿）
    def _empty_reply_transport(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 128,
                    "total_tokens": 140,
                    "completion_tokens_details": {"reasoning_tokens": 128},
                },
            },
        )

    app.state.llm_gateway._transport = httpx.MockTransport(_empty_reply_transport)
    r_probe_empty = tc.post("/api/v1/ai/model-config/probe", json={}, headers=h_admin)
    assert r_probe_empty.status_code == 502
    assert "空内容" in r_probe_empty.json()["detail"]

    # 6. P0.5: 管理员切换 base_url 但未传新 api_key -> 自动清空旧 DB 加密密钥
    r_switch_url = tc.put(
        "/api/v1/ai/model-config",
        json={"env": "prod", "base_url": "http://10.0.2.82:3000/v1", "model_name": "DeepSeek-V4.1-Flash-1214"},
        headers=h_admin,
    )
    assert r_switch_url.status_code == 200
    cfg_after = r_switch_url.json()["config"]
    assert cfg_after["api_key_source"] != "db_override"

    # 7. P1.7: TimeoutException 严禁重试（仅触发 1 次网络调用）
    timeout_calls = 0

    def _timeout_transport(req: httpx.Request) -> httpx.Response:
        nonlocal timeout_calls
        timeout_calls += 1
        raise httpx.ReadTimeout("simulated read timeout", request=req)

    gw = LLMGateway(
        settings=cfg,
        runtime_config_store=LLMRuntimeConfigStore(engine=engine, settings=cfg, master_key=mkey),
        transport=httpx.MockTransport(_timeout_transport),
    )
    with pytest.raises(LLMGatewayError):
        gw.chat([{"role": "user", "content": "hi"}], max_tokens=64, max_http_retries=2)
    assert timeout_calls == 1, "httpx.TimeoutException 必须快速失败零重试"

    engine.dispose()


# ======================================================================
# P1.1 / P1.2 / P1.3 / P1.7(主密钥轮换容错): 并发锁、配置防覆写与 4411 标记
# ======================================================================
def test_p1_1_2_3_and_key_rotation_resilience(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, engine, ver_id = _seed_version(tmp_path)
    mkey1 = generate_master_key()
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=mkey1,
        jwt_secret="r104-p1123-jwt-secret-key-at-least-32b!!",
    )

    # P1.1: state-only _save_bundle 事务内重读最新 config，不覆盖管理员并发保存的配置
    sched: AutoSyncScheduler = app.state.auto_sync_scheduler
    old_cfg = AutoSyncConfig(enabled=False, interval_minutes=60, area_code="QY1201")
    sched.update_config(old_cfg, actor_username="admin", actor_role="ADMIN")

    # 模拟管理员已把配置改成 enabled=True, interval_minutes=15
    new_admin_cfg = AutoSyncConfig(
        enabled=True,
        interval_minutes=15,
        area_code="QY1201",
        schedule_window="work_hours",
        work_start_hour=9,
        work_end_hour=21,
    )
    sched.update_config(new_admin_cfg, actor_username="admin", actor_role="ADMIN")

    # 后台任务用旧的 old_cfg 保存运行 state -> 数据库最新 config 必须完好保留
    state = {"last_result": "up_to_date", "last_summary": "test", "total_runs": 1}
    sched._save_bundle(old_cfg, state, actor_username="auto_sync", actor_role="SYSTEM", audit_action=None)
    st = sched.get_status(role="ADMIN")
    assert st["config"]["enabled"] is True
    assert st["config"]["interval_minutes"] == 15
    assert st["config"]["work_start_hour"] == 9
    assert st["config"]["work_end_hour"] == 21
    assert st["state"]["total_runs"] == 1

    # P1.2: pg_startup_advisory_lock 可重入 & ensure_user / ensure_default_profile 并发 IntegrityError 容错
    with pg_startup_advisory_lock(engine):
        with pg_startup_advisory_lock(engine):
            pass

    auth = app.state.auth_service
    u1 = auth.ensure_user(username="race_u", display_name="竞态用户", password="RacePass#2026", role="VIEWER")
    u2 = auth.ensure_user(username="race_u", display_name="竞态用户", password="RacePass#2026", role="VIEWER")
    assert u1.user_id == u2.user_id

    rs = RuleStore(engine=engine)
    p1 = rs.ensure_default_profile()
    p2 = rs.ensure_default_profile()
    assert p1["id"] == p2["id"]

    # P1.3: ensure_coupon_4411_materialized 在无 4411 文件时写入 coupon_4411_checked=True，第二次不再扫盘
    etl: RetailEtlPipeline = app.state.etl_pipeline
    inserted1 = etl.ensure_coupon_4411_materialized(ver_id)
    assert inserted1 == 0
    with Session(engine) as session:
        ver_row = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == ver_id)).scalar_one()
        recon = json.loads(ver_row.reconciliation_json or "{}")
        assert recon.get("coupon_4411_checked") is True

    # 若再次调用，直接命中 checked 标记短路（即便 monkeypatch parse_report_file 抛错也不应被调到）
    def _must_not_call(*_a: Any, **_kw: Any):
        raise AssertionError("coupon_4411_checked=True 后不应再重复解析磁盘")

    monkeypatch.setattr("core.etl_pipeline.parse_report_file", _must_not_call)
    assert etl.ensure_coupon_4411_materialized(ver_id) == 0

    # P1.7: VAULT_MASTER_KEY 轮换后，list_upstream_connections 不崩溃而是返回 has_api_key=False 供重新保存
    snap_svc1: SnapshotService = app.state.snapshot_service
    snap_svc1.upsert_upstream_connection(
        name="wo-rotate",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        api_key="wo_ro_old_master_key_secret",
        is_default=True,
    )
    snap_svc_rotated = SnapshotService(engine=engine, settings=cfg, master_key=generate_master_key())
    conns = snap_svc_rotated.list_upstream_connections()
    assert len(conns) == 1
    assert conns[0]["has_api_key"] is False
    assert conns[0]["has_password"] is False

    engine.dispose()


# ======================================================================
# P1.4: 跨月 1 号（元旦）滚动窗口保护 + period_end 优先选留锚点
# ======================================================================
def test_p1_4_jan1_active_month_rolling_window_and_period_end_priority(tmp_path: Path) -> None:
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "jan1.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        snapshot_keep_current_month=5,
        snapshot_keep_history_month=1,
        snapshot_incomplete_ttl_days=3,
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    snaps_root = Path(cfg.snapshots_dir).resolve()
    snap_svc = SnapshotService(engine=engine, settings=cfg, master_key=generate_master_key())

    # 场景 A: 元旦 2027-01-01，当前激活版为 2026-12-31，且 2026-12 有 6 份完整快照
    for i in range(1, 7):
        vid = f"dec_snap_{i}"
        _seed_snapshot_with_facts_and_disk(
            engine,
            snaps_root,
            version_id=vid,
            title=f"2026-12 #{i}",
            source_type="weboperon",
            target_month="2026-12",
            ok_count=24,
            is_active=(i == 1),
            created_at_cn=datetime(2026, 12, 31 - i, 18, 0, tzinfo=CN_TZ),
        )
    # 场景 B: 2026-11 有两份快照：一份 period_end=2026-11-30（较早入库），一份 period_end=2026-11-15（较晚重拉）
    _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="nov_full_month",
        title="2026-11 全月封账",
        source_type="weboperon",
        target_month="2026-11",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 12, 1, 9, 0, tzinfo=CN_TZ),
    )
    _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="nov_mid_repull",
        title="2026-11 中旬重拉",
        source_type="weboperon",
        target_month="2026-11",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 12, 20, 9, 0, tzinfo=CN_TZ),
    )
    with Session(engine) as session:
        v_full = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == "nov_full_month")).scalar_one()
        v_full.period_end = "2026-11-30"
        v_mid = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == "nov_mid_repull")).scalar_one()
        v_mid.period_end = "2026-11-15"
        session.commit()

    jan1 = datetime(2027, 1, 1, 8, 30, tzinfo=CN_TZ)
    plan = snap_svc.plan_retention_cleanup(now_dt=jan1)
    assert "2026-12" in plan["rolling_months"]
    assert "2027-01" in plan["rolling_months"]
    delete_ids = {c["version_id"] for c in plan["candidates"]}
    # 2026-12 保留最新 5 份（dec_snap_1..5），仅清理 dec_snap_6
    assert "dec_snap_6" in delete_ids
    for i in range(1, 6):
        assert f"dec_snap_{i}" not in delete_ids
    # 2026-11 按 period_end 降序保留全月封账版，清理较晚重拉的中旬版
    assert "nov_full_month" not in delete_ids
    assert "nov_mid_repull" in delete_ids

    engine.dispose()


# ======================================================================
# P1.5 + 方案 B.1: 多月趋势过滤残缺、跨年相邻月环比 + 多月导出 Excel
# ======================================================================
def test_p1_5_and_plan_b1_multi_month_strict_adjacent_mom_filter_incomplete_and_export_xlsx(tmp_path: Path) -> None:
    cfg, engine, ver_dec = _seed_version(tmp_path)
    snaps_root = Path(cfg.snapshots_dir).resolve()

    # 将初始快照设为 2025-12 完整 24 表，并再构造 2026-01（跨年相邻）、2026-03（跳月）、2026-02（仅 20 表非激活残缺草稿）
    with Session(engine) as session:
        v0 = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == ver_dec)).scalar_one()
        v0.target_month = "2025-12"
        v0.period_start = "2025-12-01"
        v0.period_end = "2025-12-31"
        v0.is_active = False
        # 补足 24 条 ok 文件记录使其为完整版
        for idx in range(1, EXPECTED_REPORT_COUNT + 1):
            session.add(
                DatasetFileORM(
                    version_id=ver_dec,
                    report_key=f"r_{idx:02d}",
                    filename=f"{idx:02d}.xlsx",
                    sha256=f"{idx:064x}",
                    size_bytes=100,
                    row_count=1,
                    parse_status="ok",
                    warnings_json="[]",
                )
            )
        session.commit()

    # 2026-01 完整 24/24（激活）
    _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="ver_2026_01",
        title="2026-01 完整版",
        source_type="weboperon",
        target_month="2026-01",
        ok_count=24,
        is_active=True,
        created_at_cn=datetime(2026, 1, 31, 18, 0, tzinfo=CN_TZ),
    )
    # 2026-02 非激活残缺草稿（20/24）-> 应被过滤不污染趋势线
    _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="ver_2026_02_inc",
        title="2026-02 残缺草稿",
        source_type="weboperon",
        target_month="2026-02",
        ok_count=20,
        is_active=False,
        created_at_cn=datetime(2026, 2, 20, 18, 0, tzinfo=CN_TZ),
    )
    # 2026-03 完整 24/24（与 2026-01 跳月）
    _seed_snapshot_with_facts_and_disk(
        engine,
        snaps_root,
        version_id="ver_2026_03",
        title="2026-03 完整版",
        source_type="weboperon",
        target_month="2026-03",
        ok_count=24,
        is_active=False,
        created_at_cn=datetime(2026, 3, 31, 18, 0, tzinfo=CN_TZ),
    )
    # 标记虚拟测试快照已检查 4411（无需解析占位假字节）
    with Session(engine) as session:
        for vid_flag in (ver_dec, "ver_2026_01", "ver_2026_02_inc", "ver_2026_03"):
            vr = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == vid_flag)).scalar_one()
            rec = json.loads(vr.reconciliation_json or "{}")
            rec["coupon_4411_checked"] = True
            vr.reconciliation_json = json.dumps(rec, ensure_ascii=False)
        session.commit()

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r104-mm-jwt-secret-key-at-least-32-bytes!",
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    app.state.auth_service.ensure_user(
        username="sup_wangyu",
        display_name="王宇",
        password="WangPass#2026",
        role="VIEWER",
        scope_supervisors=["王宇"],
    )
    tc = TestClient(app)
    h_admin = _login_hdr(tc, "admin", "AdminPass#2026")
    h_wang = _login_hdr(tc, "sup_wangyu", "WangPass#2026")

    r_mm = tc.get("/api/v1/dashboard/multi-month-trend", headers=h_admin)
    assert r_mm.status_code == 200
    body = r_mm.json()
    months = [s["month"] for s in body["series"]]
    assert months == ["2025-12", "2026-01", "2026-03"], f"残缺 2026-02 必须被过滤，实得: {months}"
    # 2025-12 -> 2026-01 跨年严格相邻，必须算出月环比
    assert body["series"][0]["sales_mom_pct"] is None
    assert body["series"][1]["sales_mom_pct"] is not None
    # 2026-01 -> 2026-03 跳月，月环比必须返回 None
    assert body["series"][2]["sales_mom_pct"] is None

    # 方案 B.1: 多月历史趋势导出 Excel（全区 + 受限账号行级隔离）
    r_xlsx = tc.get("/api/v1/dashboard/multi-month-trend/export-xlsx?months=2025-12,2026-01", headers=h_admin)
    assert r_xlsx.status_code == 200
    assert "spreadsheetml" in r_xlsx.headers.get("content-type", "")
    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content), data_only=True)
    assert wb.sheetnames == ["月度趋势明细", "趋势概览与筛选范围", "口径说明"]
    ws_detail = wb["月度趋势明细"]
    exported_months = [ws_detail.cell(row=r, column=1).value for r in range(2, ws_detail.max_row + 1)]
    assert exported_months == ["2025-12", "2026-01"]
    all_text = "\n".join(
        str(c) for s in wb.worksheets for row in s.iter_rows(values_only=True) for c in row if c is not None
    )
    assert not _PHONE_RE.search(all_text)
    wb.close()

    # 受限账号导出仅含其管辖范围
    r_xlsx_w = tc.get("/api/v1/dashboard/multi-month-trend/export-xlsx?months=2025-12,2026-01", headers=h_wang)
    assert r_xlsx_w.status_code == 200
    wb_w = openpyxl.load_workbook(io.BytesIO(r_xlsx_w.content), data_only=True)
    ws_sum_w = wb_w["趋势概览与筛选范围"]
    sum_txt_w = "\n".join(str(c) for row in ws_sum_w.iter_rows(values_only=True) for c in row if c is not None)
    assert "王宇" in sum_txt_w
    wb_w.close()

    engine.dispose()


# ======================================================================
# P1.6 + P1.8 + P1.9: 口径同步、AST 排序列保存视角、行级权限角色约束与全局写拦截
# ======================================================================
def test_p1_6_8_9_store_detail_caliber_ast_saved_view_and_role_scope_rules(tmp_path: Path) -> None:
    engine, app, tc, ver_id, hdrs = _make_app_and_users(tmp_path)

    # P1.6: 切换 wecom_mode="period_new" 与 points_digestion_mode="total_deduct_over_gain"，核对单店详情与线上页同步响应
    r_rule = tc.put(
        "/api/v1/rules/active",
        json={
            "name": "P1.6口径测试",
            "config": {
                "caliber": {
                    "wecom_mode": "period_new",
                    "points_digestion_mode": "total_deduct_over_gain",
                }
            },
        },
        headers=hdrs["admin"],
    )
    assert r_rule.status_code == 200

    sd = tc.get(f"/api/v1/dashboard/stores/沈阳测试A店K?version_id={ver_id}", headers=hdrs["admin"]).json()
    assert sd["online"]["wecom_mode"] == "period_new"
    assert sd["assets"]["points_digestion_mode"] == "total_deduct_over_gain"

    ol = tc.get(f"/api/v1/dashboard/online-sales?version_id={ver_id}", headers=hdrs["admin"]).json()
    assert ol["kpis"]["wecom"]["active_mode"] == "period_new"
    assert ol["kpis"]["wecom"]["unadded_period_cnt"] is not None

    # P1.8: 保存带个人 AST 派生列排序的常用视角 -> 201 成功
    r_layout = tc.put(
        "/api/v1/report-layout",
        json={
            "page": "overview",
            "layout": {
                "hidden_columns": [],
                "column_order": [],
                "derived_columns": [
                    {
                        "key": "derived_gap",
                        "label": "同比差额",
                        "expression": "sales_wan - prior_wan",
                        "unit": "万元",
                        "digits": 2,
                    }
                ],
            },
        },
        headers=hdrs["admin"],
    )
    assert r_layout.status_code == 200

    r_view_ok = tc.post(
        "/api/v1/views",
        json={
            "name": "按派生同比差额排序",
            "page_key": "overview",
            "view_spec": {"sort_by": "derived_gap", "sort_asc": False},
        },
        headers=hdrs["admin"],
    )
    assert r_view_ok.status_code == 201
    # 未声明的派生列仍必须拦截
    r_view_bad = tc.post(
        "/api/v1/views",
        json={
            "name": "非法派生列",
            "page_key": "overview",
            "view_spec": {"sort_by": "derived_nonexistent", "sort_asc": False},
        },
        headers=hdrs["admin"],
    )
    assert r_view_bad.status_code in (400, 422)

    # P1.9: POST/PUT /api/v1/admin/users 严禁给 ANALYST/ADMIN 绑定非空 scope_supervisors
    r_bad_create = tc.post(
        "/api/v1/admin/users",
        json={
            "username": "bad_analyst_scoped",
            "display_name": "非法受限分析师",
            "password": "Password123!",
            "role": "ANALYST",
            "scope_supervisors": ["王宇"],
        },
        headers=hdrs["admin"],
    )
    assert r_bad_create.status_code == 400

    # 已有受限 VIEWER 若直接提权为 ANALYST 而未清空 scope_supervisors -> 400
    users_list = tc.get("/api/v1/admin/users", headers=hdrs["admin"]).json()["users"]
    wang_id = next(u["user_id"] for u in users_list if u["username"] == "sup_wangyu")
    r_bad_promote = tc.put(
        f"/api/v1/admin/users/{wang_id}",
        json={"role": "ANALYST"},
        headers=hdrs["admin"],
    )
    assert r_bad_promote.status_code == 400

    # P1.9 纵深防御: 即使底层手工构造了受限 ANALYST，调用全局写接口与审计日志也一律 403
    app.state.auth_service.ensure_user(
        username="legacy_scoped_analyst",
        display_name="历史受限分析师",
        password="LegacyPass#2026",
        role="ANALYST",
        scope_supervisors=["王宇"],
    )
    h_legacy = _login_hdr(tc, "legacy_scoped_analyst", "LegacyPass#2026")
    assert tc.get("/api/v1/audit/logs", headers=h_legacy).status_code == 403
    assert tc.put("/api/v1/rules/active", json={"name": "非法修改", "config": {}}, headers=h_legacy).status_code == 403
    assert tc.post("/api/v1/rules/reset", headers=h_legacy).status_code == 403
    assert tc.put(
        "/api/v1/report-layout/shared",
        json={"page": "overview", "derived_columns": []},
        headers=h_legacy,
    ).status_code == 403

    engine.dispose()


# ======================================================================
# P2.2 / P2.5: 简报历史游标防截断 + NaN/Inf 防护 + 4404 本金含优惠本金
# ======================================================================
def test_p2_2_and_5_brief_history_cursor_nan_inf_and_4404_discount_principal(tmp_path: Path) -> None:
    cfg, engine, ver_id = _seed_version(tmp_path)

    # P2.2: 写入 1 条受限运营负责人的早期简报 + 40 条更新的全区简报，list_history(limit=5) 仍必须找回该负责人记录
    base_t = now_cn() - timedelta(hours=5)
    with Session(engine) as session:
        wang_row = AiReportORM(
            version_id=ver_id,
            rule_hash="rh_w",
            filter_hash="wang_scope",
            model_name="deterministic",
            prompt_tokens=0,
            completion_tokens=0,
            cost_rmb="0.0000",
            summary_markdown="# 王宇简报",
            anomalies_json="[]",
            facts_json=json.dumps({"filter_summary": {"scope_supervisors": ["王宇"], "scope_label": "运营负责人:王宇"}}),
            created_by="sup_wangyu",
            created_at=base_t,
        )
        session.add(wang_row)
        session.flush()
        wang_report_id = wang_row.id
        for idx in range(40):
            session.add(
                AiReportORM(
                    version_id=ver_id,
                    rule_hash="rh_a",
                    filter_hash=f"all_{idx}",
                    model_name="deterministic",
                    prompt_tokens=0,
                    completion_tokens=0,
                    cost_rmb="0.0000",
                    summary_markdown="# 全区简报",
                    anomalies_json="[]",
                    facts_json=json.dumps({"filter_summary": {"scope_supervisors": [], "scope_label": "全区域"}}),
                    created_by="admin",
                    created_at=base_t + timedelta(minutes=idx + 1),
                )
            )
        session.commit()

    rs_p22 = RuleStore(engine=engine)
    metrics = MetricsEngine(engine=engine, settings=cfg, rule_store=rs_p22)
    gw = LLMGateway(settings=cfg)
    brief_svc = AiBriefService(engine=engine, metrics_engine=metrics, rule_store=rs_p22, llm_gateway=gw)
    hist_wang = brief_svc.list_history(version_id=ver_id, limit=5, scope_supervisors=("王宇",))
    assert [h["id"] for h in hist_wang] == [wang_report_id]

    # P2.5: NaN / Inf 严禁流入 Decimal 解析与 AST 求值
    assert parse_decimal(float("nan")) is None
    assert parse_decimal(float("inf")) is None
    assert parse_decimal(float("-inf")) is None
    assert parse_decimal("NaN") is None
    assert parse_decimal("Infinity") is None

    val_nan = evaluate_formula_decimal(
        "sales_wan + prior_wan",
        {"sales_wan": float("nan"), "prior_wan": Decimal("10")},
        page="overview",
    )
    assert val_nan is None
    with pytest.raises(FormulaValidationError):
        evaluate_formula_decimal("sales_wan ** 2", {"sales_wan": Decimal("2")}, page="overview")

    # P2.5: parse_bi_4404 汇总 store_principal_recharge_yuan 必须包含优惠本金 + 普通本金
    p4404 = tmp_path / "4404_test.xlsx"
    p4404.write_bytes(
        _xlsx_bytes(
            {
                "储值卡-充值-阶段充值数据-店铺": [
                    ["区域", "店铺", "当期优惠本金", "当期本金", "当期赠金", "同期优惠本金", "同期本金", "同期赠金"],
                    ["子表头", "", "", "", "", "", "", ""],
                    ["王宇", "沈阳测试A店K", 1000.50, 2000.25, 300.00, 500.00, 1500.00, 100.00],
                ]
            }
        )
    )
    parsed_4404 = parse_bi_4404(p4404, pii_salt="salt")
    assert parsed_4404.reconciliation["store_principal_recharge_yuan"] == "3000.75"

    engine.dispose()


# ======================================================================
# 方案 B.2: 全角色自助修改密码
# ======================================================================
def test_plan_b2_self_service_change_password(tmp_path: Path) -> None:
    engine, app, tc, _ver_id, hdrs = _make_app_and_users(tmp_path)

    # 1. 输入校验（extra='forbid'、长度不足 8、旧密码错误、新旧密码相同）
    assert (
        tc.post(
            "/api/v1/auth/change-password",
            json={"old_password": "WangPass#2026", "new_password": "NewPass#2026", "extra": 1},
            headers=hdrs["wangyu"],
        ).status_code
        == 422
    )
    assert (
        tc.post(
            "/api/v1/auth/change-password",
            json={"old_password": "WangPass#2026", "new_password": "short"},
            headers=hdrs["wangyu"],
        ).status_code
        == 422
    )
    assert (
        tc.post(
            "/api/v1/auth/change-password",
            json={"old_password": "WrongOldPassword!", "new_password": "NewWangPass#2026"},
            headers=hdrs["wangyu"],
        ).status_code
        == 400
    )
    assert (
        tc.post(
            "/api/v1/auth/change-password",
            json={"old_password": "WangPass#2026", "new_password": "WangPass#2026"},
            headers=hdrs["wangyu"],
        ).status_code
        == 400
    )

    # 2. 受限 VIEWER 自助修改密码成功 -> 写入 PASSWORD_CHANGED 审计 -> 旧密码登录被拒，新密码登录成功
    r_ok = tc.post(
        "/api/v1/auth/change-password",
        json={"old_password": "WangPass#2026", "new_password": "NewWangPass#2026"},
        headers=hdrs["wangyu"],
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True

    assert tc.post("/api/v1/auth/login", json={"username": "sup_wangyu", "password": "WangPass#2026"}).status_code == 401
    assert tc.post("/api/v1/auth/login", json={"username": "sup_wangyu", "password": "NewWangPass#2026"}).status_code == 200

    with Session(engine) as session:
        logs = session.execute(select(AuditLogORM).where(AuditLogORM.action == "PASSWORD_CHANGED")).scalars().all()
        assert len(logs) == 1
        assert logs[0].actor_username == "sup_wangyu"

    engine.dispose()


# ======================================================================
# 方案 B.3: 序时进度参考线与达成预警基准切换
# ======================================================================
def test_plan_b3_time_pace_benchmark_and_anomaly_switch(tmp_path: Path) -> None:
    cfg, engine, ver_id = _seed_version(tmp_path)
    # 设定快照周期为 2026-12-01 ~ 2026-12-10（10/31 = 32.26% 序时进度），
    # 门店A 完成率 50%（> 32.26%，超序时 +17.74pp），门店B 完成率 18%（落后序时 -14.26pp）
    with Session(engine) as session:
        ver = session.execute(select(DatasetVersionORM).where(DatasetVersionORM.version_id == ver_id)).scalar_one()
        ver.period_start = "2026-12-01"
        ver.period_end = "2026-12-10"
        m_a = session.execute(
            select(FactStoreMonthlyORM).where(
                FactStoreMonthlyORM.version_id == ver_id,
                FactStoreMonthlyORM.store_name == "沈阳测试A店K",
            )
        ).scalar_one()
        m_a.target_yuan = "1000000.00"
        m_a.sales_yuan = "500000.00"  # 50.00%
        m_b = session.execute(
            select(FactStoreMonthlyORM).where(
                FactStoreMonthlyORM.version_id == ver_id,
                FactStoreMonthlyORM.store_name == "长春测试B店L",
            )
        ).scalar_one()
        m_b.target_yuan = "1000000.00"
        m_b.sales_yuan = "180000.00"  # 18.00%
        session.commit()

    rs = RuleStore(engine=engine)
    metrics = MetricsEngine(engine=engine, settings=cfg, rule_store=rs)

    # 1. 默认 monthly_target 口径下：全区 34.00% 低于 60% 红线，触发红灯，但仍透出序时进度参考值
    flt = DashboardFilter(version_id=ver_id)
    ov_default = metrics.get_overview(flt)
    comp_def = ov_default["kpis"]["completion"]
    assert comp_def["benchmark_mode"] == "monthly_target"
    assert comp_def["elapsed_days"] == 10
    assert comp_def["total_month_days"] == 31
    assert comp_def["time_pace_pct"] == 32.26
    assert comp_def["rate_pct"] == 34.0  # (50 + 18) / 200 = 34.00%
    assert comp_def["pace_gap_pp"] == 1.74  # 34.00 - 32.26

    _pid, _pname, active_cfg_def = rs.get_active_profile()
    _fb_def, anm_def = build_fact_bundle_and_anomalies(
        overview=ov_default,
        online=metrics.get_online_sales(flt),
        member_structure=metrics.get_member_structure(flt),
        member_assets=metrics.get_member_assets(flt),
        thresholds=active_cfg_def.thresholds,
        filter_summary={"scope_label": "全区域"},
    )
    region_def = [a for a in anm_def if a["dimension"] == "region" and a["metric_label"] == "整体目标完成率"]
    assert len(region_def) == 1 and region_def[0]["severity"] == "red"

    # 2. 切换为 time_pace 序时进度基准：
    #    - 全区 34.00% >= 序时 32.26% -> 不再误报全区红灯！
    #    - 门店A 50.00%（+17.74pp）列为标杆不告警；门店B 18.00%（-14.26pp < -10pp）精准报滞后告警！
    rs.update_active_profile(
        RuleProfileConfig(caliber=CaliberSwitches(completion_benchmark_mode="time_pace")),
        name="序时进度模式",
        actor_username="admin",
        actor_role="ADMIN",
    )
    ov_pace = metrics.get_overview(flt)
    assert ov_pace["kpis"]["completion"]["benchmark_mode"] == "time_pace"
    _pid2, _pname2, active_cfg_pace = rs.get_active_profile()
    _fb_pace, anm_pace = build_fact_bundle_and_anomalies(
        overview=ov_pace,
        online=metrics.get_online_sales(flt),
        member_structure=metrics.get_member_structure(flt),
        member_assets=metrics.get_member_assets(flt),
        thresholds=active_cfg_pace.thresholds,
        filter_summary={"scope_label": "全区域"},
    )
    region_pace_risk = [
        a
        for a in anm_pace
        if a["dimension"] == "region" and a["metric_label"] == "整体序时达成进度" and a["severity"] in ("red", "amber")
    ]
    assert region_pace_risk == [], "超过序时进度时全区不应误报红黄预警"
    store_pace_lag = [
        a
        for a in anm_pace
        if a["dimension"] == "store" and a["metric_label"] == "单店序时达成进度" and a["severity"] in ("amber", "red")
    ]
    assert [a["target_name"] for a in store_pace_lag] == ["长春测试B店L"]
    store_pace_star = [
        a
        for a in anm_pace
        if a["dimension"] == "store" and a["metric_label"] == "单店序时达成进度" and a["severity"] == "green"
    ]
    assert [a["target_name"] for a in store_pace_star] == ["沈阳测试A店K"]

    engine.dispose()


# ======================================================================
# 前端改动静态契约核验与版本冻结守卫
# ======================================================================
def test_r10_4_frontend_static_contracts_and_version_frozen() -> None:
    assert APP_VERSION == "1.0.2"
    pkg_json = json.loads((_REPO_ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    assert pkg_json["version"] == "1.0.2"

    # 表单弹窗 ChangePasswordModal 严禁点击外部遮罩关闭
    cp_modal = (_REPO_ROOT / "frontend/src/components/ChangePasswordModal.vue").read_text(encoding="utf-8")
    assert "@click.self" not in cp_modal
    assert "Escape" in cp_modal

    # App.vue 状态同步与切换激活版本
    app_vue = (_REPO_ROOT / "frontend/src/App.vue").read_text(encoding="utf-8")
    assert "dataSyncVersion" in app_vue
    assert "resetFilterState" in app_vue
    assert "preferActive" in app_vue
    assert "ChangePasswordModal" in app_vue

    # DataCenterView: 限本辖区范围、禁用原件下载、工作时段配置与静默刷新
    dc_vue = (_REPO_ROOT / "frontend/src/views/DataCenterView.vue").read_text(encoding="utf-8")
    assert "限本辖区范围" in dc_vue
    assert "work_start_hour" in dc_vue
    assert "work_end_hour" in dc_vue

    # MultiMonthTrendPage: 导出 Excel 与 dataSyncVersion 同步
    mm_vue = (_REPO_ROOT / "frontend/src/views/MultiMonthTrendPage.vue").read_text(encoding="utf-8")
    assert "exportMultiMonthTrendXlsx" in mm_vue
    assert "dataSyncVersion" in mm_vue

    # MemberStructurePage: 透明展示金卡生日：—
    ms_vue = (_REPO_ROOT / "frontend/src/views/MemberStructurePage.vue").read_text(encoding="utf-8")
    assert "金卡生日：" in ms_vue
    assert "gold_birthday_note" in ms_vue

    # RuleWorkbenchView: 线下门店（POS）只读标注与序时进度开关
    rw_vue = (_REPO_ROOT / "frontend/src/views/RuleWorkbenchView.vue").read_text(encoding="utf-8")
    assert "线下门店（POS）" in rw_vue
    assert "预置参考口径（只读展示）" in rw_vue
    assert "completion_benchmark_mode" in rw_vue
    assert "time_pace" in rw_vue

    # UserAccessModal: 非只读角色锁定全区域
    ua_vue = (_REPO_ROOT / "frontend/src/components/UserAccessModal.vue").read_text(encoding="utf-8")
    assert "仅只读角色支持限定运营负责人范围" in ua_vue
    assert "管理员/分析师固定为全区权限" in ua_vue
