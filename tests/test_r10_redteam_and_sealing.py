# -*- coding: utf-8 -*-
"""R10 · 计算精度、防幻觉、防 PII 泄密、行级权限隔离、迁移验真与部署编排红队封板测试。"""
from __future__ import annotations

from decimal import Decimal
import io
import json
from pathlib import Path
import re
from typing import Any

from fastapi.testclient import TestClient
import httpx
import openpyxl
from pydantic import SecretStr
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from backend.version import APP_VERSION
from core.ast_formula import FormulaValidationError, validate_formula_expression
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
    RuleProfileORM,
    SavedViewORM,
    UpstreamConnectionORM,
    init_database,
)
from core.llm_gateway import (
    InnerModelHostForbiddenError,
    LLMGateway,
    LLMRuntimeConfigStore,
    LLMRuntimeConfigUpdate,
)
from core.metrics_engine import DashboardFilter, MetricsEngine
from core.parsers import verify_batch_reconciliation
from core.settings import AppSettings
from core.snapshot_service import SnapshotService
from core.time_utils import now_cn
from scripts.migrate_sqlite_to_pg import ALL_12_TABLES, migrate_sqlite_to_postgres

_REPO_ROOT = Path(__file__).resolve().parents[1]
_PHONE_RE = re.compile(r"(?<![0-9a-fA-F])1[3-9]\d{9}(?![0-9a-fA-F])")
_SUMMARY_MARKERS = ("合计", "总计", "整体 - 汇总", "Grand Total")


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _assert_no_plaintext_phone(text_blob: str, context_label: str) -> None:
    matches = _PHONE_RE.findall(text_blob)
    assert not matches, f"[{context_label}] 检测到疑似 11 位明文手机号 PII 泄露: {matches[:5]}"


def _extract_xlsx_text(xlsx_bytes: bytes) -> str:
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    chunks: list[str] = []
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            for cell in row:
                if cell is not None:
                    chunks.append(str(cell))
    wb.close()
    return "\n".join(chunks)


# ==============================================================================
# 1. 计算精度红线：四方 6 位小数零漂移、汇总行剥离、加权比率严禁算术平均、分母零返回 None
# ==============================================================================


