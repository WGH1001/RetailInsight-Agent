# -*- coding: utf-8 -*-
"""R10 · PostgreSQL 16 回归夹具。

约定：
1. 读取环境变量 RETAILINSIGHT_PG_TEST_URL（兼容 TEST_PG_DATABASE_URL）；
2. 仅允许连接库名以 _test 结尾的专用测试库（如 retailinsight_test），防误删业务库；
3. 当本机 PG16 测试库未就绪时，清晰 skip 并打印一键启动测试库命令；就绪时全量运行。
"""
from __future__ import annotations

import os
from typing import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from core.db_engine import PG_SCHEMAS, normalize_database_url

_PG_STARTUP_HINT = (
    "本机 PostgreSQL 16 测试库未就绪，已跳过 tests_pg。\n"
    "启动独立 PG16 测试库并运行回归的参考命令：\n"
    "  docker run -d --name retailinsight-pg16-test -p 127.0.0.1:15435:5432 "
    "-e POSTGRES_USER=retailinsight -e POSTGRES_PASSWORD=retailinsight_test_pw "
    "-e POSTGRES_DB=retailinsight_test postgres:16.8-alpine\n"
    "  $env:RETAILINSIGHT_PG_TEST_URL='postgresql+psycopg://retailinsight:retailinsight_test_pw@127.0.0.1:15435/retailinsight_test'\n"
    "  pytest tests_pg/ -v --tb=short"
)


def _resolve_pg_test_url() -> str:
    raw = (
        os.environ.get("RETAILINSIGHT_PG_TEST_URL", "").strip()
        or os.environ.get("TEST_PG_DATABASE_URL", "").strip()
    )
    if not raw:
        pytest.skip(f"未设置 RETAILINSIGHT_PG_TEST_URL。\n{_PG_STARTUP_HINT}")

    url = normalize_database_url(raw)
    db_name = make_url(url).database or ""
    if not db_name.endswith("_test"):
        pytest.fail(
            f"安全拦截：tests_pg 仅允许连接以 _test 结尾的专用测试库（当前 database={db_name!r}），"
            "拒绝在生产或开发主库上执行清空重建。"
        )

    probe = create_engine(url, future=True, pool_pre_ping=True)
    try:
        with probe.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"PostgreSQL 16 测试库不可连通（{exc}）。\n{_PG_STARTUP_HINT}")
    finally:
        probe.dispose()
    return url


def _drop_retail_schemas(engine: Engine) -> None:
    with engine.begin() as conn:
        for schema in PG_SCHEMAS:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


@pytest.fixture(scope="session")
def _pg_session_engine() -> Iterator[Engine]:
    url = _resolve_pg_test_url()
    engine = create_engine(url, future=True, pool_pre_ping=True)
    try:
        yield engine
    finally:
        try:
            _drop_retail_schemas(engine)
        finally:
            engine.dispose()


@pytest.fixture(scope="session")
def _pg_session_url(_pg_session_engine: Engine) -> str:
    return _pg_session_engine.url.render_as_string(hide_password=False)


@pytest.fixture()
def pg_test_url(_pg_session_engine: Engine, _pg_session_url: str) -> Iterator[str]:
    """每个用例运行前清空 retail schema，确保 100% 用例隔离与可重入。"""
    _drop_retail_schemas(_pg_session_engine)
    yield _pg_session_url
