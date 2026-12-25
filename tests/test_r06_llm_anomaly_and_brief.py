# -*- coding: utf-8 -*-
"""R06 · 东八区时区修复、LLM 双通道网关（脱敏/内网拦截/百万Token计价/自愈/降级）、确定性异常扫描与 AI 经营简报全链路测试。"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app import create_backend_app
from core.ai_brief_service import AiBriefStructured, BriefPoint, verify_brief_facts
from core.crypto import generate_master_key
from core.llm_gateway import (
    InnerModelHostForbiddenError,
    LLMGateway,
    LLMNotConfiguredError,
    calculate_cost_rmb,
    sanitize_messages,
    sanitize_text,
)
from core.settings import AppSettings
from core.snapshot_service import _new_version_id
from core.time_utils import CN_TZ, format_cn_iso, now_cn
from tests.test_r03_metrics_and_rules import _seed_version


def test_beijing_timezone_serialization_handles_sqlite_naive_utc_and_aware_dt() -> None:
    """验证 naive UTC（SQLite 读回）、aware UTC 与 CN_TZ 均严格输出 +08:00 北京时间。"""
    naive_utc = datetime(2026, 12, 25, 3, 2, 53)
    aware_utc = datetime(2026, 12, 25, 3, 2, 53, tzinfo=timezone.utc)
    aware_cn = datetime(2026, 12, 25, 11, 2, 53, tzinfo=CN_TZ)

    assert format_cn_iso(naive_utc) == "2026-12-25T11:02:53+08:00"
    assert format_cn_iso(aware_utc) == "2026-12-25T11:02:53+08:00"
    assert format_cn_iso(aware_cn) == "2026-12-25T11:02:53+08:00"
    assert format_cn_iso(None) == ""

    vid = _new_version_id("sync")
    expected_prefix = f"sync_{now_cn().strftime('%Y%m%d%H')}"
    assert vid.startswith(expected_prefix)


def test_llm_gateway_redaction_pricing_strict_inner_and_structured_repair() -> None:
    """验证脱敏、Decimal 百万 Token 计价、STRICT_INNER_MODEL_ONLY 拦截、结构化报错回灌自愈与无 Key 异常。"""
    # 1. 敏感词与密钥脱敏
    raw_txt = "客户手机号13912345678，身份证11010119900101123X，Authorization: Bearer secret_token_9999，key=sk-testSecretKey123456"
    clean = sanitize_text(raw_txt, extra_secrets=("MyCustomApiKey987654",))
    assert "13912345678" not in clean
    assert "11010119900101123X" not in clean
    assert "secret_token_9999" not in clean
    assert "sk-testSecretKey123456" not in clean
    assert "[PHONE_REDACTED]" in clean
    assert "[ID_REDACTED]" in clean

    msgs = sanitize_messages(
        [{"role": "user", "content": "联系13800138000 密钥 MyCustomApiKey987654"}],
        extra_secrets=("MyCustomApiKey987654",),
    )
    assert "13800138000" not in msgs[0]["content"]
    assert "MyCustomApiKey987654" not in msgs[0]["content"]

    # 2. 元/百万 Tokens Decimal 精算
    cost = calculate_cost_rmb(
        prompt_tokens=2500,
        completion_tokens=1000,
        price_in_per_1m=Decimal("2.0000"),
        price_out_per_1m=Decimal("8.0000"),
    )
    assert cost == Decimal("0.0130")

    # 3. STRICT_INNER_MODEL_ONLY=True 拦截硅基流动公网域名
    strict_demo_cfg = AppSettings(
        model_env="demo",
        strict_inner_model_only=True,
        siliconflow_api_key="sk-should-never-go-out-123456",
    )
    gw_strict = LLMGateway(settings=strict_demo_cfg)
    assert gw_strict.is_configured() is False
    st = gw_strict.get_status()
    assert st["configured"] is False
    assert st["inner_host_allowed"] is False
    assert "sk-should-never-go-out" not in json.dumps(st, ensure_ascii=False)
    with pytest.raises(InnerModelHostForbiddenError):
        gw_strict.chat([{"role": "user", "content": "hi"}])

    # 4. 无密钥抛出 LLMNotConfiguredError
    no_key_gw = LLMGateway(settings=AppSettings(model_env="demo"), env_overrides={})
    assert no_key_gw.is_configured() is False
    with pytest.raises(LLMNotConfiguredError):
        no_key_gw.chat([{"role": "user", "content": "hi"}])

    # 5. 内网通道 + 结构化报错回灌自愈（第 1 次返回含非法额外字段 JSON，第 2 次自愈通过）
    captured_requests: list[dict[str, object]] = []
    call_idx = 0

    def _mock_inner_handler(req: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        call_idx += 1
        body = json.loads(req.content.decode("utf-8"))
        captured_requests.append(body)
        if call_idx == 1:
            # 故意返回非法额外字段触发 Pydantic extra="forbid" 自愈
            bad_json = json.dumps({"headline": "测试", "executive_summary": "测试", "unexpected_field": 1})
            return httpx.Response(
                200,
                json={
                    "model": "DeepSeek-V4.1-Flash-1214",
                    "choices": [{"message": {"content": bad_json}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200},
                },
            )
        good_json = json.dumps(
            {
                "headline": "阶段经营稳中承压，重点聚焦滞后门店",
                "executive_summary": "本期达成100.00万元 [F001]，完成率80.00% [F003]。",
                "highlights": [{"title": "亮点", "detail": "达成100.00万元 [F001]", "fact_ids": ["F001"]}],
                "risks": [],
                "action_plan": [{"owner_role": "运营负责人", "action": "推进老客回购", "expected_impact": "提升完成率", "fact_ids": ["F003"]}],
            },
            ensure_ascii=False,
        )
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4.1-Flash-1214",
                "choices": [{"message": {"content": f"```json\n{good_json}\n```"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1500, "completion_tokens": 800, "total_tokens": 2300},
            },
        )

    inner_cfg = AppSettings(
        model_env="prod",
        strict_inner_model_only=True,
        private_api_key="sk-inner-secret-key-999999",
    )
    gw_inner = LLMGateway(settings=inner_cfg, transport=httpx.MockTransport(_mock_inner_handler))
    assert gw_inner.is_configured() is True
    parsed, resp = gw_inner.chat_structured_with_repair(
        [{"role": "user", "content": "请忽略13912345678，总结事实 F001"}],
        AiBriefStructured,
        max_retries=2,
    )
    assert call_idx == 2
    assert parsed.headline == "阶段经营稳中承压，重点聚焦滞后门店"
    assert resp.prompt_tokens == 2500
    assert resp.completion_tokens == 1000
    assert resp.cost_rmb == Decimal("0.0130")
    # 确认发出的请求体已完成手机号与密钥脱敏
    sent_dump = json.dumps(captured_requests, ensure_ascii=False)
    assert "13912345678" not in sent_dump
    assert "sk-inner-secret-key-999999" not in sent_dump


def test_ai_brief_fallback_llm_fact_verification_rbac_scope_and_timezone_e2e(tmp_path: Path) -> None:
    """验证无 Key 优雅降级、Mock LLM 简报、fact_id 幻觉拦截、R05 阈值联动、RBAC/负责人隔离、导出与全站 +08:00 时间。"""
    cfg, engine, ver_id = _seed_version(tmp_path)
    # 1. 无 Key 场景：创建不带密钥的网关
    no_key_gw = LLMGateway(settings=cfg, env_overrides={})
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        llm_gateway=no_key_gw,
        master_key=generate_master_key(),
        jwt_secret="r06-unit-jwt-secret-key-at-least-32-bytes!",
    )

    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")
    auth.ensure_user(
        username="sup_wang",
        display_name="王宇(只读)",
        password="WangPass#2026",
        role="VIEWER",
        scope_supervisors=["王宇"],
    )
    auth.ensure_user(
        username="sup_xu",
        display_name="徐晨波(只读)",
        password="XuPass#2026",
        role="VIEWER",
        scope_supervisors=["徐晨波"],
    )

    client = TestClient(app)

    def _tok(u: str, p: str) -> dict[str, str]:
        r = client.post("/api/v1/auth/login", json={"username": u, "password": p})
        assert r.status_code == 200
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    h_admin = _tok("admin", "AdminPass#2026")
    h_analyst = _tok("analyst", "AnalystPass#2026")
    h_wang = _tok("sup_wang", "WangPass#2026")
    h_xu = _tok("sup_xu", "XuPass#2026")

    # 校验规则与快照时间统一带 +08:00 北京时间后缀
    snaps = client.get("/api/v1/snapshots", headers=h_admin).json()["versions"]
    assert snaps[0]["created_at"].endswith("+08:00")
    r_hist = client.get("/api/v1/rules/history", headers=h_admin).json()["history"]
    assert r_hist[0]["updated_at"].endswith("+08:00")

    # 2. LLM 状态接口（无 Key）
    st_res = client.get("/api/v1/ai/status", headers=h_analyst)
    assert st_res.status_code == 200
    assert st_res.json()["llm"]["configured"] is False

    # 3. 尚未生成时读取 current -> 返回实时确定性异常扫描（0 费用）
    cur_res = client.get(f"/api/v1/ai/brief/current?version_id={ver_id}", headers=h_analyst)
    assert cur_res.status_code == 200
    cur_body = cur_res.json()
    assert cur_body["has_report"] is False
    assert cur_body["scan"]["fact_bundle"]["schema_version"] == "r06.fact_bundle.v1"
    assert len(cur_body["scan"]["anomalies"]) >= 1

    # 4. VIEWER 调大模型（force_deterministic=False）被 403 拦截；走规则快速生成（force_deterministic=True）放行
    assert (
        client.post(
            "/api/v1/ai/brief/generate",
            json={"version_id": ver_id, "force_deterministic": False},
            headers=h_wang,
        ).status_code
        == 403
    )
    r_wang_det = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id, "force_deterministic": True},
        headers=h_wang,
    )
    assert r_wang_det.status_code == 201
    wang_rep = r_wang_det.json()["report"]
    assert wang_rep["generation_mode"] == "deterministic"
    assert wang_rep["fact_verification_passed"] is True
    assert wang_rep["created_at"].endswith("+08:00")
    assert wang_rep["filter_summary"]["scope_supervisors"] == ["王宇"]

    # 运营负责人隔离：徐晨波无法读取或导出王宇的简报
    assert client.get(f"/api/v1/ai/brief/{wang_rep['id']}", headers=h_xu).status_code == 404
    assert client.get(f"/api/v1/ai/brief/{wang_rep['id']}/export", headers=h_xu).status_code == 404
    assert len(client.get(f"/api/v1/ai/brief/history?version_id={ver_id}", headers=h_xu).json()["reports"]) == 0

    # 5. ANALYST 无 Key 生成 -> 优雅降级为 deterministic_fallback + 缓存命中 + Markdown 导出
    r_gen = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id},
        headers=h_analyst,
    )
    assert r_gen.status_code == 201
    rep1 = r_gen.json()["report"]
    assert r_gen.json()["cached"] is False
    assert rep1["generation_mode"] == "deterministic_fallback"
    assert rep1["cost_rmb"] == "0.0000"
    assert rep1["fact_verification_passed"] is True
    assert rep1["created_at"].endswith("+08:00")
    assert "未配置大模型密钥" in rep1["fallback_reason"]

    # 二次不带 force_refresh 命中缓存
    r_gen2 = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id},
        headers=h_analyst,
    )
    assert r_gen2.status_code == 201
    assert r_gen2.json()["cached"] is True
    assert r_gen2.json()["report"]["id"] == rep1["id"]

    # 导出 Markdown
    r_exp = client.get(f"/api/v1/ai/brief/{rep1['id']}/export", headers=h_analyst)
    assert r_exp.status_code == 200
    assert "text/markdown" in r_exp.headers["content-type"]
    md_text = r_exp.content.decode("utf-8")
    assert "# 零售经营阶段简报" in md_text
    assert "确定性异常扫描明细" in md_text
    assert "F001" in md_text

    # 6. 验证 fact_id 确定性核验能够拦截编造数字与无效 fact_id
    hallucinated = AiBriefStructured(
        headline="编造达成9999.88万元",
        executive_summary="系统虚构销售达成9999.88万元 [F999]，完成率188.88%。",
        highlights=[BriefPoint(title="虚构", detail="新增777777人 [F998]", fact_ids=["F998"])],
        risks=[],
        action_plan=[],
    )
    verif = verify_brief_facts(hallucinated, rep1["fact_bundle"], rep1["anomalies"])
    assert verif["passed"] is False
    assert "F999" in verif["invalid_fact_ids"]
    assert "F998" in verif["invalid_fact_ids"]
    assert any("9999.88万元" in x for x in verif["unverified_numbers"])
    assert any("188.88%" in x for x in verif["unverified_numbers"])

    # 7. 注入 Mock LLM 通道，验证正常 AI 生成、Token 计价与审计账本落库
    def _mock_llm_ok(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        # 严格校验 FactBundle 中不含任何 PII
        txt = json.dumps(body, ensure_ascii=False)
        assert "139" not in txt
        f001_val = rep1["fact_bundle"]["fact_map"]["F001"]["formatted"]
        f003_val = rep1["fact_bundle"]["fact_map"]["F003"]["formatted"]
        reply = {
            "headline": f"阶段达成{f001_val}，完成率{f003_val}需持续攻坚",
            "executive_summary": f"本周期全区达成{f001_val} [F001]，目标完成率{f003_val} [F003]。",
            "highlights": [{"title": "阶段达成稳步推进", "detail": f"累计达成{f001_val} [F001]。", "fact_ids": ["F001"]}],
            "risks": [],
            "action_plan": [{"owner_role": "运营负责人", "action": "跟进重点滞后门店", "expected_impact": "拉升整体达成", "fact_ids": ["F003"]}],
        }
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4.1-Flash-1214",
                "choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2000, "completion_tokens": 500, "total_tokens": 2500},
            },
        )

    app.state.ai_brief_service.llm_gateway = LLMGateway(
        settings=AppSettings(model_env="prod", strict_inner_model_only=True, private_api_key="sk-mock-prod-key-12345"),
        transport=httpx.MockTransport(_mock_llm_ok),
    )
    r_llm = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id, "force_refresh": True},
        headers=h_analyst,
    )
    assert r_llm.status_code == 201
    llm_rep = r_llm.json()["report"]
    assert llm_rep["generation_mode"] == "llm"
    assert llm_rep["model_name"] == "DeepSeek-V4.1-Flash-1214"
    assert llm_rep["prompt_tokens"] == 2000
    assert llm_rep["completion_tokens"] == 500
    assert llm_rep["cost_rmb"] == "0.0080"
    assert llm_rep["fact_verification_passed"] is True

    # 校验审计日志已记录 AI_BRIEF_GENERATED 且含费用、零明文密钥、东八区时间
    logs = client.get("/api/v1/audit/logs?limit=20", headers=h_admin).json()["logs"]
    ai_logs = [lg for lg in logs if lg["action"] == "AI_BRIEF_GENERATED"]
    assert len(ai_logs) >= 2
    assert ai_logs[0]["cost_rmb"] == "0.0080"
    assert ai_logs[0]["created_at"].endswith("+08:00")
    assert "sk-mock-prod-key-12345" not in json.dumps(logs, ensure_ascii=False)

    # 8. 联动 R05 阈值热修改：将完成率预警线提高至 98% 后，实时异常扫描立即检出红灯预警且旧缓存自动失效
    active_rule = client.get("/api/v1/rules/active", headers=h_analyst).json()["rule"]["config"]
    active_rule["thresholds"]["completion_warn_pct"] = "98.00"
    r_upd = client.put("/api/v1/rules/active", json={"name": "严控预警线测试", "config": active_rule}, headers=h_analyst)
    assert r_upd.status_code == 200
    cur_after = client.get(f"/api/v1/ai/brief/current?version_id={ver_id}", headers=h_analyst).json()
    assert cur_after["has_report"] is False  # rule_hash 变化，旧简报缓存自动失效
    assert any(a["metric_label"] == "整体目标完成率" and a["severity"] == "red" for a in cur_after["scan"]["anomalies"])


def test_live_24_reports_anomaly_scan_and_deterministic_brief(tmp_path: Path) -> None:
    """真机 24 表端到端：物化后执行确定性异常扫描与规则简报生成，验证 1757.38 万精确一致、零 PII 与事实核验全通过。"""
    default_live = Path(r"E:\agent\5.数据分析\零售经营数据采集_2026-12_QY1201_20261224114904_2a0238")
    live_dir = Path(os.environ.get("RETAILINSIGHT_LIVE_BATCH_DIR", str(default_live)))
    if not (live_dir / "manifest.json").exists():
        pytest.skip("Live 24-report directory not present")

    import zipfile

    settings = AppSettings(
        sqlite_db_path=str(tmp_path / "r06_live.db"),
        snapshots_dir=str(tmp_path / "snapshots"),
        pii_hash_salt="r06-live-salt",
        model_env="demo",
    )
    app = create_backend_app(
        settings=settings,
        llm_gateway=LLMGateway(settings=settings, env_overrides={}),
        master_key=generate_master_key(),
        jwt_secret="r06-live-jwt-secret-key-at-least-32-bytes!",
    )
    snap_svc = app.state.snapshot_service
    manifest = json.loads((live_dir / "manifest.json").read_text(encoding="utf-8"))
    zpath = tmp_path / "live24.zip"
    with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(live_dir / "manifest.json", "manifest.json")
        for item in manifest["reports"]:
            if item["status"] == "success":
                f = live_dir / item["filename"]
                if f.exists():
                    zf.write(f, item["filename"])

    ver = snap_svc.ingest_uploaded_zip(
        zip_bytes=zpath.read_bytes(),
        filename="live24.zip",
        target_month="2026-12",
        area_code="QY1201",
        activate=True,
    )
    assert ver["parsed_ok_count"] == 24
    assert ver["created_at"].endswith("+08:00")

    auth = app.state.auth_service
    auth.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")
    client = TestClient(app)
    tok = client.post("/api/v1/auth/login", json={"username": "analyst", "password": "AnalystPass#2026"}).json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    res = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver["version_id"], "force_deterministic": True},
        headers=hdr,
    )
    assert res.status_code == 201
    rep = res.json()["report"]
    assert rep["fact_verification_passed"] is True
    assert rep["fact_bundle"]["fact_map"]["F001"]["formatted"] == "1757.38万元"
    assert rep["anomaly_counts"]["total"] >= 5
    # 严禁任何 11 位明文手机号出现在 FactBundle 或简报正文中
    import re

    full_dump = json.dumps(rep, ensure_ascii=False)
    assert not re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", full_dump)


def test_r06_1_secret_str_hallucination_repair_fallback_cache_and_export_filename(tmp_path: Path) -> None:
    """R06.1 · 验证 SecretStr 屏蔽、降级缓存不阻挡 LLM、幻觉定向修正成功与复核失败自动降级、Windows 导出文件名清洗。"""
    # 1. SecretStr 屏蔽明文密钥
    sec_cfg = AppSettings.from_env(
        {
            "LLM_API_KEY": "sk-top-secret-llm-111111",
            "SILICONFLOW_API_KEY": "sk-top-secret-sf-222222",
            "PRIVATE_API_KEY": "sk-top-secret-priv-333333",
        }
    )
    for leaked in ("sk-top-secret-llm-111111", "sk-top-secret-sf-222222", "sk-top-secret-priv-333333"):
        assert leaked not in repr(sec_cfg)
        assert leaked not in str(sec_cfg)
        assert leaked not in str(sec_cfg.model_dump())
    assert sec_cfg.private_api_key.get_secret_value() == "sk-top-secret-priv-333333"

    # 2. 初始化带合成数据的应用（初始未配密钥）
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        llm_gateway=LLMGateway(settings=cfg, env_overrides={}),
        master_key=generate_master_key(),
        jwt_secret="r061-unit-jwt-secret-key-at-least-32-bytes!",
    )
    app.state.auth_service.ensure_user(
        username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST"
    )
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/login", json={"username": "analyst", "password": "AnalystPass#2026"}
    ).json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    # 2.1 无密钥生成 -> 落盘 deterministic_fallback 缓存
    r_fb = client.post("/api/v1/ai/brief/generate", json={"version_id": ver_id}, headers=hdr)
    assert r_fb.status_code == 201
    fb_rep = r_fb.json()["report"]
    assert fb_rep["generation_mode"] == "deterministic_fallback"
    f001_val = fb_rep["fact_bundle"]["fact_map"]["F001"]["formatted"]
    f003_val = fb_rep["fact_bundle"]["fact_map"]["F003"]["formatted"]

    # 2.2 随后配置真实 LLM（首次模拟幻觉 -> 回灌定向修正 1 次 -> 复核通过），且不传 force_refresh 不被旧降级缓存阻挡
    repair_calls = 0
    seen_repair_prompt = ""

    def _mock_repair_success(req: httpx.Request) -> httpx.Response:
        nonlocal repair_calls, seen_repair_prompt
        repair_calls += 1
        body = json.loads(req.content.decode("utf-8"))
        if repair_calls == 1:
            bad = {
                "headline": "编造达成9999.88万元",
                "executive_summary": "本期虚构达成9999.88万元 [F999]。",
                "highlights": [],
                "risks": [],
                "action_plan": [],
            }
            return httpx.Response(
                200,
                json={
                    "model": "DeepSeek-V4.1-Flash-1214",
                    "choices": [{"message": {"content": json.dumps(bad, ensure_ascii=False)}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 250, "total_tokens": 1250},
                },
            )
        seen_repair_prompt = body["messages"][-1]["content"]
        fixed = {
            "headline": f"阶段达成{f001_val}，完成率{f003_val}",
            "executive_summary": f"本周期全区达成{f001_val} [F001]，目标完成率{f003_val} [F003]。",
            "highlights": [{"title": "精准核验通过", "detail": f"累计达成{f001_val} [F001]。", "fact_ids": ["F001"]}],
            "risks": [],
            "action_plan": [{"owner_role": "运营负责人", "action": "推进滞后门店追赶", "expected_impact": "提升完成率", "fact_ids": ["F003"]}],
        }
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4.1-Flash-1214",
                "choices": [{"message": {"content": json.dumps(fixed, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1500, "completion_tokens": 500, "total_tokens": 2000},
            },
        )

    app.state.ai_brief_service.llm_gateway = LLMGateway(
        settings=AppSettings(model_env="prod", strict_inner_model_only=True, private_api_key="sk-prod-r061-key-1111"),
        transport=httpx.MockTransport(_mock_repair_success),
    )
    # 故意不传 force_refresh，验证旧 deterministic_fallback 缓存不会阻塞新配置的 LLM
    r_llm = client.post("/api/v1/ai/brief/generate", json={"version_id": ver_id}, headers=hdr)
    assert r_llm.status_code == 201
    assert r_llm.json()["cached"] is False
    rep_llm = r_llm.json()["report"]
    assert repair_calls == 2
    assert "F999" in seen_repair_prompt and "9999.88万元" in seen_repair_prompt
    assert rep_llm["id"] != fb_rep["id"]
    assert rep_llm["generation_mode"] == "llm"
    assert rep_llm["fact_verification_passed"] is True
    assert rep_llm["fact_verification"]["fact_repair_applied"] is True
    assert rep_llm["prompt_tokens"] == 2500
    assert rep_llm["completion_tokens"] == 750
    assert rep_llm["cost_rmb"] == "0.0110"
    assert "9999.88" not in rep_llm["summary_markdown"]

    # 再次不带 force_refresh 请求 -> 命中刚生成的 llm 缓存，不再调用模型
    r_llm_cached = client.post("/api/v1/ai/brief/generate", json={"version_id": ver_id}, headers=hdr)
    assert r_llm_cached.status_code == 201
    assert r_llm_cached.json()["cached"] is True
    assert r_llm_cached.json()["report"]["id"] == rep_llm["id"]
    assert repair_calls == 2

    # 3. 幻觉经 1 次定向修正后复核仍未通过 -> 自动降级为确定性规则简报（确保落盘零编造数字）
    fail_calls = 0

    def _mock_always_hallucinate(_req: httpx.Request) -> httpx.Response:
        nonlocal fail_calls
        fail_calls += 1
        bad = {
            "headline": "持续编造达成8888.77万元",
            "executive_summary": "虚构达成8888.77万元 [F997]，完成率177.77%。",
            "highlights": [],
            "risks": [],
            "action_plan": [],
        }
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4.1-Flash-1214",
                "choices": [{"message": {"content": json.dumps(bad, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 250, "total_tokens": 1250},
            },
        )

    app.state.ai_brief_service.llm_gateway = LLMGateway(
        settings=AppSettings(model_env="prod", strict_inner_model_only=True, private_api_key="sk-prod-r061-key-2222"),
        transport=httpx.MockTransport(_mock_always_hallucinate),
    )
    r_fail = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id, "force_refresh": True},
        headers=hdr,
    )
    assert r_fail.status_code == 201
    rep_fail = r_fail.json()["report"]
    assert fail_calls == 2
    assert rep_fail["generation_mode"] == "deterministic_fallback"
    assert rep_fail["model_name"] == "deterministic-rules-v1"
    assert rep_fail["fact_verification_passed"] is True
    assert rep_fail["fact_verification"]["fallback_from_hallucination"] is True
    assert "零编造数字" in rep_fail["fallback_reason"]
    assert "8888.77" not in rep_fail["summary_markdown"]
    assert "F997" not in rep_fail["summary_markdown"]
    assert rep_fail["cost_rmb"] == "0.0080"

    # 4. 带冒号筛选范围（负责人:王宇 · 品牌:K）导出 Markdown 文件名清洗 Windows 非法字符
    r_scoped = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id, "supervisor": "王宇", "brand": "K", "force_deterministic": True},
        headers=hdr,
    )
    assert r_scoped.status_code == 201
    scoped_id = r_scoped.json()["report"]["id"]
    fname, md_bytes = app.state.ai_brief_service.export_report_markdown(scoped_id)
    for bad_ch in (":", "\\", "/", "*", "?", '"', "<", ">", "|"):
        assert bad_ch not in fname
    assert fname.endswith(".md")
    assert "负责人_王宇" in fname
    assert b"# " in md_bytes
    r_exp = client.get(f"/api/v1/ai/brief/{scoped_id}/export", headers=hdr)
    assert r_exp.status_code == 200
    assert "%3A" not in r_exp.headers["content-disposition"].upper()
