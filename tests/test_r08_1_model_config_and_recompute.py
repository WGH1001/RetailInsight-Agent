# -*- coding: utf-8 -*-
"""R08.1 · 团队统一 models.yaml 解析、.env 自动加载、加密模型配置 REST API 与旧快照重算升级测试。"""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from backend.main import load_dotenv_file
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import DatasetVersionORM, RuleProfileORM, init_database
from core.etl_pipeline import RetailEtlPipeline
from core.llm_gateway import LLMGateway, RUNTIME_CONFIG_RULE_TYPE
from core.parsers.models import ParsedReportResult
from core.settings import AppSettings
from tests.test_r03_metrics_and_rules import _make_synthetic_parsed, _seed_version


def test_r08_1_unified_models_yaml_and_chat_options_passthrough() -> None:
    """校验新版扁平 config/models.yaml（envs.demo 智谱 / envs.prod 内网）、定价与 chat_options 透传。"""
    # 1. SecretStr 屏蔽 ZHIPU_API_KEY
    cfg_demo = AppSettings.from_env({"MODEL_ENV": "demo", "ZHIPU_API_KEY": "sk-zhipu-secret-999999"})
    assert "sk-zhipu-secret-999999" not in repr(cfg_demo)
    assert "sk-zhipu-secret-999999" not in str(cfg_demo)
    assert cfg_demo.zhipu_api_key.get_secret_value() == "sk-zhipu-secret-999999"

    sent_payloads: list[dict[str, object]] = []

    def _mock_zhipu(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://open.bigmodel.cn/api/paas/v4/chat/completions"
        body = json.loads(req.content.decode("utf-8"))
        sent_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000000, "completion_tokens": 1000000, "total_tokens": 2000000},
            },
        )

    gw_demo = LLMGateway(settings=cfg_demo, transport=httpx.MockTransport(_mock_zhipu))
    st_demo = gw_demo.get_status()
    assert st_demo["configured"] is True
    assert st_demo["env"] == "demo"
    assert st_demo["model_name"] == "glm-5.3-flash"
    assert st_demo["base_url_host"] == "open.bigmodel.cn"
    assert st_demo["price_in_per_1m"] == "0.8"
    assert st_demo["price_out_per_1m"] == "2.8"
    assert st_demo["reasoning_effort"] == "low"

    resp_demo = gw_demo.chat([{"role": "user", "content": "ping"}])
    assert sent_payloads[0]["reasoning_effort"] == "low"
    assert resp_demo.cost_rmb == Decimal("3.6000")  # 0.8 + 2.8

    # 2. prod 内网网关：默认 flagship=DeepSeek-V4.1-Flash-1214，支持切换 GLM-5.2-Inner 按模型名精准取价
    cfg_prod_glm = AppSettings.from_env(
        {
            "MODEL_ENV": "prod",
            "PRIVATE_API_KEY": "sk-priv-secret-888888",
            "LLM_MODEL": "GLM-5.2-Inner",
            "STRICT_INNER_MODEL_ONLY": "true",
        }
    )
    gw_prod = LLMGateway(settings=cfg_prod_glm)
    st_prod = gw_prod.get_status()
    assert st_prod["configured"] is True
    assert st_prod["base_url_host"] == "10.0.2.81"
    assert st_prod["model_name"] == "GLM-5.2-Inner"
    assert st_prod["price_in_per_1m"] == "0.028"
    assert st_prod["price_out_per_1m"] == "0.1"
    presets = gw_prod.get_presets()
    preset_models = {p["model_name"] for p in presets}
    assert {"DeepSeek-V4.1-Flash-1214", "GLM-5.3-Flash", "DeepSeek-V4.1-Flash-1017", "GLM-5.2-Inner", "glm-5.3-flash"}.issubset(
        preset_models
    )