def test_r10_redteam_precision_four_way_summary_stripping_weighted_ratio_and_zero_denom(
    tmp_path: Path,
    live_24_parsed: dict[str, Any],
    live_24_db_copy: tuple[AppSettings, Any, str, dict[str, Any]],
) -> None:
    # 1A. 真机 24 表四方核心销售 6 位小数零漂移 + 汇总行物理剥离
    recon = verify_batch_reconciliation(live_24_parsed)
    assert recon["all_passed"] is True
    assert recon["core_sales_exact_match"] is True
    four_way = recon["four_way_sales_wan"]["core_sources"]
    assert four_way["bi_2106_current"] == "1757.377213"
    assert four_way["bi_4203_current"] == "1757.377213"
    assert four_way["bi_2101_area_current"] == "1757.377213"
    assert four_way["bi_2101_store_current"] == "1757.377213"

    _, live_engine, live_ver, _ = live_24_db_copy
    with Session(live_engine) as session:
        store_names = [
            str(r[0])
            for r in session.execute(select(DimStoreORM.store_name).where(DimStoreORM.version_id == live_ver)).all()
        ]
        assert len(store_names) > 60
        for sname in store_names:
            for marker in _SUMMARY_MARKERS:
                assert marker not in sname, f"汇总行未被物理剥离: {sname}"

    # 1B. 加权比率严禁算术平均 + 分母为 0 统一返回 None
    db_path = tmp_path / "weighted_zero.db"
    cfg = AppSettings(sqlite_db_path=str(db_path), snapshots_dir=str(tmp_path / "snaps"), model_env="demo")
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    ver_id = "ver_weighted_zero"
    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=ver_id,
                title="加权比率与分母零精度红线测试",
                source_type="upload",
                target_month="2026-12",
                period_start="2026-12-01",
                period_end="2026-12-23",
                area_code="QY1201",
                status="ready",
                is_active=True,
                snapshot_dir=str(tmp_path),
                created_by="tester",
                created_at=now_cn(),
            )
        )
        # 门店 A：小体量 10/100=10%；门店 B：大体量 900/1000=90%
        # 严禁算术平均 (10%+90%)/2=50%，真加权汇总必须是 910/1100 = 82.73%
        session.add_all(
            [
                DimStoreORM(
                    version_id=ver_id,
                    store_name="测试A店",
                    supervisor="王宇",
                    line_name="KR",
                    brand_code="K",
                    brand_name="Koradior",
                    biz_type="百货",
                ),
                DimStoreORM(
                    version_id=ver_id,
                    store_name="测试B店",
                    supervisor="王宇",
                    line_name="KR",
                    brand_code="K",
                    brand_name="Koradior",
                    biz_type="百货",
                ),
                FactStoreMonthlyORM(
                    version_id=ver_id,
                    store_name="测试A店",
                    target_yuan="1000000.00",
                    sales_yuan="100000.00",
                    prior_2101_yuan="200000.00",
                    orders_cnt=10,
                    units_cnt=20,
                    eeka_mall_sales_yuan="10000.00",
                    brand_mall_sales_yuan="0.00",
                    prior_mall_sales_yuan="10000.00",
                    new_member_paid_cnt=10,
                    wecom_added_cum_cnt=1,
                    wecom_added_period_cnt=1,
                    ec_moment_target_cnt=10,
                    ec_moment_done_cnt=1,
                    ec_chat_target_cnt=0,
                    ec_chat_done_cnt=0,
                    ec_invite_target_cnt=10,
                    ec_invite_done_cnt=1,
                    points_gain=100,
                    points_used=10,
                    points_total_deduct=10,
                ),
                FactStoreMonthlyORM(
                    version_id=ver_id,
                    store_name="测试B店",
                    target_yuan="10000000.00",
                    sales_yuan="9000000.00",
                    prior_2101_yuan="8000000.00",
                    orders_cnt=900,
                    units_cnt=2700,
                    eeka_mall_sales_yuan="900000.00",
                    brand_mall_sales_yuan="0.00",
                    prior_mall_sales_yuan="490000.00",
                    new_member_paid_cnt=100,
                    wecom_added_cum_cnt=90,
                    wecom_added_period_cnt=90,
                    ec_moment_target_cnt=100,
                    ec_moment_done_cnt=90,
                    ec_chat_target_cnt=0,
                    ec_chat_done_cnt=0,
                    ec_invite_target_cnt=100,
                    ec_invite_done_cnt=90,
                    points_gain=1000,
                    points_used=900,
                    points_total_deduct=900,
                ),
            ]
        )
        session.commit()

    me = MetricsEngine(engine=engine, settings=cfg)
    ov = me.get_overview(DashboardFilter(version_id=ver_id))
    # 910 / 1100 = 82.73%（绝非算术平均 50.00%）
    assert ov["kpis"]["completion"]["rate_pct"] == pytest.approx(82.73, abs=0.01)
    assert ov["kpis"]["completion"]["rate_pct"] != pytest.approx(50.0, abs=1.0)
    # 910 / 820 - 1 = +10.98%
    assert ov["kpis"]["sales"]["yoy_pct"] == pytest.approx(10.98, abs=0.01)

    onl = me.get_online_sales(DashboardFilter(version_id=ver_id))
    # 企微: (1+90)/(10+100)=82.73%；任务: (1+90)/(10+100)=82.73%；邀约: 82.73%
    assert onl["kpis"]["wecom"]["active_rate_pct"] == pytest.approx(82.73, abs=0.01)
    assert onl["kpis"]["task_exec"]["rate_pct"] == pytest.approx(82.73, abs=0.01)
    assert onl["kpis"]["invite_maintenance"]["rate_pct"] == pytest.approx(82.73, abs=0.01)

    ma = me.get_member_assets(DashboardFilter(version_id=ver_id))
    assert ma["kpis"]["points_digestion"]["rate_pct"] == pytest.approx(82.73, abs=0.01)

    # 1C. 全零分母版本：所有比率必须返回 None，严禁抛除零异常或返回 NaN/0.0
    ver_zero = "ver_all_zero_denom"
    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=ver_zero,
                title="零分母边界测试",
                source_type="upload",
                target_month="2026-11",
                period_start="2026-11-01",
                period_end="2026-11-30",
                area_code="QY1201",
                status="ready",
                is_active=False,
                snapshot_dir=str(tmp_path),
                created_by="tester",
                created_at=now_cn(),
            )
        )
        session.add(
            DimStoreORM(
                version_id=ver_zero,
                store_name="零分母门店",
                supervisor="罗爽",
                line_name="N",
                brand_code="N",
                brand_name="NAERSI",
                biz_type="购物中心",
            )
        )
        session.add(
            FactStoreMonthlyORM(
                version_id=ver_zero,
                store_name="零分母门店",
                target_yuan="0.00",
                sales_yuan="0.00",
                prior_2101_yuan="0.00",
                orders_cnt=0,
                units_cnt=0,
                eeka_mall_sales_yuan="0.00",
                brand_mall_sales_yuan="0.00",
                prior_mall_sales_yuan="0.00",
                new_member_paid_cnt=0,
                wecom_added_cum_cnt=0,
                ec_moment_target_cnt=0,
                ec_chat_target_cnt=0,
                ec_invite_target_cnt=0,
                recharge_principal_yuan="0.00",
                recharge_prior_yuan="0.00",
                points_gain=0,
                points_used=0,
            )
        )
        session.commit()

    ov_z = me.get_overview(DashboardFilter(version_id=ver_zero, hide_closed_zero=False))
    assert ov_z["kpis"]["completion"]["rate_pct"] is None
    assert ov_z["kpis"]["sales"]["yoy_pct"] is None
    assert ov_z["kpis"]["basket"]["atv_yuan"] is None
    assert ov_z["kpis"]["basket"]["upt"] is None

    onl_z = me.get_online_sales(DashboardFilter(version_id=ver_zero, hide_closed_zero=False))
    assert onl_z["kpis"]["mall_sales"]["share_of_total_sales_pct"] is None
    assert onl_z["kpis"]["mall_sales"]["yoy_pct"] is None
    assert onl_z["kpis"]["wecom"]["active_rate_pct"] is None
    assert onl_z["kpis"]["task_exec"]["rate_pct"] is None
    assert onl_z["kpis"]["invite_maintenance"]["rate_pct"] is None

    ma_z = me.get_member_assets(DashboardFilter(version_id=ver_zero, hide_closed_zero=False))
    assert ma_z["kpis"]["recharge"]["yoy_pct"] is None
    assert ma_z["kpis"]["points_digestion"]["rate_pct"] is None

    engine.dispose()


