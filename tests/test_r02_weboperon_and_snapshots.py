# -*- coding: utf-8 -*-
"""R02 · 离线合成全链路测试（MockTransport 仿真 WebOperon、降级补拉、SHA-256 拒收、幂等去重、上传、版本切换与 RBAC）。"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import stat
import zipfile

from fastapi.testclient import TestClient
import httpx
import openpyxl
import pytest

from backend.app import create_backend_app
from backend.version import APP_VERSION
from core.crypto import decrypt_secret, encrypt_secret, generate_master_key
from core.settings import AppSettings
from core.snapshot_service import infer_report_key_from_filename


def _xlsx_bytes(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_synthetic_four_way_files() -> dict[str, tuple[str, bytes]]:
    b_2106 = _xlsx_bytes(
        {
            "商品及会员自由查询": [
                ["销售日期", "渠道三级名称_区域", "店铺名称", "订单来源系统", "销售件数", "销售金额"],
                ["2026-12-01", "东北区域", "沈阳中兴K", "POS", 2, 100000.50],
                ["合计", "", "", "", 2, 100000.50],
            ]
        }
    )
    b_2101a = _xlsx_bytes(
        {
            "销售计划达成-消费区域": [
                ["渠道三级名称_区域", "销售目标_当期(万)", "销售金额_当期(万)", "销售金额_同期(万)"],
                ["合计", 20, 10.00005, 9],
                ["东北区域", 20, 10.00005, 9],
            ]
        }
    )
    b_2101s = _xlsx_bytes(
        {
            "销售计划达成-店铺明细": [
                [
                    "渠道三级名称_区域",
                    "业态大类",
                    "战队名称",
                    "分管督导",
                    "店铺编码",
                    "店铺名称",
                    "销售目标_当期(万)",
                    "销售金额_当期(万)",
                    "销售金额_同期(万)",
                ],
                ["合计", "", "", "", "", "", 20, 10.00005, 9],
                ["东北区域", "百货店", "东北KR组", "王宇", "1350", "沈阳中兴K", 20, 10.00005, 9],
            ]
        }
    )
    b_4406 = _xlsx_bytes(
        {
            "sheet1": [
                [
                    "消费区域",
                    "消费门店",
                    "礼品期初库存",
                    "礼品期末库存",
                    "店铺等级",
                    "督导",
                    "礼品核销量",
                    "带动销售额",
                    "门店总销售额",
                    "带动销售额占比",
                    "有礼品订单数",
                    "门店总净单数",
                    "有礼品订单数占比",
                ],
                ["东北区域", "沈阳中兴K", 50, 40, "特甲", "王宇", 10, 50000.25, 100000.50, 0.5, 8, 20, 0.4],
                ["整体 - 汇总", "", 50, 40, "", "", 10, 50000.25, 100000.50, 0.5, 8, 20, 0.4],
            ]
        }
    )
    return {
        "bi_2106_current": ("2106_商品及会员自由查询_2026-12_QY1201.xlsx", b_2106),
        "bi_2101_area_current": ("2101_销售计划达成_区域_2026-12_ALL.xlsx", b_2101a),
        "bi_2101_store_current": ("2101_销售计划达成_店铺明细_2026-12_QY1201.xlsx", b_2101s),
        "bi_4406_current": ("4406_礼品核销_门店_2026-12_QY1201.xlsx", b_4406),
    }


def _make_mock_weboperon_transport(
    files_map: dict[str, tuple[str, bytes]],
    *,
    job_id: str = "bc_20261224_mock01",
    omit_in_zip: set[str] | None = None,
    corrupt_single_file_key: str | None = None,
) -> httpx.MockTransport:
    omit = omit_in_zip or set()
    reports = [
        {
            "report_key": key,
            "filename": fname,
            "sha256": _sha256_bytes(raw),
            "size_bytes": len(raw),
            "status": "success",
        }
        for key, (fname, raw) in files_map.items()
    ]
    manifest = {
        "schema_version": "w35.manifest.v1",
        "job_id": job_id,
        "tenant_id": "tenant_a",
        "target_month": "2026-12",
        "area_code": "QY1201",
        "summary": {"total": len(reports), "success": len(reports), "failed": 0, "pending": 0},
        "reports": reports,
    }
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for key, (fname, raw) in files_map.items():
            if key not in omit:
                zf.writestr(fname, raw)
    zip_bytes = zip_buf.getvalue()

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/login":
            body = json.loads(request.content.decode("utf-8"))
            if body.get("username") == "sync_bot" and body.get("password") == "SuperSecret#2026":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "mock-weboperon-jwt",
                        "token_type": "bearer",
                        "expires_at_iso": "2099-01-01T00:00:00+00:00",
                        "user": {"username": "sync_bot"},
                    },
                )
            return httpx.Response(401, json={"detail": "bad credentials"})

        if request.headers.get("Authorization") != "Bearer mock-weboperon-jwt":
            return httpx.Response(401, json={"detail": "unauthorized"})

        if path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": job_id, "target_month": "2026-12", "area_code": "QY1201"})
        if path == "/api/v1/bulk-collect/jobs":
            return httpx.Response(200, json={"jobs": [{"job_id": job_id, "status": "completed"}]})
        if path == f"/api/v1/bulk-collect/jobs/{job_id}/manifest":
            return httpx.Response(200, json=manifest)
        if path == f"/api/v1/bulk-collect/jobs/{job_id}/archive.zip":
            return httpx.Response(200, content=zip_bytes, headers={"content-type": "application/zip"})
        if path.startswith(f"/api/v1/bulk-collect/jobs/{job_id}/files/"):
            rk = path.rsplit("/", 1)[-1]
            if rk in files_map:
                data = b"TAMPERED-CORRUPT-BYTES" if rk == corrupt_single_file_key else files_map[rk][1]
                return httpx.Response(200, content=data)
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(404, json={"detail": f"unhandled {path}"})

    return httpx.MockTransport(_handler)


def _setup_app(tmp_path: Path, transport: httpx.BaseTransport) -> tuple[TestClient, dict[str, str]]:
    settings = AppSettings(
        sqlite_db_path=str(tmp_path / "r02.db"),
        snapshots_dir=str(tmp_path / "snapshots"),
        pii_hash_salt="r02-unit-salt",
    )
    app = create_backend_app(
        settings=settings,
        master_key=generate_master_key(),
        jwt_secret="r02-unit-jwt-secret-key-at-least-32-bytes!",
        transport_factory=lambda _url: transport,
    )
    auth = app.state.auth_service
    auth.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    auth.ensure_user(username="analyst", display_name="分析师", password="AnalystPass#2026", role="ANALYST")
    auth.ensure_user(username="viewer", display_name="查看员", password="ViewerPass#2026", role="VIEWER")
    client = TestClient(app)

    tokens: dict[str, str] = {}
    for u, p in (("admin", "AdminPass#2026"), ("analyst", "AnalystPass#2026"), ("viewer", "ViewerPass#2026")):
        r = client.post("/api/v1/auth/login", json={"username": u, "password": p})
        assert r.status_code == 200
        tokens[u] = r.json()["access_token"]
    return client, tokens


def test_crypto_roundtrip_and_filename_inference() -> None:
    key = generate_master_key()
    from core.crypto import decode_master_key

    kb = decode_master_key(key)
    ct, nonce = encrypt_secret("TopSecret#123", key_bytes=kb, aad="aad-1")
    assert b"TopSecret" not in ct
    assert decrypt_secret(ct, nonce, key_bytes=kb, aad="aad-1") == "TopSecret#123"
    assert infer_report_key_from_filename("4406_礼品核销_门店_2026-12_QY1201.xlsx") == "bi_4406_current"
    assert infer_report_key_from_filename("2106_商品及会员自由查询_同期_2026-12_QY1201.xlsx") == "bi_2106_prior"
    assert infer_report_key_from_filename("POS_充值消费记录查询_2026-12_QY1201.xls") == "pos_recharge_current"


def test_weboperon_sync_fallback_idempotency_and_rbac(tmp_path: Path) -> None:
    files_map = _build_synthetic_four_way_files()
    # 故意在 archive.zip 中遗漏 bi_4406_current，验证自动降级单文件补拉
    transport = _make_mock_weboperon_transport(files_map, omit_in_zip={"bi_4406_current"})
    client, tokens = _setup_app(tmp_path, transport)

    # 1. /health 带版本号
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["version"] == APP_VERSION
    assert h.json()["database"] == "ok"

    # 2. RBAC 校验：ANALYST 与 VIEWER 均不能配置上游连接；仅 ADMIN 可配置
    conn_payload = {
        "name": "eeka-prod",
        "base_url": "http://weboperon.internal:8080",
        "tenant_id": "tenant_a",
        "username": "sync_bot",
        "password": "SuperSecret#2026",
        "default_area_code": "QY1201",
    }
    assert client.put("/api/v1/upstream/connections", json=conn_payload, headers={"Authorization": f"Bearer {tokens['analyst']}"}).status_code == 403
    assert client.put("/api/v1/upstream/connections", json=conn_payload, headers={"Authorization": f"Bearer {tokens['viewer']}"}).status_code == 403
    r_conn = client.put("/api/v1/upstream/connections", json=conn_payload, headers={"Authorization": f"Bearer {tokens['admin']}"})
    assert r_conn.status_code == 200
    assert "SuperSecret#2026" not in r_conn.text
    assert r_conn.json()["connection"]["password_masked"] == "********"

    # 3. 探测连接
    r_probe = client.post("/api/v1/upstream/connections/probe", json={}, headers={"Authorization": f"Bearer {tokens['analyst']}"})
    assert r_probe.status_code == 200
    assert r_probe.json()["ok"] is True
    assert r_probe.json()["latest_job_id"] == "bc_20261224_mock01"

    # 4. VIEWER 禁止拉数，ANALYST 执行拉数 -> 触发 bi_4406_current 单文件降级补拉 + 四方勾稽通过
    assert client.post("/api/v1/snapshots/sync", json={}, headers={"Authorization": f"Bearer {tokens['viewer']}"}).status_code == 403
    r_sync = client.post("/api/v1/snapshots/sync", json={"target_month": "2026-12"}, headers={"Authorization": f"Bearer {tokens['analyst']}"})
    assert r_sync.status_code == 201
    body = r_sync.json()
    assert body["idempotent_reused"] is False
    assert body["fallback_keys"] == ["bi_4406_current"]
    ver1 = body["version"]
    assert ver1["is_active"] is True
    assert ver1["parsed_ok_count"] == 4
    assert ver1["reconciliation"]["all_passed"] is True

    # 验证磁盘原件已置只读
    raw_file = next((tmp_path / "snapshots" / ver1["version_id"] / "raw").glob("4406*.xlsx"))
    assert not (raw_file.stat().st_mode & stat.S_IWUSR)

    # 5. 二次同步同批次 -> 幂等复用，不重复落盘
    r_sync2 = client.post("/api/v1/snapshots/sync", json={"target_month": "2026-12"}, headers={"Authorization": f"Bearer {tokens['analyst']}"})
    assert r_sync2.status_code == 201
    assert r_sync2.json()["idempotent_reused"] is True
    assert r_sync2.json()["version"]["version_id"] == ver1["version_id"]

    # 6. VIEWER 可读取列表/详情并下载原件，但不可删除或激活
    assert client.get("/api/v1/snapshots", headers={"Authorization": f"Bearer {tokens['viewer']}"}).status_code == 200
    r_dl = client.get(
        f"/api/v1/snapshots/{ver1['version_id']}/files/bi_4406_current",
        headers={"Authorization": f"Bearer {tokens['viewer']}"},
    )
    assert r_dl.status_code == 200
    assert _sha256_bytes(r_dl.content) == _sha256_bytes(files_map["bi_4406_current"][1])
    assert client.delete(f"/api/v1/snapshots/{ver1['version_id']}", headers={"Authorization": f"Bearer {tokens['analyst']}"}).status_code == 409

    # 7. 审计日志零明文密码
    r_audit = client.get("/api/v1/audit/logs", headers={"Authorization": f"Bearer {tokens['admin']}"})
    assert r_audit.status_code == 200
    assert "SuperSecret#2026" not in r_audit.text
    assert len(r_audit.json()["logs"]) >= 2


def test_sha256_tamper_rejected_fail_closed(tmp_path: Path) -> None:
    files_map = _build_synthetic_four_way_files()
    transport = _make_mock_weboperon_transport(
        files_map,
        omit_in_zip={"bi_4406_current"},
        corrupt_single_file_key="bi_4406_current",
    )
    client, tokens = _setup_app(tmp_path, transport)
    client.put(
        "/api/v1/upstream/connections",
        json={
            "name": "tamper-test",
            "base_url": "http://weboperon.internal:8080",
            "tenant_id": "tenant_a",
            "username": "sync_bot",
            "password": "SuperSecret#2026",
        },
        headers={"Authorization": f"Bearer {tokens['admin']}"},
    )
    r_sync = client.post("/api/v1/snapshots/sync", json={}, headers={"Authorization": f"Bearer {tokens['analyst']}"})
    assert r_sync.status_code == 422
    assert "SHA-256 mismatch" in r_sync.json()["detail"]
    # 失败后不得留下脏版本记录
    assert len(client.get("/api/v1/snapshots", headers={"Authorization": f"Bearer {tokens['admin']}"}).json()["versions"]) == 0


def test_manual_zip_and_single_files_upload_and_version_switching(tmp_path: Path) -> None:
    files_map = _build_synthetic_four_way_files()
    transport = _make_mock_weboperon_transport(files_map)
    client, tokens = _setup_app(tmp_path, transport)
    hdr = {"Authorization": f"Bearer {tokens['analyst']}"}

    # 1. 手动 ZIP 上传
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for _k, (fname, raw) in files_map.items():
            zf.writestr(fname, raw)
    r_zip = client.post(
        "/api/v1/snapshots/upload-zip",
        files={"file": ("batch_2026_12.zip", zbuf.getvalue(), "application/zip")},
        data={"target_month": "2026-12", "title": "手工ZIP版本", "activate": "true"},
        headers=hdr,
    )
    assert r_zip.status_code == 201
    v_zip = r_zip.json()["version"]
    assert v_zip["parsed_ok_count"] == 4
    assert v_zip["reconciliation"]["all_passed"] is True
    assert v_zip["is_active"] is True

    # 2. 手动单文件上传（不激活）
    fname, raw = files_map["bi_4406_current"]
    r_single = client.post(
        "/api/v1/snapshots/upload-files",
        files=[("files", (fname, raw, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))],
        data={"target_month": "2026-12", "title": "单表补传", "activate": "false"},
        headers=hdr,
    )
    assert r_single.status_code == 201
    v_single = r_single.json()["version"]
    assert v_single["is_active"] is False
    assert v_single["parsed_ok_count"] == 1

    # 3. 切换激活至 v_single，原 v_zip 完整保留并可被删除
    r_act = client.post(f"/api/v1/snapshots/{v_single['version_id']}/activate", headers=hdr)
    assert r_act.status_code == 200
    assert r_act.json()["version"]["is_active"] is True
    assert client.get(f"/api/v1/snapshots/{v_zip['version_id']}", headers=hdr).json()["version"]["is_active"] is False

    r_del = client.delete(f"/api/v1/snapshots/{v_zip['version_id']}", headers=hdr)
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True


def test_weboperon_x_api_key_probe_sync_invalid_401_and_zero_plaintext(tmp_path: Path) -> None:
    """R02.1 · 验证 WebOperon V1.1.1 只读 X-API-Key 探测、拉数、单文件补拉、错误 Key 401 拒收与零明文回显。"""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from core.db_models import UpstreamConnectionORM
    from core.snapshot_service import _decode_connection_secret
    from core.weboperon_client import WebOperonAuthError, WebOperonClient

    files_map = _build_synthetic_four_way_files()
    job_id = "bc_20261225_apikey01"
    valid_key = "wo_ro_live_9f8e7d6c5b4a3210_secret"
    wrong_key = "wo_ro_wrong_key_00000000_invalid"
    login_calls = 0

    reports = [
        {
            "report_key": key,
            "filename": fname,
            "sha256": _sha256_bytes(raw),
            "size_bytes": len(raw),
            "status": "success",
        }
        for key, (fname, raw) in files_map.items()
    ]
    manifest = {
        "schema_version": "w35.manifest.v1",
        "job_id": job_id,
        "tenant_id": "tenant_a",
        "target_month": "2026-12",
        "area_code": "QY1201",
        "summary": {"total": len(reports), "success": len(reports), "failed": 0, "pending": 0},
        "reports": reports,
    }
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for key, (fname, raw) in files_map.items():
            if key != "bi_4406_current":  # 故意缺 1 件验证 X-API-Key 降级单文件补拉
                zf.writestr(fname, raw)
    zip_bytes = zip_buf.getvalue()

    def _v111_handler(request: httpx.Request) -> httpx.Response:
        nonlocal login_calls
        path = request.url.path
        if path == "/api/v1/auth/login":
            login_calls += 1
            # 生产环境登录含图形验证码：若误走登录必拦截
            return httpx.Response(403, json={"detail": "CAPTCHA required on /auth/login"})

        key_hdr = request.headers.get("X-API-Key")
        if key_hdr != valid_key:
            return httpx.Response(401, json={"detail": "Invalid or missing X-API-Key"})

        if path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": job_id, "target_month": "2026-12", "area_code": "QY1201"})
        if path == "/api/v1/bulk-collect/jobs":
            return httpx.Response(200, json={"jobs": [{"job_id": job_id, "status": "completed"}]})
        if path == f"/api/v1/bulk-collect/jobs/{job_id}":
            return httpx.Response(200, json={"job_id": job_id, "status": "completed"})
        if path == f"/api/v1/bulk-collect/jobs/{job_id}/manifest":
            return httpx.Response(200, json=manifest)
        if path == f"/api/v1/bulk-collect/jobs/{job_id}/archive.zip":
            return httpx.Response(200, content=zip_bytes, headers={"content-type": "application/zip"})
        if path.startswith(f"/api/v1/bulk-collect/jobs/{job_id}/files/"):
            rk = path.rsplit("/", 1)[-1]
            if rk in files_map:
                return httpx.Response(200, content=files_map[rk][1])
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(404, json={"detail": f"unhandled {path}"})

    transport = httpx.MockTransport(_v111_handler)
    client, tokens = _setup_app(tmp_path, transport)
    h_admin = {"Authorization": f"Bearer {tokens['admin']}"}
    h_analyst = {"Authorization": f"Bearer {tokens['analyst']}"}

    # 0. 旧版 R02 纯密码解码兼容核验
    assert _decode_connection_secret("LegacyPlainPwd#1") == ("LegacyPlainPwd#1", "")

    # 1. 配置纯 X-API-Key 上游连接（免填 username/password）
    r_conn = client.put(
        "/api/v1/upstream/connections",
        json={
            "name": "weboperon-103-ro",
            "base_url": "http://10.0.2.103:8080",
            "tenant_id": "tenant_a",
            "api_key": valid_key,
            "default_area_code": "QY1201",
        },
        headers=h_admin,
    )
    assert r_conn.status_code == 200
    assert valid_key not in r_conn.text
    conn_obj = r_conn.json()["connection"]
    assert conn_obj["auth_mode"] == "api_key"
    assert conn_obj["has_api_key"] is True
    assert conn_obj["api_key_masked"] == "********"
    assert conn_obj["has_password"] is False
    assert conn_obj["password_masked"] == ""

    # 验证落库密文不含明文 API Key
    with Session(client.app.state.engine) as session:
        row = session.execute(
            select(UpstreamConnectionORM).where(UpstreamConnectionORM.name == "weboperon-103-ro")
        ).scalar_one()
        assert valid_key.encode("utf-8") not in row.password_ciphertext

    # 2. 列表接口零明文回显
    r_list = client.get("/api/v1/upstream/connections", headers=h_analyst)
    assert r_list.status_code == 200
    assert valid_key not in r_list.text
    assert r_list.json()["connections"][0]["auth_mode"] == "api_key"

    # 3. X-API-Key 连通探测（零 /auth/login 调用）
    r_probe = client.post("/api/v1/upstream/connections/probe", json={}, headers=h_analyst)
    assert r_probe.status_code == 200
    assert r_probe.json()["ok"] is True
    assert r_probe.json()["auth_mode"] == "api_key"
    assert r_probe.json()["latest_job_id"] == job_id
    assert login_calls == 0

    # 4. X-API-Key 拉数 + 单文件降级补拉 + 四方勾稽通过（零 /auth/login 调用）
    r_sync = client.post("/api/v1/snapshots/sync", json={"target_month": "2026-12"}, headers=h_analyst)
    assert r_sync.status_code == 201
    assert r_sync.json()["fallback_keys"] == ["bi_4406_current"]
    assert r_sync.json()["version"]["reconciliation"]["all_passed"] is True
    assert login_calls == 0

    # 5. 错误 X-API-Key：客户端直接抛 WebOperonAuthError(HTTP 401)，REST 探测/拉数返回 502 且零明文泄露
    with WebOperonClient(
        base_url="http://10.0.2.103:8080",
        api_key=wrong_key,
        transport=transport,
    ) as bad_cli:
        assert bad_cli.auth_mode == "api_key"
        with pytest.raises(WebOperonAuthError, match="HTTP 401"):
            bad_cli.list_jobs()
    assert login_calls == 0

    r_bad_save = client.put(
        "/api/v1/upstream/connections",
        json={
            "name": "weboperon-103-ro",
            "base_url": "http://10.0.2.103:8080",
            "tenant_id": "tenant_a",
            "api_key": wrong_key,
        },
        headers=h_admin,
    )
    assert r_bad_save.status_code == 200
    assert wrong_key not in r_bad_save.text

    r_bad_probe = client.post("/api/v1/upstream/connections/probe", json={}, headers=h_analyst)
    assert r_bad_probe.status_code == 502
    assert "HTTP 401" in r_bad_probe.json()["detail"]
    assert wrong_key not in r_bad_probe.text

    r_bad_sync = client.post("/api/v1/snapshots/sync", json={}, headers=h_analyst)
    assert r_bad_sync.status_code == 502
    assert "HTTP 401" in r_bad_sync.json()["detail"]
    assert wrong_key not in r_bad_sync.text
    assert login_calls == 0

    # 6. 审计日志零明文回显
    r_audit = client.get("/api/v1/audit/logs", headers=h_admin)
    assert r_audit.status_code == 200
    assert valid_key not in r_audit.text
    assert wrong_key not in r_audit.text

    # 7. clear_api_key=True + 账号密码可平滑切回 JWT 模式
    r_switch = client.put(
        "/api/v1/upstream/connections",
        json={
            "name": "weboperon-103-ro",
            "base_url": "http://10.0.2.103:8080",
            "tenant_id": "tenant_a",
            "username": "sync_bot",
            "password": "FallbackPwd#2026",
            "clear_api_key": True,
        },
        headers=h_admin,
    )
    assert r_switch.status_code == 200
    assert "FallbackPwd#2026" not in r_switch.text
    assert r_switch.json()["connection"]["auth_mode"] == "password"
    assert r_switch.json()["connection"]["has_api_key"] is False
    assert r_switch.json()["connection"]["has_password"] is True


def test_r05_1_upstream_url_strip_collect_and_compact_default_title(tmp_path: Path) -> None:
    """R05.1 · 验证上游连接自动剔除末尾 /collect 路径与快照默认标题精简化（不直接拼超长 bc_ 编号）。"""
    files_map = _build_synthetic_four_way_files()
    transport = _make_mock_weboperon_transport(files_map, job_id="bc_20261225110253_44763b")
    client, tokens = _setup_app(tmp_path, transport)
    h_admin = {"Authorization": f"Bearer {tokens['admin']}"}
    h_analyst = {"Authorization": f"Bearer {tokens['analyst']}"}

    r_conn = client.put(
        "/api/v1/upstream/connections",
        json={
            "name": "weboperon-103",
            "base_url": "http://10.0.2.103/collect/",
            "tenant_id": "tenant_a",
            "username": "sync_bot",
            "password": "SuperSecret#2026",
            "default_area_code": "QY1201",
        },
        headers=h_admin,
    )
    assert r_conn.status_code == 200
    assert r_conn.json()["connection"]["base_url"] == "http://10.0.2.103"

    r_sync = client.post(
        "/api/v1/snapshots/sync",
        json={"target_month": "2026-12"},
        headers=h_analyst,
    )
    assert r_sync.status_code == 201
    ver = r_sync.json()["version"]
    assert ver["upstream_job_id"] == "bc_20261225110253_44763b"
    assert "bc_" not in ver["title"]
    assert ver["title"].startswith("2026-12 自动采集（")
    assert "12.01~12.01" in ver["title"]


def test_snapshot_download_zip_all_selected_invalid_and_scope_guard(tmp_path: Path) -> None:
    """验证快照原件全量打包 ZIP、勾选多表打包、无效键 400、extra='forbid' 422 及受限运营负责人 403 拦截。"""
    from urllib.parse import unquote

    files_map = _build_synthetic_four_way_files()
    transport = _make_mock_weboperon_transport(files_map, job_id="bc_zip_dl_001")
    client, tokens = _setup_app(tmp_path, transport)
    h_admin = {"Authorization": f"Bearer {tokens['admin']}"}
    h_analyst = {"Authorization": f"Bearer {tokens['analyst']}"}
    h_viewer = {"Authorization": f"Bearer {tokens['viewer']}"}

    # 同步 5 份标准报表入库
    assert (
        client.put(
            "/api/v1/upstream/connections",
            json={
                "name": "wo-zip",
                "base_url": "http://10.0.2.103",
                "tenant_id": "tenant_a",
                "username": "sync_bot",
                "password": "SuperSecret#2026",
            },
            headers=h_admin,
        ).status_code
        == 200
    )
    r_sync = client.post("/api/v1/snapshots/sync", json={"target_month": "2026-12"}, headers=h_analyst)
    assert r_sync.status_code == 201
    ver_id = r_sync.json()["version"]["version_id"]

    # 1. 全量打包下载（不传 report_keys / 空数组），全区权限 VIEWER 放行
    r_all = client.post(f"/api/v1/snapshots/{ver_id}/download-zip", json={}, headers=h_viewer)
    assert r_all.status_code == 200
    assert r_all.headers["content-type"].startswith("application/zip")
    disp_all = unquote(r_all.headers["content-disposition"])
    assert f"零售原件_2026-12_全量{len(files_map)}表.zip" in disp_all
    with zipfile.ZipFile(io.BytesIO(r_all.content), "r") as zf:
        names_all = zf.namelist()
        assert len(names_all) == len(files_map)
        assert "2106-商品及会员自由查询.xlsx" in names_all
        assert "4406-礼品核销-门店.xlsx" in names_all

    # 2. 多选打包下载（含不存在的 key 自动忽略）
    r_sel = client.post(
        f"/api/v1/snapshots/{ver_id}/download-zip",
        json={"report_keys": ["bi_2106_current", "bi_4406_current", "nonexistent_key"]},
        headers=h_analyst,
    )
    assert r_sel.status_code == 200
    disp_sel = unquote(r_sel.headers["content-disposition"])
    assert "零售原件_2026-12_已选2表.zip" in disp_sel
    with zipfile.ZipFile(io.BytesIO(r_sel.content), "r") as zf:
        names_sel = zf.namelist()
        assert names_sel == ["2106-商品及会员自由查询.xlsx", "4406-礼品核销-门店.xlsx"]

    # 3. 所选键全不存在 -> 返回 400
    r_empty = client.post(
        f"/api/v1/snapshots/{ver_id}/download-zip",
        json={"report_keys": ["does_not_exist_1", "does_not_exist_2"]},
        headers=h_analyst,
    )
    assert r_empty.status_code == 400

    # 4. 非法额外字段 -> extra="forbid" 返回 422；不存在的版本 -> 404
    assert (
        client.post(
            f"/api/v1/snapshots/{ver_id}/download-zip",
            json={"report_keys": [], "unexpected_field": True},
            headers=h_analyst,
        ).status_code
        == 422
    )
    assert client.post("/api/v1/snapshots/ver_missing_999/download-zip", json={}, headers=h_analyst).status_code == 404

    # 5. 受限运营负责人账号（scope_supervisors 非空，按 R10.4 规范限定为 VIEWER 角色）严禁下载全区原始报表 ZIP -> 403 中文提示
    r_create_sup = client.post(
        "/api/v1/admin/users",
        headers=h_admin,
        json={
            "username": "sup_wang_zip",
            "display_name": "王宇",
            "password": "SupUser#2026",
            "role": "VIEWER",
            "scope_supervisors": ["王宇"],
            "is_active": True,
        },
    )
    assert r_create_sup.status_code == 201
    sup_tok = client.post(
        "/api/v1/auth/login",
        json={"username": "sup_wang_zip", "password": "SupUser#2026"},
    ).json()["access_token"]
    h_sup = {"Authorization": f"Bearer {sup_tok}"}
    r_forbidden = client.post(f"/api/v1/snapshots/{ver_id}/download-zip", json={}, headers=h_sup)
    assert r_forbidden.status_code == 403
    assert "运营负责人" in r_forbidden.json()["detail"]

    # 6. 验证审计日志记录了 SNAPSHOT_ZIP_DOWNLOADED
    logs = client.get("/api/v1/audit/logs?limit=20", headers=h_admin).json()["logs"]
    zip_logs = [item for item in logs if item["action"] == "SNAPSHOT_ZIP_DOWNLOADED"]
    assert len(zip_logs) >= 2