def test_r08_1_dotenv_loader_and_example_comment_hygiene(tmp_path: Path) -> None:
    """校验 .env 自动加载不覆盖显式环境变量，且 .env.example 无行尾 # 注释。"""
    example_path = Path(__file__).resolve().parent.parent / ".env.example"
    assert example_path.is_file()
    example_lines = example_path.read_text(encoding="utf-8").splitlines()
    for raw in example_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        assert "=" in stripped
        assert "#" not in stripped, f"Inline '#' comment forbidden in .env.example: {raw!r}"

    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "\n".join(
            [
                "# 注释行应跳过",
                "MODEL_ENV=prod",
                "PRIVATE_API_KEY='sk-from-dotenv-123456'",
                'export ZHIPU_API_KEY="sk-zhipu-dotenv-654321"',
                "SQLITE_DB_PATH=data/custom.db",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    target: dict[str, str] = {"MODEL_ENV": "demo"}
    loaded = load_dotenv_file(dotenv, target_env=target)
    assert loaded == 3
    assert target["MODEL_ENV"] == "demo"  # 严禁覆盖显式进程环境变量
    assert target["PRIVATE_API_KEY"] == "sk-from-dotenv-123456"
    assert target["ZHIPU_API_KEY"] == "sk-zhipu-dotenv-654321"
    assert target["SQLITE_DB_PATH"] == "data/custom.db"


def test_r08_1_runtime_model_config_aes_gcm_probe_rbac_and_reset(tmp_path: Path) -> None:
    """校验模型配置 AES-GCM 静态加密存储、零明文回显、热生效、连通探测、严格内网拦截、RBAC 403 与恢复默认。"""
    cfg, engine, _ver_id = _seed_version(tmp_path)
    probe_requests: list[dict[str, object]] = []

    def _mock_probe_http(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        probe_requests.append({"url": str(req.url), "auth": req.headers.get("Authorization", ""), "body": body})
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14},
            },
        )

    gw = LLMGateway(settings=cfg, transport=httpx.MockTransport(_mock_probe_http), env_overrides={})
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        llm_gateway=gw,
        master_key=generate_master_key(),
        jwt_secret="r081-model-cfg-jwt-secret-key-32bytes!",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="Password123!", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="Password123!", role="ANALYST")
    auth.ensure_user(username="viewer", display_name="只读", password="Password123!", role="VIEWER")

    client = TestClient(app)
    h_admin = {
        "Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'Password123!'}).json()['access_token']}"
    }
    h_analyst = {
        "Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'username': 'analyst', 'password': 'Password123!'}).json()['access_token']}"
    }
    h_viewer = {
        "Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'username': 'viewer', 'password': 'Password123!'}).json()['access_token']}"
    }

    # 1. 初始读取：全角色可读脱敏配置，未配密钥
    r_get_v = client.get("/api/v1/ai/model-config", headers=h_viewer)
    assert r_get_v.status_code == 200
    cv = r_get_v.json()["config"]
    assert cv["source"] == "yaml_env"
    assert cv["has_api_key"] is False
    assert cv["can_manage"] is False
    assert cv["can_probe"] is False

    # 2. RBAC 与 extra='forbid' 拦截
    upd_payload = {
        "env": "prod",
        "base_url": "http://10.0.2.81:3000/v1",
        "model_name": "GLM-5.3-Flash",
        "api_key": "sk-runtime-super-secret-777777",
        "timeout_sec": 45,
        "price_in_per_1m": "0.8",
        "price_out_per_1m": "2.8",
        "reasoning_effort": "low",
    }
    assert client.put("/api/v1/ai/model-config", json=upd_payload, headers=h_viewer).status_code == 403
    assert client.put("/api/v1/ai/model-config", json=upd_payload, headers=h_analyst).status_code == 403
    assert client.post("/api/v1/ai/model-config/reset", headers=h_analyst).status_code == 403
    assert client.post("/api/v1/ai/model-config/probe", json={}, headers=h_viewer).status_code == 403
    assert (
        client.put("/api/v1/ai/model-config", json={**upd_payload, "extra_bad": 1}, headers=h_admin).status_code
        == 422
    )

    # 3. ADMIN 保存模型配置 -> AES-GCM 静态加密落库、零明文回显且立即热生效
    r_put = client.put("/api/v1/ai/model-config", json=upd_payload, headers=h_admin)
    assert r_put.status_code == 200
    saved = r_put.json()["config"]
    assert saved["source"] == "runtime_override"
    assert saved["configured"] is True
    assert saved["has_api_key"] is True
    assert saved["api_key_source"] == "db_encrypted"
    assert saved["api_key_masked"] == "********"
    assert "sk-runtime-super-secret-777777" not in json.dumps(saved, ensure_ascii=False)

    # 核验数据库落盘与审计日志均零明文密钥
    with Session(engine) as session:
        row = session.execute(
            select(RuleProfileORM).where(
                RuleProfileORM.rule_type == RUNTIME_CONFIG_RULE_TYPE,
                RuleProfileORM.is_active.is_(True),
            )
        ).scalar_one()
        assert "sk-runtime-super-secret-777777" not in row.config_json
        assert "api_key_enc_b64" in row.config_json

    logs = client.get("/api/v1/audit/logs?limit=20", headers=h_admin).json()["logs"]
    assert "sk-runtime-super-secret-777777" not in json.dumps(logs, ensure_ascii=False)
    assert any(lg["action"] == "LLM_MODEL_CONFIG_UPDATED" for lg in logs)

    # 4. 立即热生效至 /api/v1/ai/status，且 ANALYST 可触发连通性探测
    st_now = client.get("/api/v1/ai/status", headers=h_analyst).json()["llm"]
    assert st_now["configured"] is True
    assert st_now["model_name"] == "GLM-5.3-Flash"
    assert st_now["config_source"] == "runtime_override"

    r_probe = client.post("/api/v1/ai/model-config/probe", json={}, headers=h_analyst)
    assert r_probe.status_code == 200
    pb = r_probe.json()
    assert pb["ok"] is True
    assert pb["model_name"] == "GLM-5.3-Flash"
    assert probe_requests[0]["auth"] == "Bearer sk-runtime-super-secret-777777"
    assert probe_requests[0]["body"]["reasoning_effort"] == "low"

    # 5. 开启 STRICT_INNER_MODEL_ONLY 时，探测公网端点必须返回 403 fail-closed
    gw.settings.strict_inner_model_only = True
    r_probe_blocked = client.post(
        "/api/v1/ai/model-config/probe",
        json={"env": "demo", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model_name": "glm-5.3-flash", "api_key": "sk-pub-test-123"},
        headers=h_admin,
    )
    assert r_probe_blocked.status_code == 403
    gw.settings.strict_inner_model_only = False

    # 6. ADMIN 一键恢复默认配置 -> 回退 yaml_env 且不再使用 DB 加密密钥
    r_reset = client.post("/api/v1/ai/model-config/reset", headers=h_admin)
    assert r_reset.status_code == 200
    rst = r_reset.json()["config"]
    assert rst["source"] == "yaml_env"
    assert rst["has_api_key"] is False
    assert rst["configured"] is False


def test_r08_1_recompute_upgrades_legacy_reconciliation_json(tmp_path: Path) -> None:
    """校验旧版快照（残留旧 four_way_sales_wan 且 all_passed=False）经 force=True 重算后升级为最新分级核对口径。"""
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "r081_recompute.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)

    parsed = _make_synthetic_parsed()
    # 补齐 4 张核心销售表（全部精确相等 100.000000 万）与 4406 参考差异（105.000000 万），模拟真实 BI 4406 刷新时差
    parsed["bi_4203_current"] = ParsedReportResult(
        report_key="bi_4203_current",
        filename="4203.xlsx",
        sha256="c" * 64,
        row_count=1,
        records=(
            {
                "region": "东北区域",
                "sales_yuan": Decimal("1000000.00"),
                "atv_yuan": Decimal("3500.00"),
                "prior_atv_yuan": Decimal("3200.00"),
                "upt": Decimal("2.10"),
                "prior_upt": Decimal("2.00"),
                "four_plus_rate": Decimal("15.00"),
                "prior_four_plus_rate": Decimal("14.00"),
                "big_order_cnt": 10,
                "prior_big_order_cnt": 8,
                "new_cust_sales_yuan": Decimal("300000.00"),
                "prior_new_cust_sales_yuan": Decimal("250000.00"),
                "old_cust_sales_yuan": Decimal("700000.00"),
                "prior_old_cust_sales_yuan": Decimal("650000.00"),
            },
        ),
        reconciliation={"target_region_sales_wan": "100.000000"},
    )
    parsed["bi_2101_area_current"] = ParsedReportResult(
        report_key="bi_2101_area_current",
        filename="2101_area.xlsx",
        sha256="d" * 64,
        row_count=1,
        records=({"region": "东北区域", "sales_yuan": Decimal("1000000.00")},),
        reconciliation={"target_region_sales_wan": "100.000000"},
    )
    parsed["bi_4406_current"] = ParsedReportResult(
        report_key="bi_4406_current",
        filename="4406.xlsx",
        sha256="e" * 64,
        row_count=1,
        records=parsed["bi_4406_current"].records,
        reconciliation={
            "sum_store_sales_wan": "105.000000",
            "summary_matches_detail": True,
        },
    )
    parsed["bi_4407_current"] = ParsedReportResult(
        report_key="bi_4407_current",
        filename="4407.xlsx",
        sha256="f" * 64,
        row_count=len(parsed["bi_4407_current"].records),
        records=parsed["bi_4407_current"].records,
        reconciliation={"summary_matches_detail": True},
    )
    parsed["bi_4104_current"] = ParsedReportResult(
        report_key="bi_4104_current",
        filename="4104.xlsx",
        sha256="g" * 64,
        row_count=len(parsed["bi_4104_current"].records),
        records=parsed["bi_4104_current"].records,
        reconciliation={"total_members": 1000, "summary_members": 1000},
    )

    ver_id = "ver_legacy_r04"
    legacy_recon = {
        "all_passed": False,
        "four_way_sales_wan": {
            "exact_match": False,
            "sources": {
                "bi_2106_current": "100.000000",
                "bi_4203_current": "100.000000",
                "bi_2101_area_current": "100.000000",
                "bi_2101_store_current": "100.000000",
                "bi_4406_current": "105.000000",
            },
        },
        "bi_4406_summary_match": True,
        "bi_4407_summary_match": True,
        "bi_4104_summary_match": True,
    }
    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=ver_id,
                title="旧版R04口径快照",
                source_type="weboperon",
                target_month="2026-12",
                period_start="2026-12-01",
                period_end="2026-12-23",
                area_code="QY1201",
                status="ready",
                is_active=True,
                snapshot_dir=str(tmp_path / "snaps" / ver_id / "raw"),
                reconciliation_json=json.dumps(legacy_recon, ensure_ascii=False),
            )
        )
        session.commit()

    # 执行 force=True 重算，旧版 reconciliation_json 必须被刷新升级为最新分级核对口径
    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    etl.materialize_version(ver_id, parsed_reports=parsed, force=True)

    with Session(engine) as session:
        ver_after = session.execute(
            select(DatasetVersionORM).where(DatasetVersionORM.version_id == ver_id)
        ).scalar_one()
        recon_after = json.loads(ver_after.reconciliation_json)

    assert recon_after["all_passed"] is True
    assert recon_after["core_sales_exact_match"] is True
    assert recon_after["bi_4406_sales_reference_match"] is False
    assert recon_after["bi_4406_sales_diff_wan"] == "5.000000"
    assert recon_after["four_way_sales_wan"]["core_exact_match"] is True
    assert recon_after["four_way_sales_wan"]["all_five_exact_match"] is False
