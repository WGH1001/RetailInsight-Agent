# -*- coding: utf-8 -*-
"""生产稳定性、入库即物化互斥锁、思考链模型上限诊断、简报编号清洗与网关 HTML 错误友好化回归测试。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import io
import json
from pathlib import Path
import shutil
import subprocess
import threading
import time
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from backend.version import APP_VERSION
from core.ai_brief_service import (
    AiBriefStructured,
    BriefActionItem,
    BriefPoint,
    BriefRiskPoint,
    render_brief_markdown,
    strip_inline_fact_ids,
)
from core.auto_sync_scheduler import AUTO_SYNC_DAEMON_PG_LOCK_KEY, AUTO_SYNC_RUN_PG_LOCK_KEY
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import AiReportORM, init_database
from core.etl_pipeline import RetailEtlPipeline, _pg_advisory_key
from core.llm_gateway import LLMGateway, StructuredRepairError
from core.metrics_engine import DashboardFilter, MetricsEngine
from core.settings import AppSettings
from core.snapshot_service import SnapshotService
from tests.test_r02_weboperon_and_snapshots import (
    _build_synthetic_four_way_files,
    _make_mock_weboperon_transport,
)
from tests.test_r03_metrics_and_rules import _seed_version

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_ingest_reuses_parsed_reports_for_immediate_materialization_and_backcompat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验 sync / upload-zip / upload-files 入库即复用内存 parsed_reports 物化（零二次读盘解析），且不传 etl_pipeline 向后兼容。"""
    files_map = _build_synthetic_four_way_files()
    transport = _make_mock_weboperon_transport(files_map)

    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "ingest_mat.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        model_env="demo",
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)
    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    master_key = generate_master_key()

    # 1. 向后兼容：不传 etl_pipeline 时 SnapshotService 正常入库且不报错
    legacy_snap = SnapshotService(engine=engine, settings=cfg, master_key=master_key)
    fname, raw_4406 = files_map["bi_4406_current"]
    ver_legacy = legacy_snap.ingest_uploaded_files(
        files=[(fname, raw_4406, "bi_4406_current")],
        target_month="2026-11",
        activate=False,
    )
    assert etl.is_materialized(ver_legacy["version_id"]) is False

    # 2. 注入 etl_pipeline 后：阻断 core.etl_pipeline.parse_report_file，确保入库物化绝不二次解析磁盘 Excel
    def _forbid_disk_reparse(*_args, **_kwargs):
        raise AssertionError("入库即物化阶段严禁对已解析报表再次从磁盘调用 parse_report_file")

    monkeypatch.setattr("core.etl_pipeline.parse_report_file", _forbid_disk_reparse)

    snap = SnapshotService(
        engine=engine,
        settings=cfg,
        master_key=master_key,
        transport_factory=lambda _u: transport,
        etl_pipeline=etl,
    )
    snap.upsert_upstream_connection(
        name="mock-weboperon",
        base_url="http://weboperon.internal:8080",
        tenant_id="tenant_a",
        username="sync_bot",
        password="SuperSecret#2026",
        default_area_code="QY1201",
        is_default=True,
    )

    # 2A. WebOperon 同步入库即物化
    outcome = snap.sync_from_weboperon(target_month="2026-12", activate=True)
    sync_vid = outcome.version["version_id"]
    assert etl.is_materialized(sync_vid) is True
    mat_sync = etl.materialize_version(sync_vid, force=False)
    assert mat_sync.already_materialized is True
    assert mat_sync.store_count >= 1

    # 2B. 手动上传 ZIP 入库即物化
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for _k, (fn, content) in files_map.items():
            zf.writestr(fn, content)
    ver_zip = snap.ingest_uploaded_zip(
        zip_bytes=zbuf.getvalue(),
        filename="batch.zip",
        target_month="2026-12",
        activate=True,
    )
    assert etl.is_materialized(ver_zip["version_id"]) is True
    assert etl.materialize_version(ver_zip["version_id"], force=False).already_materialized is True

    # 2C. 手动上传单表/多表入库即物化
    ver_files = snap.ingest_uploaded_files(
        files=[(fn, content, rk) for rk, (fn, content) in files_map.items()],
        target_month="2026-12",
        activate=True,
    )
    assert etl.is_materialized(ver_files["version_id"]) is True
    me = MetricsEngine(engine=engine, settings=cfg, etl_pipeline=etl)
    ov = me.get_overview(DashboardFilter(version_id=ver_files["version_id"]))
    assert ov["meta"]["matched_store_count"] >= 1

    engine.dispose()


