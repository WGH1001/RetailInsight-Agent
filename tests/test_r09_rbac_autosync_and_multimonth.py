# -*- coding: utf-8 -*-
"""R09 · 运营负责人账号与行级权限管理、后台定时自动轮询拉数与多月历史趋势对比全链路测试。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import io
import json
from pathlib import Path
import re
import zipfile

from fastapi.testclient import TestClient
import httpx
import openpyxl
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from core.crypto import generate_master_key
from core.db_engine import create_db_engine
from core.db_models import DatasetVersionORM, init_database
from core.etl_pipeline import RetailEtlPipeline
from core.settings import AppSettings
from core.time_utils import CN_TZ
from tests.test_r02_weboperon_and_snapshots import (
    _build_synthetic_four_way_files,
    _sha256_bytes,
    _xlsx_bytes,
)
from tests.test_r03_metrics_and_rules import _make_synthetic_parsed, _seed_version

_PHONE_RE = re.compile(r"(?<![0-9a-fA-F])1[3-9]\d{9}(?![0-9a-fA-F])")


def _login_hdr(client: TestClient, username: str, password: str) -> dict[str, str]:
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_r09_admin_user_management_rbac_last_admin_guard_and_row_scope(tmp_path: Path) -> None:
    """校验管理员账号 CRUD、防停用/降权最后活跃管理员、零密码回显及受限运营负责人全链路行级隔离。"""
    cfg, engine, ver_id = _seed_version(tmp_path)
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r09-rbac-jwt-secret-key-at-least-32-bytes!",
    )
    auth = app.state.auth_service
    admin_u = auth.ensure_user(username="admin", display_name="主管理员", password="AdminPass#2026", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")

    client = TestClient(app)
    h_admin = _login_hdr(client, "admin", "AdminPass#2026")
    h_analyst = _login_hdr(client, "analyst", "AnalystPass#2026")

    # 1. 非 ADMIN 无法访问账号管理接口 -> 403
    assert client.get("/api/v1/admin/users", headers=h_analyst).status_code == 403
    assert (
        client.post(
            "/api/v1/admin/users",
            json={"username": "u_bad", "display_name": "非法", "password": "Password123!", "role": "VIEWER"},
            headers=h_analyst,
        ).status_code
        == 403
    )

    # 2. ADMIN 查询账号列表：零密码哈希/盐值回显，东八区时间，附可用运营负责人名单
    r_list = client.get("/api/v1/admin/users", headers=h_admin)
    assert r_list.status_code == 200
    list_body = r_list.json()
    assert {"王宇", "徐晨波"}.issubset(set(list_body["available_supervisors"]))
    raw_dump = json.dumps(list_body, ensure_ascii=False)
    assert "password_hash" not in raw_dump
    assert "password_salt" not in raw_dump
    assert list_body["users"][0]["created_at"].endswith("+08:00")

    # 3. 严禁停用或降权系统中最后一名活跃 ADMIN -> 409
    assert (
        client.put(f"/api/v1/admin/users/{admin_u.user_id}", json={"is_active": False}, headers=h_admin).status_code
        == 409
    )
    assert (
        client.put(f"/api/v1/admin/users/{admin_u.user_id}", json={"role": "ANALYST"}, headers=h_admin).status_code
        == 409
    )

    # 输入模型严格 extra='forbid'
    assert (
        client.post(
            "/api/v1/admin/users",
            json={
                "username": "sup_extra",
                "display_name": "额外字段",
                "password": "Password123!",
                "role": "VIEWER",
                "unexpected": True,
            },
            headers=h_admin,
        ).status_code
        == 422
    )

    # 4. ADMIN 创建受限运营负责人账号（王宇），验证重复用户名 409
    r_create = client.post(
        "/api/v1/admin/users",
        json={
            "username": "sup_wangyu",
            "display_name": "王宇（运营负责人）",
            "password": "WangPass#2026",
            "role": "VIEWER",
            "scope_supervisors": ["王宇", "王宇"],
        },
        headers=h_admin,
    )
    assert r_create.status_code == 201
    created_u = r_create.json()["user"]
    assert created_u["scope_supervisors"] == ["王宇"]
    assert created_u["created_at"].endswith("+08:00")
    assert (
        client.post(
            "/api/v1/admin/users",
            json={"username": "sup_wangyu", "display_name": "重复", "password": "Password123!", "role": "VIEWER"},
            headers=h_admin,
        ).status_code
        == 409
    )

    # 5. 受限运营负责人全链路行级隔离验收（4页看板、单店详情、Excel导出、简报、智能视角、多月趋势）
    h_wang = _login_hdr(client, "sup_wangyu", "WangPass#2026")
    assert client.get("/api/v1/admin/users", headers=h_wang).status_code == 403

    flt_w = client.get(f"/api/v1/dashboard/filters?version_id={ver_id}", headers=h_wang).json()
    assert flt_w["options"]["supervisors"] == ["王宇"]

    for ep in ("overview", "online-sales", "member-structure", "member-assets"):
        rows = client.get(f"/api/v1/dashboard/{ep}?version_id={ver_id}", headers=h_wang).json()["store_rows"]
        assert len(rows) == 1
        assert rows[0]["store_name"] == "沈阳测试A店K"
        assert rows[0]["supervisor"] == "王宇"

    assert client.get(f"/api/v1/dashboard/stores/长春测试B店L?version_id={ver_id}", headers=h_wang).status_code == 404
    assert client.get(f"/api/v1/dashboard/stores/沈阳测试A店K?version_id={ver_id}", headers=h_wang).status_code == 200

    # Excel 导出隔离
    r_xlsx = client.get(f"/api/v1/dashboard/export-xlsx?page=overview&version_id={ver_id}", headers=h_wang)
    assert r_xlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content), data_only=True)
    ws = wb["单店明细"]
    exported_stores = [ws.cell(row=r, column=1).value for r in range(2, ws.max_row + 1)]
    wb.close()
    assert exported_stores == ["沈阳测试A店K"]

    # 经营简报与智能视角隔离
    r_brief = client.post(
        "/api/v1/ai/brief/generate",
        json={"version_id": ver_id, "force_deterministic": True},
        headers=h_wang,
    )
    assert r_brief.status_code == 201
    assert r_brief.json()["report"]["filter_summary"]["scope_supervisors"] == ["王宇"]

    r_nl = client.post(
        "/api/v1/ai/view-patch",
        json={"query": "只看徐晨波的店", "current_page": "overview", "version_id": ver_id},
        headers=h_wang,
    )
    assert r_nl.status_code == 200
    assert r_nl.json()["scope_blocked"] is True
    assert r_nl.json()["patch"]["supervisor"] == "王宇"

    # 多月趋势隔离（仅聚合王宇 90 万，不含徐晨波 10 万）
    r_mm_w = client.get("/api/v1/dashboard/multi-month-trend", headers=h_wang)
    assert r_mm_w.status_code == 200
    assert r_mm_w.json()["summary"]["latest_sales_wan"] == 90.0

    # 6. 管理员重置密码与停用账号立即生效
    r_pwd = client.put(
        f"/api/v1/admin/users/{created_u['user_id']}",
        json={"new_password": "NewWangPass#2027", "display_name": "王宇（已改名）"},
        headers=h_admin,
    )
    assert r_pwd.status_code == 200
    assert r_pwd.json()["user"]["display_name"] == "王宇（已改名）"
    assert client.post("/api/v1/auth/login", json={"username": "sup_wangyu", "password": "WangPass#2026"}).status_code == 401
    h_wang_new = _login_hdr(client, "sup_wangyu", "NewWangPass#2027")

    assert (
        client.put(
            f"/api/v1/admin/users/{created_u['user_id']}",
            json={"is_active": False},
            headers=h_admin,
        ).status_code
        == 200
    )
    assert client.get("/api/v1/auth/me", headers=h_wang_new).status_code == 401


def test_r09_auto_sync_scheduler_config_idempotency_new_batch_and_window(tmp_path: Path) -> None:
    """校验自动轮询配置与 RBAC、测试默认不启线程、工作时段跳过、同批次零下载幂等跳过及新批次自动入库物化。"""
    # 构造两个不同批次（批次1 与 批次2 存在文件差异，模拟上游定时产出新完成批次）
    files_b1 = _build_synthetic_four_way_files()
    files_b2 = dict(_build_synthetic_four_way_files())
    # 修改批次 2 的 2106 使其产生新销售数据与不同 SHA-256（代表新批次更新）
    files_b2["bi_2106_current"] = (
        files_b1["bi_2106_current"][0],
        _xlsx_bytes(
            {
                "商品及会员自由查询": [
                    ["销售日期", "渠道三级名称_区域", "店铺名称", "订单来源系统", "销售件数", "销售金额"],
                    ["2026-12-01", "东北区域", "沈阳中兴K", "POS", 3, 150000.00],
                    ["合计", "", "", "", 3, 150000.00],
                ]
            }
        ),
    )

    def _build_batch(job_id: str, fmap: dict[str, tuple[str, bytes]]) -> tuple[dict, bytes]:
        manifest_obj = {
            "job_id": job_id,
            "target_month": "2026-12",
            "area_code": "QY1201",
            "reports": [
                {
                    "report_key": rk,
                    "filename": fname,
                    "status": "success",
                    "sha256": _sha256_bytes(raw),
                }
                for rk, (fname, raw) in fmap.items()
            ],
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest_obj, ensure_ascii=False))
            for _rk, (fname, raw) in fmap.items():
                zf.writestr(fname, raw)
        return manifest_obj, buf.getvalue()

    manifest_b1, zip_b1 = _build_batch("bc_auto_001", files_b1)
    manifest_b2, zip_b2 = _build_batch("bc_auto_002", files_b2)

    state = {"active_batch": 1, "archive_downloads": 0}

    def _mock_weboperon(req: httpx.Request) -> httpx.Response:
        if req.headers.get("X-API-Key") != "wo_ro_autosync_secret_key":
            return httpx.Response(401, json={"detail": "invalid api key"})
        is_b1 = state["active_batch"] == 1
        cur_m = manifest_b1 if is_b1 else manifest_b2
        cur_z = zip_b1 if is_b1 else zip_b2
        cur_files = files_b1 if is_b1 else files_b2
        jid = cur_m["job_id"]
        path = req.url.path
        if path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": jid, "target_month": "2026-12", "area_code": "QY1201"})
        if path == f"/api/v1/bulk-collect/jobs/{jid}/manifest":
            return httpx.Response(200, json=cur_m)
        if path == f"/api/v1/bulk-collect/jobs/{jid}/archive.zip":
            state["archive_downloads"] += 1
            return httpx.Response(200, content=cur_z, headers={"content-type": "application/zip"})
        if path.startswith(f"/api/v1/bulk-collect/jobs/{jid}/files/"):
            rk = path.rsplit("/", 1)[-1]
            if rk in cur_files:
                return httpx.Response(200, content=cur_files[rk][1])
        return httpx.Response(404, json={"detail": path})

    settings = AppSettings(
        sqlite_db_path=str(tmp_path / "r09_autosync.db"),
        snapshots_dir=str(tmp_path / "snapshots"),
    )
    assert settings.auto_sync_background_enabled is False  # 测试环境默认不启动后台线程

    app = create_backend_app(
        settings=settings,
        master_key=generate_master_key(),
        jwt_secret="r09-autosync-jwt-secret-key-32bytes!!",
        transport_factory=lambda _u: httpx.MockTransport(_mock_weboperon),
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="Password123!", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="Password123!", role="ANALYST")
    auth.ensure_user(username="viewer", display_name="只读", password="Password123!", role="VIEWER")

    client = TestClient(app)
    h_admin = _login_hdr(client, "admin", "Password123!")
    h_analyst = _login_hdr(client, "analyst", "Password123!")
    h_viewer = _login_hdr(client, "viewer", "Password123!")

    # 1. 初始状态：默认未启用，后台守护线程未启动，RBAC 生效
    st0 = client.get("/api/v1/upstream/auto-sync", headers=h_viewer).json()
    assert st0["config"]["enabled"] is False
    assert st0["scheduler_running"] is False
    assert st0["can_manage"] is False
    assert client.put("/api/v1/upstream/auto-sync", json={"enabled": True, "interval_minutes": 15, "area_code": "QY1201"}, headers=h_analyst).status_code == 403
    assert client.post("/api/v1/upstream/auto-sync/run-now", headers=h_viewer).status_code == 403

    # 2. 尚无上游连接时触发检查 -> 返回 no_connection 不报错
    r_noconn = client.post("/api/v1/upstream/auto-sync/run-now", headers=h_analyst)
    assert r_noconn.status_code == 200
    assert r_noconn.json()["run"]["result"] == "no_connection"

    # 3. ADMIN 配置上游连接与自动调度策略（启用 + 工作时段 08:00-22:00）
    assert (
        client.put(
            "/api/v1/upstream/connections",
            json={
                "name": "weboperon-103",
                "base_url": "http://10.0.2.103",
                "tenant_id": "tenant_a",
                "api_key": "wo_ro_autosync_secret_key",
                "default_area_code": "QY1201",
                "is_default": True,
            },
            headers=h_admin,
        ).status_code
        == 200
    )

    r_cfg = client.put(
        "/api/v1/upstream/auto-sync",
        json={
            "enabled": True,
            "interval_minutes": 30,
            "area_code": "QY1201",
            "schedule_window": "work_hours",
            "work_start_hour": 8,
            "work_end_hour": 22,
        },
        headers=h_admin,
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["config"]["enabled"] is True

    # 4. 非工作时段（北京时间 23:30）自动调度跳过，零网络请求
    skip_res = app.state.auto_sync_scheduler.run_once(
        manual=False,
        now_dt=datetime(2026, 12, 25, 23, 30, tzinfo=CN_TZ),
    )
    assert skip_res["result"] == "skipped_window"
    assert skip_res["ran_at"].endswith("+08:00")
    assert state["archive_downloads"] == 0

    # 5. 首次拉取 Batch 1 -> 自动下载、入库、物化并激活
    r_run1 = client.post("/api/v1/upstream/auto-sync/run-now", headers=h_analyst)
    assert r_run1.status_code == 200
    b1_run = r_run1.json()["run"]
    assert b1_run["result"] == "new_snapshot"
    assert b1_run["job_id"] == "bc_auto_001"
    assert b1_run["ran_at"].endswith("+08:00")
    assert state["archive_downloads"] == 1
    assert app.state.etl_pipeline.is_materialized(b1_run["version_id"]) is True

    # 6. 上游无新批次时再次触发 -> 依赖 SHA-256 幂等跳过，零 ZIP 下载！
    r_run2 = client.post("/api/v1/upstream/auto-sync/run-now", headers=h_analyst)
    assert r_run2.status_code == 200
    assert r_run2.json()["run"]["result"] == "up_to_date"
    assert r_run2.json()["run"]["idempotent_reused"] is True
    assert state["archive_downloads"] == 1  # 确认零下载！

    # 7. 上游产出新完成批次 Batch 2 -> 自动拉取入库物化并激活
    state["active_batch"] = 2
    r_run3 = client.post("/api/v1/upstream/auto-sync/run-now", headers=h_admin)
    assert r_run3.status_code == 200
    b2_run = r_run3.json()["run"]
    assert b2_run["result"] == "new_snapshot"
    assert b2_run["job_id"] == "bc_auto_002"
    assert state["archive_downloads"] == 2
    assert r_run3.json()["status"]["state"]["total_synced_new"] == 2
    assert r_run3.json()["status"]["state"]["last_run_at"].endswith("+08:00")


def _seed_scaled_month(
    engine,
    cfg: AppSettings,
    *,
    version_id: str,
    target_month: str,
    scale_a: Decimal,
    scale_b: Decimal,
    is_active: bool,
) -> None:
    """向测试库写入指定月份的合成快照并物化，支持精确校验跨月环比与负责人隔离。"""
    parsed = _make_synthetic_parsed()
    # 按比例缩放沈阳测试A店K（王宇）与长春测试B店L（徐晨波）的当期销售、双商城与储值
    r2101 = parsed["bi_2101_store_current"]
    new_2101_recs = []
    for rec in r2101.records:
        cp = dict(rec)
        if cp["store_name"] == "沈阳测试A店K":
            cp["sales_yuan"] = (Decimal("1000000.00") * scale_a).quantize(Decimal("0.01"))
            cp["sales_wan"] = cp["sales_yuan"] / Decimal("10000")
            cp["target_yuan"] = Decimal("1000000.00")
            cp["target_wan"] = Decimal("100")
        elif cp["store_name"] == "长春测试B店L":
            cp["sales_yuan"] = (Decimal("500000.00") * scale_b).quantize(Decimal("0.01"))
            cp["sales_wan"] = cp["sales_yuan"] / Decimal("10000")
            cp["target_yuan"] = Decimal("500000.00")
            cp["target_wan"] = Decimal("50")
        new_2101_recs.append(cp)
    parsed["bi_2101_store_current"] = r2101.__class__(
        report_key=r2101.report_key,
        filename=r2101.filename,
        sha256=r2101.sha256,
        records=tuple(new_2101_recs),
        row_count=len(new_2101_recs),
    )

    r2106 = parsed["bi_2106_current"]
    new_2106_recs = []
    for rec in r2106.records:
        cp = dict(rec)
        if cp["store_name"] == "沈阳测试A店K":
            cp["sales_yuan"] = (cp["sales_yuan"] * scale_a).quantize(Decimal("0.01"))
        elif cp["store_name"] == "长春测试B店L":
            cp["sales_yuan"] = (cp["sales_yuan"] * scale_b).quantize(Decimal("0.01"))
        new_2106_recs.append(cp)
    parsed["bi_2106_current"] = r2106.__class__(
        report_key=r2106.report_key,
        filename=r2106.filename,
        sha256=r2106.sha256,
        records=tuple(new_2106_recs),
        row_count=len(new_2106_recs),
    )

    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=version_id,
                title=f"{target_month} 合成快照",
                source_type="upload",
                target_month=target_month,
                period_start=f"{target_month}-01",
                period_end=f"{target_month}-23",
                area_code="QY1201",
                status="ready",
                is_active=is_active,
                snapshot_dir=str(Path(cfg.snapshots_dir) / version_id / "raw"),
                reconciliation_json=json.dumps({"all_passed": True}, ensure_ascii=False),
            )
        )
        session.commit()

    RetailEtlPipeline(engine=engine, settings=cfg).materialize_version(version_id, parsed_reports=parsed, force=True)


def test_r09_multi_month_trend_deterministic_mom_single_month_and_scope(tmp_path: Path) -> None:
    """校验单月友好降级、跨月 Decimal 环比精算、手动勾选对比月份与运营负责人行级权限隔离。"""
    cfg = AppSettings(
        sqlite_db_path=str(tmp_path / "r09_mm.db"),
        snapshots_dir=str(tmp_path / "snaps"),
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)

    # 先仅写入 2026-10（单月场景）: A店(王宇)=80万, B店(徐晨波)=40万 -> 合计 120万
    _seed_scaled_month(engine, cfg, version_id="ver_2026_10", target_month="2026-10", scale_a=Decimal("0.8"), scale_b=Decimal("0.8"), is_active=True)

    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r09-mm-jwt-secret-key-at-least-32-bytes!",
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="Password123!", role="ADMIN")
    auth.ensure_user(
        username="sup_wang",
        display_name="王宇",
        password="Password123!",
        role="VIEWER",
        scope_supervisors=("王宇",),
    )

    client = TestClient(app)
    h_admin = _login_hdr(client, "admin", "Password123!")
    h_wang = _login_hdr(client, "sup_wang", "Password123!")

    # 1. 单月基线友好降级（零报错 + 单月提示 + MoM=None）
    r_single = client.get("/api/v1/dashboard/multi-month-trend", headers=h_admin)
    assert r_single.status_code == 200
    s_body = r_single.json()
    assert s_body["summary"]["is_single_month"] is True
    assert "多个月份" in s_body["summary"]["single_month_hint"]
    assert s_body["series"][0]["sales_wan"] == 120.0
    assert s_body["series"][0]["sales_mom_pct"] is None

    # 2. 再写入 2026-11（A=100万, B=50万 -> 合计 150万，环比 +25%）与 2026-12（A=120万, B=60万 -> 合计 180万，环比 +20%）
    _seed_scaled_month(engine, cfg, version_id="ver_2026_11", target_month="2026-11", scale_a=Decimal("1.0"), scale_b=Decimal("1.0"), is_active=False)
    _seed_scaled_month(engine, cfg, version_id="ver_2026_12", target_month="2026-12", scale_a=Decimal("1.2"), scale_b=Decimal("1.2"), is_active=True)

    r_3m = client.get("/api/v1/dashboard/multi-month-trend", headers=h_admin)
    assert r_3m.status_code == 200
    b3 = r_3m.json()
    assert b3["summary"]["is_single_month"] is False
    assert [x["month"] for x in b3["series"]] == ["2026-10", "2026-11", "2026-12"]
    assert [x["sales_wan"] for x in b3["series"]] == [120.0, 150.0, 180.0]
    assert b3["series"][0]["sales_mom_pct"] is None
    assert b3["series"][1]["sales_mom_pct"] == 25.0
    assert b3["series"][2]["sales_mom_pct"] == 20.0
    assert b3["summary"]["cumulative_sales_wan"] == 450.0
    assert b3["summary"]["avg_monthly_sales_wan"] == 150.0

    # 3. 手动勾选跳月对比 2026-10 与 2026-12 -> R10.4 严格相邻月环比规则：非相邻跳月环比返回 None（前端展示 —）
    r_pick = client.get("/api/v1/dashboard/multi-month-trend?months=2026-10,2026-12", headers=h_admin)
    assert r_pick.status_code == 200
    bp = r_pick.json()
    assert [x["month"] for x in bp["series"]] == ["2026-10", "2026-12"]
    assert bp["series"][1]["sales_mom_pct"] is None

    # 4. 运营负责人行级隔离：王宇仅聚合沈阳测试A店K（80 -> 100 -> 120 万），绝不含徐晨波的店
    r_w3 = client.get("/api/v1/dashboard/multi-month-trend", headers=h_wang)
    assert r_w3.status_code == 200
    bw = r_w3.json()
    assert [x["sales_wan"] for x in bw["series"]] == [80.0, 100.0, 120.0]
    assert bw["summary"]["cumulative_sales_wan"] == 300.0
    assert bw["series"][1]["sales_mom_pct"] == 25.0
    assert bw["series"][2]["sales_mom_pct"] == 20.0


def test_r09_live_24_reports_multi_month_single_baseline_and_zero_pii(live_24_db_copy) -> None:
    """真机 24 表端到端：单月多月趋势基线精确对齐 1757.38 万 / 双商城 54.05 万 / 积分 79.4% / 券带动 278.14 万且零 PII。"""
    cfg, engine, _ver_id, _template = live_24_db_copy
    app = create_backend_app(
        settings=cfg,
        engine=engine,
        master_key=generate_master_key(),
        jwt_secret="r09-live-mm-jwt-secret-key-32bytes!!",
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="Password123!", role="ADMIN")
    client = TestClient(app)
    h_admin = _login_hdr(client, "admin", "Password123!")

    r = client.get("/api/v1/dashboard/multi-month-trend", headers=h_admin)
    assert r.status_code == 200
    body = r.json()
    assert body["summary"]["is_single_month"] is True
    assert body["summary"]["latest_month"] == "2026-12"
    assert body["summary"]["latest_sales_wan"] == 1757.38
    assert body["summary"]["latest_mall_wan"] == 54.05
    pt = body["series"][0]
    assert pt["points_digestion_rate_pct"] == 79.4
    assert pt["coupon_driven_sales_wan"] == 278.14
    assert pt["total_members"] == 437236
    assert not _PHONE_RE.search(json.dumps(body, ensure_ascii=False))
