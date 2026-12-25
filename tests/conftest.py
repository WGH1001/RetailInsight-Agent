# -*- coding: utf-8 -*-
"""R08 · Pytest 会话级 24 表真机只读缓存夹具（显著提速全量回归，单测拷贝至各自 tmp_path 零污染）。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
from typing import Any, Iterator
import zipfile

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.db_engine import create_db_engine
from core.db_models import DatasetFileORM, DatasetVersionORM, init_database
from core.etl_pipeline import MaterializeResult, RetailEtlPipeline
from core.excel_reader import compute_file_sha256
from core.parsers import ParsedReportResult, parse_manifest_batch, parse_report_file, verify_batch_reconciliation
from core.settings import AppSettings
from core.time_utils import now_cn

DEFAULT_LIVE_BATCH_DIR = Path(r"E:\agent\5.数据分析\零售经营数据采集_2026-12_QY1201_20261224114904_2a0238")
SESSION_LIVE_VERSION_ID = "ver_live_2a0238"
SESSION_LIVE_PII_SALT = "retailinsight-session-live-verify-salt"


def resolve_live_batch_dir() -> Path:
    env_val = os.environ.get("RETAILINSIGHT_LIVE_BATCH_DIR", "").strip()
    return Path(env_val) if env_val else DEFAULT_LIVE_BATCH_DIR


@pytest.fixture(scope="session")
def live_24_dir() -> Path:
    batch_dir = resolve_live_batch_dir()
    if not (batch_dir.is_dir() and (batch_dir / "manifest.json").is_file()):
        pytest.skip(f"External live 24-report batch dir not present: {batch_dir}")
    return batch_dir


@pytest.fixture(scope="session")
def live_24_manifest(live_24_dir: Path) -> dict[str, Any]:
    return json.loads((live_24_dir / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def live_24_parsed(live_24_dir: Path) -> dict[str, ParsedReportResult]:
    """整场 pytest 会话仅解析一次 54 MB 真机 24 表（只读外部路径，绝不入仓）。"""
    return parse_manifest_batch(
        live_24_dir,
        pii_salt=SESSION_LIVE_PII_SALT,
        target_region="东北区域",
        area_code="QY1201",
    )


@pytest.fixture(scope="session")
def live_24_zip_bytes(live_24_dir: Path, live_24_manifest: dict[str, Any]) -> bytes:
    """整场 pytest 会话仅打包一次无压缩 ZIP（ZIP_STORED），避免重复压缩耗时。"""
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("manifest.json", json.dumps(live_24_manifest, ensure_ascii=False))
        for item in live_24_manifest.get("reports", []):
            fname = item.get("filename")
            if fname and (live_24_dir / fname).is_file():
                zf.write(live_24_dir / fname, arcname=fname)
    return zbuf.getvalue()


@pytest.fixture(scope="session")
def live_24_template_db(
    tmp_path_factory: pytest.TempPathFactory,
    live_24_dir: Path,
    live_24_manifest: dict[str, Any],
    live_24_parsed: dict[str, ParsedReportResult],
) -> dict[str, Any]:
    """整场 pytest 会话仅物化一次真机 24 表至只读模板 SQLite，各用例毫秒级拷贝独立运行。"""
    tpl_dir = tmp_path_factory.mktemp("live24_template")
    db_path = tpl_dir / "live24_template.db"
    cfg = AppSettings(
        sqlite_db_path=str(db_path),
        snapshots_dir=str(tpl_dir / "snaps"),
        pii_hash_salt=SESSION_LIVE_PII_SALT,
    )
    engine = create_db_engine(settings=cfg)
    init_database(engine)

    recon = verify_batch_reconciliation(live_24_parsed)
    ver_id = SESSION_LIVE_VERSION_ID
    job_id = str(live_24_manifest.get("job_id") or "bc_20261224114904_2a0238")
    target_month = str(live_24_manifest.get("target_month") or "2026-12")
    created_at = now_cn()

    with Session(engine) as session:
        session.add(
            DatasetVersionORM(
                version_id=ver_id,
                title="2026-12 东北区域24表真机验收",
                source_type="weboperon",
                upstream_job_id=job_id,
                target_month=target_month,
                period_start="2026-12-01",
                period_end="2026-12-23",
                area_code="QY1201",
                status="ready",
                is_active=True,
                created_by="system",
                created_at=created_at,
                snapshot_dir=str(live_24_dir),
                reconciliation_json=json.dumps(recon, ensure_ascii=False),
            )
        )
        for rk, res in live_24_parsed.items():
            fpath = live_24_dir / res.filename
            size_bytes = fpath.stat().st_size if fpath.is_file() else 0
            session.add(
                DatasetFileORM(
                    version_id=ver_id,
                    report_key=rk,
                    filename=res.filename,
                    sha256=res.sha256,
                    size_bytes=size_bytes,
                    row_count=res.row_count,
                    parse_status="ok",
                    warnings_json=json.dumps(list(res.warnings), ensure_ascii=False),
                )
            )
        session.commit()

    etl = RetailEtlPipeline(engine=engine, settings=cfg)
    mat: MaterializeResult = etl.materialize_version(ver_id, parsed_reports=live_24_parsed, force=True)
    engine.dispose()

    return {
        "db_path": db_path,
        "version_id": ver_id,
        "recon": recon,
        "mat": mat,
        "live_dir": live_24_dir,
    }


@pytest.fixture(scope="function")
def live_24_sha256_parse_cache(
    monkeypatch: pytest.MonkeyPatch,
    live_24_parsed: dict[str, ParsedReportResult],
) -> None:
    """对落盘文件计算真实 SHA-256 后，仅在字节哈希与会话级 live_24_parsed 100% 一致时复用解析结果。"""
    import core.snapshot_service as snap_mod

    def _cached_parse(
        report_key: str,
        file_path: Path | str,
        *,
        pii_salt: str = "",
        target_region: str = "东北区域",
        area_code: str = "QY1201",
    ) -> ParsedReportResult:
        cached = live_24_parsed.get(report_key)
        if cached is not None and target_region == "东北区域" and area_code == "QY1201":
            actual_sha = compute_file_sha256(file_path)
            if actual_sha == cached.sha256:
                return cached
        return parse_report_file(
            report_key,
            file_path,
            pii_salt=pii_salt,
            target_region=target_region,
            area_code=area_code,
        )

    monkeypatch.setattr(snap_mod, "parse_report_file", _cached_parse)


@pytest.fixture(scope="function")
def live_24_db_copy(
    tmp_path: Path,
    live_24_template_db: dict[str, Any],
) -> Iterator[tuple[AppSettings, Engine, str, dict[str, Any]]]:
    """为单个测试用例拷贝独立 SQLite 副本，保证写操作/规则热改完全隔离互不污染。"""
    db_copy = tmp_path / "live24_case.db"
    shutil.copy2(live_24_template_db["db_path"], db_copy)
    cfg = AppSettings(
        sqlite_db_path=str(db_copy),
        snapshots_dir=str(tmp_path / "snapshots"),
        pii_hash_salt=SESSION_LIVE_PII_SALT,
        model_env="demo",
    )
    engine = create_db_engine(settings=cfg)
    try:
        yield cfg, engine, live_24_template_db["version_id"], live_24_template_db
    finally:
        engine.dispose()
