# -*- coding: utf-8 -*-
"""R02 · 跨机对接 WebOperon V1.1.0（W35.8 24 表）确定性 HTTP 拉数客户端。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import io
import json
from pathlib import Path
from typing import Any
import zipfile

import httpx

from core.excel_reader import compute_file_sha256


class WebOperonClientError(RuntimeError):
    """WebOperon 上游通信或响应错误。"""


class WebOperonAuthError(WebOperonClientError):
    """WebOperon 认证失败（401/403）。"""


class IntegrityMismatchError(WebOperonClientError):
    """拉取文件 SHA-256 校验失败或存在越界路径。"""


@dataclass(frozen=True)
class PulledBatchResult:
    job_id: str
    target_month: str
    area_code: str
    manifest: dict[str, Any]
    downloaded_files: dict[str, Path]  # report_key -> local path
    fallback_keys: tuple[str, ...]
    skipped_keys: tuple[str, ...]


def _safe_filename(raw_name: str) -> str:
    clean = (raw_name or "").replace("\\", "/").split("/")[-1].strip()
    if not clean or clean in (".", "..") or "/" in clean or "\\" in clean or "\x00" in clean:
        raise IntegrityMismatchError(f"Unsafe report filename from upstream: {raw_name!r}")
    return clean


def _ensure_within_dir(root: Path, target: Path) -> Path:
    resolved_root = root.resolve()
    resolved_target = target.resolve()
    if resolved_target != resolved_root and resolved_root not in resolved_target.parents:
        raise IntegrityMismatchError(f"Path traversal blocked: {target}")
    return resolved_target


class WebOperonClient:
    """对接 WebOperon-Agent V1.1.0 批量直采 REST API 的确定性同步客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        tenant_id: str = "tenant_a",
        username: str = "",
        password: str = "",
        api_key: str | None = None,
        bearer_token: str | None = None,
        timeout_sec: float = 60.0,
        max_zip_uncompressed_bytes: int = 256 * 1024 * 1024,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.tenant_id = tenant_id
        self.username = username
        self._password = password
        self._api_key = (api_key or "").strip()
        self._token = (bearer_token or "").strip()
        self.timeout_sec = timeout_sec
        self.max_zip_uncompressed_bytes = max_zip_uncompressed_bytes
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout_sec,
            transport=transport,
            follow_redirects=False,
        )

    @property
    def auth_mode(self) -> str:
        """当前生效的鉴权方式：配置只读 api_key 时优先走 X-API-Key，否则走 JWT。"""
        return "api_key" if self._api_key else "jwt"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "WebOperonClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _auth_headers(self) -> dict[str, str]:
        if self._api_key:
            return {"X-API-Key": self._api_key}
        if not self._token:
            self.login()
        return {"Authorization": f"Bearer {self._token}"}

    def login(self) -> str:
        """调用 WebOperon POST /api/v1/auth/login 获取 Bearer JWT。"""
        if not self.username or not self._password:
            raise WebOperonAuthError("WebOperon username and password are required for login")
        payload = {
            "tenant_id": self.tenant_id,
            "username": self.username,
            "password": self._password,
        }
        try:
            resp = self._client.post("/api/v1/auth/login", json=payload)
        except httpx.HTTPError as exc:
            raise WebOperonClientError(f"WebOperon login network error: {exc}") from exc
        if resp.status_code in (401, 403):
            raise WebOperonAuthError(f"WebOperon authentication failed (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise WebOperonClientError(f"WebOperon login failed (HTTP {resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        token = str(data.get("access_token") or "").strip()
        if not token:
            raise WebOperonAuthError("WebOperon login response missing access_token")
        self._token = token
        return token

    def _request_with_reauth(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        headers = dict(kwargs.pop("headers", None) or {})
        headers.update(self._auth_headers())
        try:
            resp = self._client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise WebOperonClientError(f"WebOperon request error ({method} {url}): {exc}") from exc
        if self._api_key:
            if resp.status_code in (401, 403):
                raise WebOperonAuthError(
                    f"WebOperon X-API-Key authentication failed ({method} {url}, HTTP {resp.status_code})"
                )
            if resp.status_code >= 400:
                raise WebOperonClientError(f"WebOperon HTTP {resp.status_code} on {url}: {resp.text[:200]}")
            return resp
        if resp.status_code == 401 and self.username and self._password:
            self.login()
            headers["Authorization"] = f"Bearer {self._token}"
            try:
                resp = self._client.request(method, url, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                raise WebOperonClientError(f"WebOperon retry error ({method} {url}): {exc}") from exc
        if resp.status_code in (401, 403):
            raise WebOperonAuthError(f"WebOperon unauthorized ({method} {url}, HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise WebOperonClientError(f"WebOperon HTTP {resp.status_code} on {url}: {resp.text[:200]}")
        return resp

    def get_latest_job(
        self,
        *,
        target_month: str | None = None,
        area_code: str | None = None,
        complete_only: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"complete_only": "true" if complete_only else "false"}
        if target_month:
            params["target_month"] = target_month
        if area_code:
            params["area_code"] = area_code
        resp = self._request_with_reauth("GET", "/api/v1/bulk-collect/latest", params=params)
        return dict(resp.json())

    def list_jobs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        resp = self._request_with_reauth("GET", "/api/v1/bulk-collect/jobs", params={"limit": limit})
        data = resp.json()
        jobs = data.get("jobs") if isinstance(data, dict) else data
        return list(jobs or [])

    def get_job(self, job_id: str) -> dict[str, Any]:
        resp = self._request_with_reauth("GET", f"/api/v1/bulk-collect/jobs/{job_id}")
        return dict(resp.json())

    def get_manifest(self, job_id: str) -> dict[str, Any]:
        resp = self._request_with_reauth("GET", f"/api/v1/bulk-collect/jobs/{job_id}/manifest")
        return dict(resp.json())

    def download_archive_zip(self, job_id: str) -> bytes:
        resp = self._request_with_reauth("GET", f"/api/v1/bulk-collect/jobs/{job_id}/archive.zip")
        return resp.content

    def download_report_file(self, job_id: str, report_key: str) -> bytes:
        resp = self._request_with_reauth("GET", f"/api/v1/bulk-collect/jobs/{job_id}/files/{report_key}")
        return resp.content

    def pull_batch_to_dir(
        self,
        dest_dir: Path,
        *,
        job_id: str | None = None,
        target_month: str | None = None,
        area_code: str | None = None,
        complete_only: bool = True,
    ) -> PulledBatchResult:
        """拉取批次 ZIP 并逐文件核验 SHA-256；若缺失或校验失败自动降级单文件补拉，仍失败则拒收。"""
        if not job_id:
            latest = self.get_latest_job(
                target_month=target_month,
                area_code=area_code,
                complete_only=complete_only,
            )
            job_id = str(latest.get("job_id") or "").strip()
            if not job_id:
                raise WebOperonClientError("Upstream latest job response missing job_id")

        manifest = self.get_manifest(job_id)
        reports = manifest.get("reports") or manifest.get("files") or []
        if not isinstance(reports, list) or not reports:
            raise WebOperonClientError(f"Upstream manifest for {job_id} has no reports")

        dest_dir.mkdir(parents=True, exist_ok=True)
        extracted_by_name: dict[str, bytes] = {}
        try:
            archive_bytes = self.download_archive_zip(job_id)
            extracted_by_name = self._safe_read_zip_bytes(archive_bytes)
        except WebOperonClientError:
            # 允许 archive.zip 不可用时全量降级单文件拉取
            extracted_by_name = {}

        downloaded: dict[str, Path] = {}
        fallback_keys: list[str] = []
        skipped_keys: list[str] = []

        for item in reports:
            key = str(item.get("report_key") or "").strip()
            if not key:
                continue
            if item.get("status") != "success" or not item.get("filename"):
                skipped_keys.append(key)
                continue
            filename = _safe_filename(str(item["filename"]))
            expected_sha = str(item.get("sha256") or "").strip().lower()
            out_path = _ensure_within_dir(dest_dir, dest_dir / filename)

            raw_bytes = extracted_by_name.get(filename)
            used_fallback = False
            if raw_bytes is not None and expected_sha:
                out_path.write_bytes(raw_bytes)
                if compute_file_sha256(out_path) != expected_sha:
                    raw_bytes = None  # 尝试单文件降级补拉
            elif raw_bytes is not None:
                out_path.write_bytes(raw_bytes)

            if raw_bytes is None:
                used_fallback = True
                fb_bytes = self.download_report_file(job_id, key)
                out_path.write_bytes(fb_bytes)
                fallback_keys.append(key)

            actual_sha = compute_file_sha256(out_path)
            if expected_sha and actual_sha != expected_sha:
                out_path.unlink(missing_ok=True)
                raise IntegrityMismatchError(
                    f"SHA-256 mismatch for {key} ({filename}): expected={expected_sha}, actual={actual_sha}"
                )
            downloaded[key] = out_path

        manifest_copy = dict(manifest)
        manifest_copy["pulled_at_utc"] = datetime.now(timezone.utc).isoformat()
        manifest_path = _ensure_within_dir(dest_dir, dest_dir / "manifest.json")
        manifest_path.write_text(json.dumps(manifest_copy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        return PulledBatchResult(
            job_id=job_id,
            target_month=str(manifest.get("target_month") or target_month or ""),
            area_code=str(manifest.get("area_code") or area_code or ""),
            manifest=manifest_copy,
            downloaded_files=downloaded,
            fallback_keys=tuple(fallback_keys),
            skipped_keys=tuple(skipped_keys),
        )

    def _safe_read_zip_bytes(self, archive_bytes: bytes) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        total_uncompressed = 0
        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    if ".." in info.filename or info.filename.startswith(("/", "\\")):
                        raise IntegrityMismatchError(f"Unsafe path in upstream archive.zip: {info.filename!r}")
                    total_uncompressed += int(info.file_size or 0)
                    if total_uncompressed > self.max_zip_uncompressed_bytes:
                        raise IntegrityMismatchError("Upstream archive.zip exceeds uncompressed size safety limit")
                    name = _safe_filename(info.filename)
                    out[name] = zf.read(info.filename)
        except zipfile.BadZipFile as exc:
            raise WebOperonClientError("Upstream archive.zip is corrupted") from exc
        return out