def test_materialize_version_concurrent_mutex_and_double_check_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验按 version_id 互斥锁 + double-check：4 线程并发物化同一未物化版本仅执行一次 _write_facts。"""
    files_map = _build_synthetic_four_way_files()
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "concurrent_mat.db"),
        snapshots_dir=str(tmp_path / "snaps"),
        model_env="demo",
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)

    # 先以未注入 etl 的 SnapshotService 入库，制造待物化快照
    snap = SnapshotService(engine=engine, settings=cfg, master_key=generate_master_key())
    ver = snap.ingest_uploaded_files(
        files=[(fn, content, rk) for rk, (fn, content) in files_map.items()],
        target_month="2026-12",
        activate=True,
    )
    ver_id = ver["version_id"]

    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    assert etl.is_materialized(ver_id) is False

    orig_write_facts = etl._write_facts
    write_count = 0
    write_count_lock = threading.Lock()

    def _counted_slow_write_facts(*args, **kwargs):
        nonlocal write_count
        time.sleep(0.12)
        with write_count_lock:
            write_count += 1
        return orig_write_facts(*args, **kwargs)

    monkeypatch.setattr(etl, "_write_facts", _counted_slow_write_facts)

    barrier = threading.Barrier(4)

    def _worker():
        barrier.wait()
        return etl.materialize_version(ver_id, force=False)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result() for f in [pool.submit(_worker) for _ in range(4)]]

    assert write_count == 1
    assert sum(1 for r in results if not r.already_materialized) == 1
    assert sum(1 for r in results if r.already_materialized) == 3
    assert all(r.store_count == results[0].store_count and r.store_count >= 1 for r in results)

    # PG 咨询锁整数键跨进程确定性 & 合法 signed int64 范围
    k1 = _pg_advisory_key("retailinsight_etl", ver_id)
    k2 = _pg_advisory_key("retailinsight_etl", ver_id)
    assert k1 == k2
    assert -(2**63) <= k1 < 2**63
    assert isinstance(AUTO_SYNC_DAEMON_PG_LOCK_KEY, int)
    assert isinstance(AUTO_SYNC_RUN_PG_LOCK_KEY, int)
    assert AUTO_SYNC_DAEMON_PG_LOCK_KEY != AUTO_SYNC_RUN_PG_LOCK_KEY

    engine.dispose()


def test_llm_max_tokens_reasoning_tokens_and_empty_response_diagnostics(tmp_path: Path) -> None:
    """校验思考链模型 max_tokens 上限（简报 8192 / NL 2048 / 网关默认 8192）、reasoning_tokens 解析与空正文诊断报错。"""
    cfg, engine, ver_id = _seed_version(tmp_path)
    captured_bodies: list[dict] = []

    def _reasoning_truncated_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        captured_bodies.append(body)
        # 绝不能在空正文重试时回传空字符串 assistant 消息
        for m in body.get("messages") or []:
            if m.get("role") == "assistant":
                assert str(m.get("content") or "").strip() != ""
        return httpx.Response(
            200,
            json={
                "model": "DeepSeek-V4.1-Flash-1214",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {
                    "prompt_tokens": 1200,
                    "completion_tokens": 2048,
                    "total_tokens": 3248,
                    "completion_tokens_details": {"reasoning_tokens": 2048},
                },
            },
        )

    prod_cfg = cfg.model_copy(
        update={
            "model_env": "prod",
            "strict_inner_model_only": True,
            "private_api_key": "sk-inner-reasoning-test-8888",
        }
    )
    gw = LLMGateway(settings=prod_cfg, transport=httpx.MockTransport(_reasoning_truncated_handler))

    # 1. LLMGateway.chat 正确解析 reasoning_tokens
    raw_resp = gw.chat([{"role": "user", "content": "ping"}], max_tokens=2048)
    assert raw_resp.raw_finish_reason == "length"
    assert raw_resp.completion_tokens == 2048
    assert raw_resp.reasoning_tokens == 2048

    # 2. chat_structured_with_repair 默认 max_tokens=8192，且空响应透出 finish_reason / completion_tokens / reasoning_tokens
    captured_bodies.clear()
    with pytest.raises(StructuredRepairError) as exc_info:
        gw.chat_structured_with_repair(
            [{"role": "user", "content": "输出简报"}],
            AiBriefStructured,
            max_retries=1,
        )
    err_msg = str(exc_info.value)
    assert "finish_reason=length" in err_msg
    assert "completion_tokens=2048" in err_msg
    assert "reasoning_tokens=2048" in err_msg
    assert captured_bodies[0]["max_tokens"] == 8192

    # 3. AiBriefService 使用 max_tokens=8192 并在降级原因中保留诊断信息；NLViewService 使用 max_tokens=2048
    app = create_backend_app(
        settings=prod_cfg,
        engine=engine,
        llm_gateway=gw,
        master_key=generate_master_key(),
        jwt_secret="r101-llm-diag-jwt-secret-key-at-least-32-bytes!",
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="Admin#2026", role="ADMIN")
    client = TestClient(app)
    tok = client.post("/api/v1/auth/login", json={"username": "admin", "password": "Admin#2026"}).json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    captured_bodies.clear()
    r_brief = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id, "force_refresh": True},
        headers=hdr,
    )
    assert r_brief.status_code == 201
    rep = r_brief.json()["report"]
    assert captured_bodies[0]["max_tokens"] == 8192
    assert rep["generation_mode"] == "deterministic_fallback"
    assert "finish_reason=length" in rep["fallback_reason"]
    assert "reasoning_tokens=2048" in rep["fallback_reason"]

    captured_bodies.clear()
    r_nl = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "只看王宇负责的门店按完成率升序", "current_page": "overview", "version_id": ver_id},
        headers=hdr,
    )
    assert r_nl.status_code == 200
    assert captured_bodies[0]["max_tokens"] == 2048


def test_brief_prose_strips_internal_fact_ids_and_retains_audit_appendix(tmp_path: Path) -> None:
    """校验简报正文/亮点/风险/行动及旧缓存导出剔除 [F001]/(F001)/[ANM001]/[F001, ANM003] 编号，同时保留底部核验附录供审计。"""
    cleaned = strip_inline_fact_ids(
        "全渠道累计销售达成 1757.38万元 [F001]，完成率 70.30% [F003, ANM003]（F001 / ANM002）；"
        "风险预警 [ANM001] 需跟进 (ANM012)，重点关注（[F026]、[ANM034]）。"
    )
    for leaked in ("[F001]", "[F003", "F001", "F026", "ANM001", "ANM002", "ANM003", "ANM012", "ANM034"):
        assert leaked not in cleaned, f"仍残留内部编号 {leaked}: {cleaned}"
    assert "1757.38万元，完成率 70.30%；风险预警 需跟进，重点关注。" in cleaned

    brief = AiBriefStructured(
        headline="阶段达成1757.38万元 [F001, ANM001]",
        executive_summary="本周期达成 1757.38万元 [F001]，同比 -16.34% [F004]，异常 [ANM001]。",
        highlights=[BriefPoint(title="标杆门店领跑 [F026]", detail="达成 100.00万元 [F026]（ANM009）。", fact_ids=["F026"])],
        risks=[
            BriefRiskPoint(
                title="完成率滞后 [F003, ANM001]",
                detail="整体完成率偏低 [F003] (ANM001)。",
                priority="high",
                fact_ids=["F003"],
                anomaly_ids=["ANM001"],
            )
        ],
        action_plan=[
            BriefActionItem(
                owner_role="运营负责人",
                action="跟进滞后门店 [F003] [ANM001]",
                expected_impact="拉动达成 [F001, ANM002]",
                fact_ids=["F003"],
            )
        ],
    )
    md = render_brief_markdown(
        brief=brief,
        fact_bundle={
            "meta": {"target_month": "2026-12", "period_start": "2026-12-01", "period_end": "2026-12-23", "version_id": "v1", "rule_name": "默认"},
            "scope": {"scope_label": "东北区域全区"},
        },
        anomalies=[
            {
                "anomaly_id": "ANM001",
                "severity": "red",
                "page_label": "数据概览",
                "target_name": "测试店",
                "metric_label": "完成率",
                "actual_text": "50.00%",
                "threshold_text": "75.00%",
                "fact_id": "F003",
            }
        ],
        fact_verification={
            "passed": True,
            "verified_facts": [{"fact_id": "F001", "label": "全渠道总销售", "scope": "全区", "formatted": "1757.38万元"}],
        },
        generation_mode="llm",
        model_name="DeepSeek-V4.1-Flash-1214",
        created_at_cn="2026-12-28 16:00:00",
    )
    prose, appendix = md.split("\n## 四、", 1)
    for tok in ("F001", "F003", "F026", "ANM001", "ANM002", "ANM009"):
        assert tok not in prose
    assert "F001" in appendix
    assert "F003" in appendix
    assert "ANM001" in appendix

    # 验证数据库里已落盘的旧版带 [F001]/[ANM001] 简报在 export_report_markdown 时同样被清洗正文并保留附录
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r101-brief-export-jwt-secret-key-32bytes!",
    )
    with Session(engine) as session:
        legacy_row = AiReportORM(
            version_id=ver_id,
            rule_hash="a" * 16,
            filter_hash="b" * 16,
            facts_json=json.dumps({"fact_bundle": {"meta": {"target_month": "2026-12"}}, "filter_summary": {"scope_label": "全区"}}),
            anomalies_json="[]",
            summary_markdown=(
                "# 简报\n\n## 核心结论：达成100万元 [F001, ANM003]\n\n"
                "1. **亮点**（F026）：说明 [F026] [ANM001]。\n\n"
                "## 四、确定性异常扫描明细\n| ANM001 | `F001` |\n"
            ),
            model_name="deterministic",
            prompt_tokens=0,
            completion_tokens=0,
            cost_rmb=Decimal("0.0000"),
            created_by="admin",
        )
        session.add(legacy_row)
        session.commit()
        legacy_id = legacy_row.id

    _fn, exported_bytes = app.state.ai_brief_service.export_report_markdown(legacy_id)
    exp_prose, exp_appendix = exported_bytes.decode("utf-8").split("\n## 四、", 1)
    for tok in ("F001", "F026", "ANM001", "ANM003"):
        assert tok not in exp_prose
    assert "F001" in exp_appendix
    assert "ANM001" in exp_appendix

    # 静态核验 AiBriefView.vue 已移除卡片上的 fid-chip 展示、支持 (?:F|ANM)\d{2,4} 清洗并保留底部事实核验折叠条
    vue_txt = (_REPO_ROOT / "frontend/src/views/AiBriefView.vue").read_text(encoding="utf-8")
    assert "class=\"fid-chip\"" not in vue_txt
    assert "(?:F|ANM)\\d{2,4}" in vue_txt
    assert "stripInlineFactIds" in vue_txt
    assert "buildShareBriefText" in vue_txt
    assert "verified-strip" in vue_txt


def test_frontend_api_gateway_html_error_conversion_and_ui_deploy_hardening() -> None:
    """校验 frontend/src/api.ts 网关 HTML 错误友好中文转换、数据管理页下拉切换及容器 4g/多Worker 配置。"""
    # 1. 若本机存在 Node >= 22，直接运行时验真 frontend/src/api.ts 的 formatHttpErrorDetail
    node_bin = shutil.which("node")
    if node_bin:
        api_uri = (_REPO_ROOT / "frontend/src/api.ts").resolve().as_uri()
        js_check = f"""