# ==============================================================================
# 2. 防幻觉红线：LLM 编造数字/无效 fact_id 定向修正 1 次仍不过 → 强制降级确定性简报
# ==============================================================================


def test_r10_redteam_anti_hallucination_repair_and_forced_deterministic_fallback(
    live_24_db_copy: tuple[AppSettings, Any, str, dict[str, Any]],
) -> None:
    cfg, engine, ver_id, _ = live_24_db_copy
    call_count = 0

    def _always_hallucinating_llm(_req: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        fake_payload = json.dumps(
            {
                "headline": "东北区域阶段达成8888.88万元 [F888]",
                "executive_summary": "本期完成率99.99% [F888]，总达成8888.88万元。",
                "highlights": [
                    {"title": "虚假亮点", "detail": "达成8888.88万元 [F888]", "fact_ids": ["F888"]}
                ],
                "risks": [],
                "action_plan": [
                    {
                        "owner_role": "运营负责人",
                        "action": "保持当前节奏",
                        "expected_impact": "增收8888.88万元",
                        "fact_ids": ["F888"],
                    }
                ],
            },
            ensure_ascii=False,
        )
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4.1-Flash-1214",
                "choices": [{"message": {"content": fake_payload}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 200, "total_tokens": 700},
            },
        )

    inner_cfg = cfg.model_copy(
        update={
            "model_env": "prod",
            "strict_inner_model_only": True,
            "private_api_key": SecretStr("sk-inner-redteam-secret-888888"),
        }
    )
    gw = LLMGateway(settings=inner_cfg, transport=httpx.MockTransport(_always_hallucinating_llm))
    app = create_backend_app(
        settings=inner_cfg,
        engine=engine,
        llm_gateway=gw,
        master_key=generate_master_key(),
        jwt_secret="r10-redteam-jwt-secret-key-at-least-32-bytes",
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="Admin#2026", role="ADMIN")
    client = TestClient(app)
    hdr = _login(client, "admin", "Admin#2026")

    resp = client.post(
        "/api/v1/ai/brief/generate",
        headers=hdr,
        json={"version_id": ver_id, "force_refresh": True, "force_deterministic": False},
    )
    assert resp.status_code == 201, resp.text
    rep = resp.json()["report"]
    # 首次调用 + 1 次定向回灌修正 = 2 次调用；复核仍不通过，必须强制降级为确定性规则简报
    assert call_count == 2
    assert rep["generation_mode"] in ("deterministic", "deterministic_fallback")
    assert rep["fact_verification_passed"] is True
    assert rep["fallback_reason"]
    assert "8888.88" not in rep["summary_markdown"]
    assert "F888" not in rep["summary_markdown"]

    # 导出 Markdown 也绝不含编造数字或明文手机号
    exp = client.get(f"/api/v1/ai/brief/{rep['id']}/export", headers=hdr)
    assert exp.status_code == 200
    md_text = exp.content.decode("utf-8")
    assert "8888.88" not in md_text
    assert "F888" not in md_text
    _assert_no_plaintext_phone(md_text, "ai_brief_export_md")

    # 校验数据库持久化内容也零编造数字
    with Session(engine) as session:
        row = session.execute(select(AiReportORM).where(AiReportORM.id == rep["id"])).scalar_one()
        assert "8888.88" not in row.summary_markdown
        assert "F888" not in row.summary_markdown


