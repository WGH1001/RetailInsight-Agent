# -*- coding: utf-8 -*-
"""R02 · 24 份真机权威数据端到端快照入库验真（Mock WebOperon 跨机拉取 + 手动 ZIP 上传双路径）。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app import create_backend_app
from core.crypto import generate_master_key
from core.settings import AppSettings

DEFAULT_LIVE_DIR = Path(r"E:\agent\5.数据分析\零售经营数据采集_2026-12_QY1201_20261224114904_2a0238")


def _resolve_live_dir() -> Path:
    env_val = os.environ.get("RETAILINSIGHT_LIVE_BATCH_DIR", "").strip()
    return Path(env_val) if env_val else DEFAULT_LIVE_DIR


LIVE_DIR = _resolve_live_dir()
pytestmark = pytest.mark.skipif(
    not (LIVE_DIR.is_dir() and (LIVE_DIR / "manifest.json").is_file()),
    reason=f"External live 24-report batch dir not present: {LIVE_DIR}",
)


def _build_live_archive_and_transport() -> tuple[bytes, dict, httpx.MockTransport]:
    manifest = json.loads((LIVE_DIR / "manifest.json").read_text(encoding="utf-8"))
    job_id = str(manifest["job_id"])
    reports = manifest["reports"]

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for item in reports:
            fname = item["filename"]
            zf.write(LIVE_DIR / fname, arcname=fname)
    zip_bytes = zbuf.getvalue()

    by_key = {item["report_key"]: LIVE_DIR / item["filename"] for item in reports}

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "live-mock-jwt", "token_type": "bearer"})
        if request.headers.get("Authorization") != "Bearer live-mock-jwt":
            return httpx.Response(401, json={"detail": "unauthorized"})
        if path == "/api/v1/bulk-collect/latest":
            return httpx.Response(200, json={"job_id": job_id, "target_month": manifest["target_month"], "area_code": "QY1201"})
        if path == f"/api/v1/bulk-collect/jobs/{job_id}/manifest":
            return httpx.Response(200, json=manifest)
        if path == f"/api/v1/bulk-collect/jobs/{job_id}/archive.zip":
            return httpx.Response(200, content=zip_bytes, headers={"content-type": "application/zip"})
        if path.startswith(f"/api/v1/bulk-collect/jobs/{job_id}/files/"):
            rk = path.rsplit("/", 1)[-1]
            if rk in by_key:
                return httpx.Response(200, content=by_key[rk].read_bytes())
        return httpx.Response(404, json={"detail": f"not found {path}"})

    return zip_bytes, manifest, httpx.MockTransport(_handler)


def test_live_24_reports_weboperon_sync_and_manual_zip_snapshot(tmp_path: Path) -> None:
    zip_bytes, manifest, transport = _build_live_archive_and_transport()
    settings = AppSettings(
        sqlite_db_path=str(tmp_path / "live_r02.db"),
        snapshots_dir=str(tmp_path / "snapshots"),
        pii_hash_salt="r02-live-verify-salt",
    )
    app = create_backend_app(
        settings=settings,
        master_key=generate_master_key(),
        jwt_secret="r02-live-jwt-secret-key-at-least-32-bytes!",
        transport_factory=lambda _u: transport,
    )
    app.state.auth_service.ensure_user(username="admin", display_name="管理员", password="AdminPass#2026", role="ADMIN")
    client = TestClient(app)
    token = client.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass#2026"}).json()["access_token"]
    hdr = {"Authorization": f"Bearer {token}"}

    # 1. 配置上游连接并执行跨机拉取（全部 24 份真机文件 + SHA-256 逐一校验 + 四方精确勾稽）
    client.put(
        "/api/v1/upstream/connections",
        json={
            "name": "live-weboperon",
            "base_url": "http://weboperon.local:8080",
            "tenant_id": "tenant_a",
            "username": "op1",
            "password": "LiveMockPassword#2026",
        },
        headers=hdr,
    )
    r_sync = client.post("/api/v1/snapshots/sync", json={"target_month": "2026-12"}, headers=hdr)
    assert r_sync.status_code == 201
    ver_sync = r_sync.json()["version"]
    assert ver_sync["file_count"] == 24
    assert ver_sync["parsed_ok_count"] == 24
    assert ver_sync["parsed_failed_count"] == 0
    assert ver_sync["period_start"] == "2026-12-01"
    assert ver_sync["period_end"] == "2026-12-23"
    assert ver_sync["reconciliation"]["all_passed"] is True
    assert ver_sync["reconciliation"]["four_way_sales_wan"]["sources"]["bi_2106_current"] == "1757.377213"
    assert ver_sync["reconciliation"]["missing_report_keys"] == []

    # 2. 相同批次再次同步命中幂等去重
    r_dup = client.post("/api/v1/snapshots/sync", json={"target_month": "2026-12"}, headers=hdr)
    assert r_dup.status_code == 201
    assert r_dup.json()["idempotent_reused"] is True
    assert r_dup.json()["version"]["version_id"] == ver_sync["version_id"]

    # 3. 手动 ZIP 上传同一 24 份真机包也能完整解析并 24/24 精确勾稽
    r_zip = client.post(
        "/api/v1/snapshots/upload-zip",
        files={"file": ("live_24_reports.zip", zip_bytes, "application/zip")},
        data={"target_month": "2026-12", "title": "24表真机ZIP验证", "activate": "false"},
        headers=hdr,
    )
    assert r_zip.status_code == 201
    ver_zip = r_zip.json()["version"]
    assert ver_zip["file_count"] == 24
    assert ver_zip["parsed_ok_count"] == 24
    assert ver_zip["reconciliation"]["all_passed"] is True
    assert ver_zip["is_active"] is False
    assert ver_zip["upstream_job_id"] == manifest["job_id"]