import {{ formatHttpErrorDetail }} from {json.dumps(api_uri)};
const c504 = formatHttpErrorDetail(504, "<html><head><title>504 Gateway Time-out</title></head><body><h1>504</h1></body></html>");
if (!c504.includes("504") || !c504.includes("网关超时") || c504.includes("<html")) throw new Error("504 failed: " + c504);
const c502 = formatHttpErrorDetail(502, "<html><body>502 Bad Gateway</body></html>");
if (!c502.includes("502") || !c502.includes("暂不可达") || c502.includes("<html")) throw new Error("502 failed: " + c502);
const c503 = formatHttpErrorDetail(503, "<!DOCTYPE html><html><body>503</body></html>");
if (!c503.includes("503") || c503.includes("<html")) throw new Error("503 failed: " + c503);
const c413 = formatHttpErrorDetail(413, "<html><body>413 Request Entity Too Large</body></html>");
if (!c413.includes("413") || c413.includes("<html")) throw new Error("413 failed: " + c413);
const cJson = formatHttpErrorDetail(422, JSON.stringify({{ detail: "参数校验失败" }}));
if (cJson !== "参数校验失败") throw new Error("json detail failed: " + cJson);
const cArr = formatHttpErrorDetail(422, JSON.stringify({{ detail: [{{ msg: "字段缺失" }}, {{ msg: "格式错误" }}] }}));
if (cArr !== "字段缺失；格式错误") throw new Error("json array detail failed: " + cArr);
console.log("API_HTML_ERROR_OK");
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js_check],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"Node runtime check failed: {proc.stderr}\n{proc.stdout}"
        assert "API_HTML_ERROR_OK" in proc.stdout

    # 2. DataCenterView 含显式版本下拉切换、去冗余编号/英文括号；GlobalFilterBar 含紧凑宽度类
    dc_txt = (_REPO_ROOT / "frontend/src/views/DataCenterView.vue").read_text(encoding="utf-8")
    assert "dm-ver-select" in dc_txt
    assert "formatAutoSyncSummary" in dc_txt
    assert "<code>{{ v.version_id }}</code>" not in dc_txt
    assert "行者采集（WebOperon）" not in dc_txt

    gfb_txt = (_REPO_ROOT / "frontend/src/components/GlobalFilterBar.vue").read_text(encoding="utf-8")
    for cls in ("flt-ver", "flt-line", "flt-sup", "flt-brand", "flt-biz"):
        assert cls in gfb_txt
    assert "hideVersionSelect" in gfb_txt
    assert "periodOverride" in gfb_txt

    mm_txt = (_REPO_ROOT / "frontend/src/views/MultiMonthTrendPage.vue").read_text(encoding="utf-8")
    assert "个百分点" in mm_txt
    assert "toFixed(2)}pt" not in mm_txt

    ms_txt = (_REPO_ROOT / "frontend/src/views/MemberStructurePage.vue").read_text(encoding="utf-8")
    assert "gold_birthday_count !== null && props.data.kpis.birthday.gold_birthday_count !== undefined" in ms_txt

    ma_txt = (_REPO_ROOT / "frontend/src/views/MemberAssetsPage.vue").read_text(encoding="utf-8")
    assert 'name: "万元"' in ma_txt
    assert "min: xMin" in ma_txt

    # 3. 容器 4g 内存与 UVICORN_WORKERS 默认 2 配置 + APP_VERSION=1.0.0 冻结
    assert APP_VERSION == "1.0.0"
    compose_txt = (_REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "mem_limit: 4g" in compose_txt
    assert "UVICORN_WORKERS: ${UVICORN_WORKERS:-2}" in compose_txt

    dockerfile_txt = (_REPO_ROOT / "deploy/Dockerfile.app").read_text(encoding="utf-8")
    assert "${UVICORN_WORKERS:-2}" in dockerfile_txt

    docker_env_txt = (_REPO_ROOT / "deploy/.env.docker.example").read_text(encoding="utf-8")
    assert "UVICORN_WORKERS=2" in docker_env_txt