# ==============================================================================
# 3. 安全与隐私红线：零明文 PII、SecretStr/AES-GCM 零回显、STRICT_INNER、AST 注入、全路由行级隔离
# ==============================================================================


def test_r10_redteam_zero_pii_secret_masking_strict_inner_ast_and_full_route_isolation(
    live_24_db_copy: tuple[AppSettings, Any, str, dict[str, Any]],
) -> None:
    cfg, engine, ver_id, _ = live_24_db_copy
    master_key = generate_master_key()
    secret_private = "sk-redteam-private-never-leak-991122"
    secret_zhipu = "sk-redteam-zhipu-never-leak-774455"
    secret_upstream_key = "wo_ro_redteam_upstream_secret_665544"
    secret_runtime_llm = "sk-redteam-runtime-llm-secret-332211"

    strict_cfg = AppSettings(
        sqlite_db_path=cfg.sqlite_db_path,
        snapshots_dir=cfg.snapshots_dir,
        pii_hash_salt=cfg.pii_hash_salt,
        model_env="prod",
        strict_inner_model_only=True,
        private_api_key=SecretStr(secret_private),
        zhipu_api_key=SecretStr(secret_zhipu),
    )

    # 3A. SecretStr 屏蔽 repr/str/model_dump 明文泄露
    assert secret_private not in repr(strict_cfg)
    assert secret_zhipu not in repr(strict_cfg)
    assert secret_private not in str(strict_cfg)
    assert secret_zhipu not in str(strict_cfg)

    # 拦截一切真实外网调用（若触发任何公网请求立即失败）
    def _fail_if_called(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"STRICT_INNER_MODEL_ONLY 下严禁向公网发起请求: {req.url}")

    gw = LLMGateway(settings=strict_cfg, transport=httpx.MockTransport(_fail_if_called))
    app = create_backend_app(
        settings=strict_cfg,
        engine=engine,
        llm_gateway=gw,
        master_key=master_key,
        jwt_secret="r10-security-jwt-secret-key-at-least-32-bytes",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="Admin#2026", role="ADMIN")
    auth.ensure_user(
        username="sup_wang",
        display_name="王宇负责人",
        password="Wang#2026",
        role="VIEWER",
        scope_supervisors=["王宇"],
    )
    client = TestClient(app)

    h_admin = _login(client, "admin", "Admin#2026")
    h_wang = _login(client, "sup_wang", "Wang#2026")

    # 3B. AES-256-GCM 凭证入库与 API/DB/审计日志零明文回显
    up_conn = client.put(
        "/api/v1/upstream/connections",
        headers=h_admin,
        json={
            "name": "weboperon-103",
            "base_url": "http://10.0.2.103",
            "tenant_id": "tenant_a",
            "username": "readonly",
            "api_key": secret_upstream_key,
            "default_area_code": "QY1201",
            "is_default": True,
            "is_enabled": True,
        },
    )
    assert up_conn.status_code == 200, up_conn.text
    assert secret_upstream_key not in up_conn.text

    conns_resp = client.get("/api/v1/upstream/connections", headers=h_admin)
    assert conns_resp.status_code == 200
    assert secret_upstream_key not in conns_resp.text

    upd_llm = client.put(
        "/api/v1/ai/model-config",
        headers=h_admin,
        json={
            "env": "prod",
            "base_url": "http://10.0.2.81:3000/v1",
            "model_name": "DeepSeek-V4.1-Flash-1214",
            "api_key": secret_runtime_llm,
            "timeout_sec": 60,
            "price_in_per_1m": 2.0,
            "price_out_per_1m": 8.0,
            "reasoning_effort": "low",
        },
    )
    assert upd_llm.status_code == 200, upd_llm.text
    assert secret_runtime_llm not in upd_llm.text
    assert secret_private not in upd_llm.text

    llm_get = client.get("/api/v1/ai/model-config", headers=h_admin)
    assert llm_get.status_code == 200
    assert secret_runtime_llm not in llm_get.text
    assert secret_private not in llm_get.text

    audit_resp = client.get("/api/v1/audit/logs?limit=50", headers=h_admin)
    assert audit_resp.status_code == 200
    for forbidden_secret in (secret_private, secret_zhipu, secret_upstream_key, secret_runtime_llm):
        assert forbidden_secret not in audit_resp.text

    with Session(engine) as session:
        uc_row = session.execute(select(UpstreamConnectionORM).where(UpstreamConnectionORM.name == "weboperon-103")).scalar_one()
        assert secret_upstream_key.encode("utf-8") not in bytes(uc_row.password_ciphertext)
        rp_rows = session.execute(select(RuleProfileORM).where(RuleProfileORM.rule_type == "llm_runtime_config")).scalars().all()
        for rp in rp_rows:
            assert secret_runtime_llm not in rp.config_json

    # 3C. STRICT_INNER_MODEL_ONLY=1 拦截所有公网端点（直连网关 + /ai/model-config/probe）
    for pub_url in (
        "https://open.bigmodel.cn/api/paas/v4",
        "https://api.openai.com/v1",
        "https://api.siliconflow.cn/v1",
    ):
        probe = client.post(
            "/api/v1/ai/model-config/probe",
            headers=h_admin,
            json={
                "env": "demo",
                "base_url": pub_url,
                "model_name": "glm-5.3-flash",
                "api_key": secret_zhipu,
            },
        )
        assert probe.status_code == 403, f"公网端点未被 STRICT_INNER_MODEL_ONLY 拦截: {pub_url} -> {probe.status_code}"

    strict_demo_gw = LLMGateway(
        settings=strict_cfg.model_copy(update={"model_env": "demo"}),
        transport=httpx.MockTransport(_fail_if_called),
    )
    with pytest.raises(InnerModelHostForbiddenError):
        strict_demo_gw.chat([{"role": "user", "content": "ping"}])

    # 3D. 全站 API 响应与四页 Excel 导出零 11 位明文手机号 PII（基于真实 24 表含 4407/4113/4404/2106/POS）
    all_api_checks = [
        f"/api/v1/dashboard/filters?version_id={ver_id}",
        f"/api/v1/dashboard/overview?version_id={ver_id}",
        f"/api/v1/dashboard/online-sales?version_id={ver_id}",
        f"/api/v1/dashboard/member-structure?version_id={ver_id}",
        f"/api/v1/dashboard/member-assets?version_id={ver_id}",
        f"/api/v1/dashboard/multi-month-trend",
        f"/api/v1/snapshots/{ver_id}",
        f"/api/v1/rules/active",
        f"/api/v1/ai/brief/current?version_id={ver_id}",
        f"/api/v1/audit/logs?limit=50",
    ]
    for path in all_api_checks:
        r = client.get(path, headers=h_admin)
        assert r.status_code == 200, f"{path} failed: {r.text}"
        _assert_no_plaintext_phone(r.text, path)

    for page_key in ("overview", "online_sales", "member_structure", "member_assets"):
        exp_xlsx = client.get(f"/api/v1/dashboard/export-xlsx?page={page_key}&version_id={ver_id}", headers=h_admin)
        assert exp_xlsx.status_code == 200
        _assert_no_plaintext_phone(_extract_xlsx_text(exp_xlsx.content), f"export_xlsx:{page_key}")

    # 3E. AST 派生公式红队注入全拦截（API 400 + 内核 FormulaValidationError）
    injection_matrix = [
        "eval('1+1')",
        "exec('import os')",
        "__import__('os').popen('whoami').read()",
        "sales_wan.__class__.__mro__",
        "sales_wan[0]",
        "sales_wan ** 999999",
        "(lambda x: x * 2)(sales_wan)",
        "[x for x in [1, 2, 3]]",
        "True + sales_wan",
        "'malicious'",
        "points_gain + 1",
        "nonexistent_col + 1",
    ]
    for bad_expr in injection_matrix:
        with pytest.raises(FormulaValidationError):
            validate_formula_expression(bad_expr, "overview")
        val_resp = client.post(
            "/api/v1/report-layout/validate-formula",
            headers=h_admin,
            json={"page": "overview", "expression": bad_expr, "digits": 2},
        )
        assert val_resp.status_code == 422, f"AST 注入未被 422 拦截: {bad_expr} -> {val_resp.status_code}"

    # 3F. 运营负责人 scope_supervisors 全路由行级越权拦截
    admin_ov = client.get(f"/api/v1/dashboard/overview?version_id={ver_id}", headers=h_admin).json()
    other_store_row = next(r for r in admin_ov["store_rows"] if r["supervisor"] != "王宇")
    other_sup = other_store_row["supervisor"]
    other_store_name = other_store_row["store_name"]

    # ① 筛选器候选
    flt_w = client.get(f"/api/v1/dashboard/filters?version_id={ver_id}", headers=h_wang).json()
    assert flt_w["options"]["supervisors"] == ["王宇"]

    # ② 四页看板：不传 supervisor 时严格只含王宇辖区；越权传 supervisor=other_sup 时交集为空，零越权门店
    for ep in ("overview", "online-sales", "member-structure", "member-assets"):
        r_default = client.get(f"/api/v1/dashboard/{ep}?version_id={ver_id}", headers=h_wang)
        assert r_default.status_code == 200
        default_rows = r_default.json()["store_rows"]
        assert len(default_rows) > 0
        assert all(row["supervisor"] == "王宇" for row in default_rows), f"{ep} 默认查询泄露非授权运营负责人门店"

        r_other = client.get(f"/api/v1/dashboard/{ep}?version_id={ver_id}&supervisor={other_sup}", headers=h_wang)
        assert r_other.status_code == 200
        assert r_other.json()["store_rows"] == [], f"{ep} 越权查询其他运营负责人应返回空交集"

    # ③ 单店详情越权访问非本辖区门店 -> 403/404 拦截
    r_detail = client.get(f"/api/v1/dashboard/stores/{other_store_name}?version_id={ver_id}", headers=h_wang)
    assert r_detail.status_code in (403, 404)

    # ④ Excel 导出越权传 supervisor=other_sup -> 导出表格零越权门店
    r_exp_w = client.get(
        f"/api/v1/dashboard/export-xlsx?page=overview&version_id={ver_id}&supervisor={other_sup}",
        headers=h_wang,
    )
    assert r_exp_w.status_code == 200
    exp_txt_w = _extract_xlsx_text(r_exp_w.content)
    assert other_store_name not in exp_txt_w

    # ⑤ AI 简报越权尝试生成其他负责人 -> 仅允许规则快速模式且被锁定在王宇辖区
    r_brief_w = client.post(
        "/api/v1/ai/brief/generate",
        headers=h_wang,
        json={"version_id": ver_id, "supervisor": other_sup, "force_deterministic": True},
    )
    assert r_brief_w.status_code == 201
    brief_w = r_brief_w.json()["report"]
    assert brief_w["filter_summary"]["scope_supervisors"] == ["王宇"]
    assert other_store_name not in brief_w["summary_markdown"]

    # ⑥ 智能视角 NL 尝试切换其他负责人 -> 拒绝或裁剪并提示越权
    r_nl_w = client.post(
        "/api/v1/ai/view-patch",
        headers=h_wang,
        json={"query": f"只看{other_sup}负责的门店按达成降序", "current_page": "overview", "version_id": ver_id},
    )
    assert r_nl_w.status_code == 200
    nl_data = r_nl_w.json()
    assert nl_data["patch"]["supervisor"] != other_sup
    assert nl_data["scope_blocked"] is True

    # ⑦ 常用视角尝试保存越权负责人 -> 403 拒绝
    r_view_w = client.post(
        "/api/v1/views",
        headers=h_wang,
        json={
            "name": "越权视角",
            "page_key": "overview",
            "is_shared": False,
            "view_spec": {"supervisor": other_sup},
        },
    )
    assert r_view_w.status_code == 403

    # ⑧ 多月趋势：不传 supervisor 严格仅汇总王宇（<全区 1757 万）；越权传 other_sup 交集为空（0 万/0 店）
    r_mm_default = client.get("/api/v1/dashboard/multi-month-trend", headers=h_wang)
    r_mm_wang = client.get("/api/v1/dashboard/multi-month-trend?supervisor=王宇", headers=h_wang)
    r_mm_other = client.get(f"/api/v1/dashboard/multi-month-trend?supervisor={other_sup}", headers=h_wang)
    assert r_mm_default.status_code == 200 and r_mm_wang.status_code == 200 and r_mm_other.status_code == 200
    assert r_mm_default.json()["series"][0]["sales_wan"] == r_mm_wang.json()["series"][0]["sales_wan"]
    assert 0 < r_mm_default.json()["series"][0]["sales_wan"] < 1757.0
    assert r_mm_other.json()["series"][0]["sales_wan"] == 0.0
    assert r_mm_other.json()["series"][0]["matched_store_count"] == 0

    # ⑨ AST 公式试算与规则门店列表 -> 仅限王宇辖区门店
    r_vf_w = client.post(
        "/api/v1/report-layout/validate-formula",
        headers=h_wang,
        json={"page": "overview", "expression": "sales_wan - prior_wan", "digits": 2},
    )
    assert r_vf_w.status_code == 200
    wang_store_set = {r["store_name"] for r in admin_ov["store_rows"] if r["supervisor"] == "王宇"}
    for sample in r_vf_w.json()["samples"]:
        assert sample["store_name"] in wang_store_set

    r_rs_w = client.get(f"/api/v1/rules/stores?version_id={ver_id}", headers=h_wang)
    assert r_rs_w.status_code == 200
    assert all(s["effective_supervisor"] == "王宇" for s in r_rs_w.json()["stores"])


# ==============================================================================
# 4. SQLite → PG16 迁移脚本逻辑与 12 表验真（离线双库闭环校验）
# ==============================================================================


def test_r10_migration_script_12_table_parity_and_idempotency(tmp_path: Path) -> None:
    master_key = generate_master_key()
    src_db = tmp_path / "src_full_12.db"
    dst_db = tmp_path / "dst_full_12.db"

    src_cfg = AppSettings(sqlite_db_path=str(src_db), snapshots_dir=str(tmp_path / "snaps"), model_env="demo")
    src_engine = create_db_engine(settings=src_cfg)
    init_database(src_engine)

    # 写入全部 12 张表的代表性记录（含精确 Decimal 与 AES-256-GCM 加密凭证）
    snap_svc = SnapshotService(engine=src_engine, settings=src_cfg, master_key=master_key)
    snap_svc.upsert_upstream_connection(
        name="conn-103",
        base_url="http://10.0.2.103",
        tenant_id="tenant_a",
        username="ro",
        api_key="wo_ro_mig_unit_secret_987654",
        default_area_code="QY1201",
        is_default=True,
    )
    llm_store = LLMRuntimeConfigStore(engine=src_engine, settings=src_cfg, master_key=master_key)
    llm_store.save_override(
        LLMRuntimeConfigUpdate(
            env="prod",
            base_url="http://10.0.2.81:3000/v1",
            model_name="DeepSeek-V4.1-Flash-1214",
            api_key="sk-mig-llm-secret-123456",
            timeout_sec=60.0,
            price_in_per_1m=Decimal("2.0"),
            price_out_per_1m=Decimal("8.0"),
            reasoning_effort="low",
        ),
        actor_username="admin",
        actor_role="ADMIN",
    )
    now_dt = now_cn()
    with Session(src_engine) as session:
        session.add(
            DatasetVersionORM(
                version_id="ver_mig_unit",
                title="迁移单元测试批次",
                source_type="upload",
                upstream_job_id="job_unit_01",
                target_month="2026-12",
                period_start="2026-12-01",
                period_end="2026-12-23",
                area_code="QY1201",
                status="ready",
                is_active=True,
                snapshot_dir="/app/data/snapshots/ver_mig_unit",
                manifest_json='{"job_id":"job_unit_01"}',
                reconciliation_json='{"all_passed":true}',
                created_by="admin",
                created_at=now_dt,
            )
        )
        session.add(
            DatasetFileORM(
                version_id="ver_mig_unit",
                report_key="bi_2106_current",
                filename="2106.xlsx",
                sha256="b" * 64,
                size_bytes=2048,
                row_count=55,
                parse_status="ok",
                warnings_json="[]",
            )
        )
        session.add(
            DimStoreORM(
                version_id="ver_mig_unit",
                store_name="沈阳万象城K店",
                supervisor="王宇",
                line_name="KR",
                brand_code="K",
                brand_name="Koradior",
                biz_type="购物中心",
            )
        )
        session.add(
            FactStoreMonthlyORM(
                version_id="ver_mig_unit",
                store_name="沈阳万象城K店",
                target_yuan="2000000.05",
                sales_yuan="1757377.21",
                prior_2101_yuan="1650000.10",
                eeka_mall_sales_yuan="39607.30",
                brand_mall_sales_yuan="14440.60",
                recharge_principal_yuan="88000.00",
                stored_balance_yuan="312000.45",
                gift_driven_sales_yuan="95060.00",
            )
        )
        session.add(
            FactStoreDailySalesORM(
                version_id="ver_mig_unit",
                period_type="current",
                sale_date="2026-12-10",
                store_name="沈阳万象城K店",
                channel_group="pos",
                sales_yuan="123456.78",
                sales_qty=22,
            )
        )
        session.add(
            FactMemberSegmentORM(
                version_id="ver_mig_unit",
                store_name="沈阳万象城K店",
                segment_type="card_tier",
                segment_key="金卡",
                member_cnt=200,
                buyer_cnt=60,
                contrib_yuan="456789.12",
                prior_member_cnt=180,
                prior_buyer_cnt=50,
                prior_contrib_yuan="400000.00",
            )
        )
        session.add(
            SavedViewORM(
                name="测试视角",
                page_key="overview",
                owner_username="admin",
                is_shared=True,
                view_spec_json='{"supervisor":"王宇"}',
            )
        )
        session.add(
            AiReportORM(
                version_id="ver_mig_unit",
                rule_hash="1" * 16,
                filter_hash="2" * 16,
                facts_json="{}",
                anomalies_json="[]",
                summary_markdown="# 简报",
                model_name="deterministic",
                prompt_tokens=10,
                completion_tokens=20,
                cost_rmb="0.0123",
                created_by="admin",
                created_at=now_dt,
            )
        )
        session.add(
            AuditLogORM(
                actor_username="admin",
                actor_role="ADMIN",
                action="MIG_TEST",
                target_type="test",
                target_id="1",
                detail_json="{}",
                cost_rmb="0.0456",
                created_at=now_dt,
            )
        )
        session.commit()
    src_engine.dispose()

    # 生产 CLI 强制拦截非 PostgreSQL URL
    with pytest.raises(ValueError, match="PostgreSQL 16"):
        migrate_sqlite_to_postgres(src_db, f"sqlite:///{dst_db.as_posix()}")

    # 离线迁移与 12 表验真闭环
    rep1 = migrate_sqlite_to_postgres(
        src_db,
        f"sqlite:///{dst_db.as_posix()}",
        master_key=master_key,
        allow_sqlite_target_for_test=True,
    )
    assert len(rep1.table_stats) == len(ALL_12_TABLES) == 12
    assert rep1.parity is not None
    assert rep1.parity.all_passed is True, rep1.parity.mismatches
    assert rep1.parity.encrypted_credentials_matched is True
    assert rep1.parity.encrypted_credentials_decrypted == 2
    assert rep1.parity.snapshots_matched is True
    assert rep1.parity.dataset_files_matched is True
    assert rep1.parity.decimal_sum_checks["fact_store_monthly.sales_yuan"]["target_sum"] == "1757377.21"
    assert rep1.parity.decimal_sum_checks["ai_reports.cost_rmb"]["target_sum"] == "0.0123"

    # 二次重跑严格幂等（0 新增行）
    rep2 = migrate_sqlite_to_postgres(
        src_db,
        f"sqlite:///{dst_db.as_posix()}",
        master_key=master_key,
        allow_sqlite_target_for_test=True,
    )
    assert all(st.inserted == 0 for st in rep2.table_stats)
    assert rep2.parity is not None and rep2.parity.all_passed is True


# ==============================================================================
# 5. 单 docker-compose.yml、端口基线、版本冻结与脚本卫生封板静检
# ==============================================================================


def test_r10_deployment_artifacts_single_compose_ports_and_hygiene() -> None:
    # 5A. 严格单 docker-compose.yml（严禁拆分 docker-compose.prod.yml）
    compose_path = _REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file()
    assert not (_REPO_ROOT / "docker-compose.prod.yml").exists()

    compose_text = compose_path.read_text(encoding="utf-8")
    assert f"image: retailinsight-app:{APP_VERSION}" in compose_text
    assert f"image: retailinsight-nginx:{APP_VERSION}" in compose_text
    assert "image: postgres:16.8-alpine" in compose_text
    assert '127.0.0.1:${POSTGRES_PORT:-15435}:5432' in compose_text
    assert '${NGINX_HTTP_PORT:-8085}:80' in compose_text

    # 校验 docker-compose.yml 有效行无 :latest 与禁用端口 8081
    for ln in compose_text.splitlines():
        active = ln.split("#", 1)[0]
        assert ":latest" not in active, f"docker-compose.yml 严禁使用 :latest 标签: {active}"
        assert not re.search(r"(?<![0-9])8081(?![0-9])", active), f"docker-compose.yml 含禁用端口 8081: {active}"

    # 5B. .env 模板零行尾 # 注释
    for env_tpl in (_REPO_ROOT / ".env.example", _REPO_ROOT / "deploy" / ".env.docker.example"):
        assert env_tpl.is_file()
        for lineno, raw in enumerate(env_tpl.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            assert "#" not in stripped, f"{env_tpl.name}:{lineno} 存在行尾 # 注释: {stripped}"

    # 5C. Linux Shell 脚本严格 UTF-8 无 BOM + LF（零 CRLF）且版本对齐 APP_VERSION
    for sh_rel in ("install.sh", "deploy/ctl.sh"):
        raw_bytes = (_REPO_ROOT / sh_rel).read_bytes()
        assert not raw_bytes.startswith(b"\xef\xbb\xbf"), f"{sh_rel} 含 UTF-8 BOM"
        assert b"\r\n" not in raw_bytes, f"{sh_rel} 含 CRLF 换行符"
    install_txt = (_REPO_ROOT / "install.sh").read_text(encoding="utf-8")
    assert f'APP_VERSION="{APP_VERSION}"' in install_txt

    # 5D. 配套容器构建、本机端口避让与离线打包脚本及封板文档齐全
    for rel in (
        "deploy/Dockerfile.app",
        "deploy/Dockerfile.nginx",
        "deploy/nginx/nginx.conf",
        "deploy/scripts/build_offline_bundle.ps1",
        "scripts/dev_env.ps1",
        "scripts/migrate_sqlite_to_pg.py",
        "scripts/bootstrap_admin.py",
        "README.md",
        "docs/新服务器部署手册_内网Debian12.md",
    ):
        p = _REPO_ROOT / rel
        assert p.is_file() and p.stat().st_size > 100, f"缺少或为空的 R10 封板产物: {rel}"
