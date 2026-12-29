# -*- coding: utf-8 -*-
"""R04/R08.1 · RetailInsight-Agent ASGI 启动入口（自动加载根目录 .env，uvicorn backend.main:app）。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import MutableMapping

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app import create_backend_app, pg_startup_advisory_lock
from core.db_engine import create_db_engine
from core.db_models import UserORM
from core.settings import AppSettings

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv_file(
    env_path: Path | None = None,
    *,
    target_env: MutableMapping[str, str] | None = None,
) -> int:
    """加载项目根目录 .env 文件：仅补全未设置的环境变量，绝不覆盖显式传入的进程环境变量。"""
    path = env_path if env_path is not None else (_PROJECT_ROOT / ".env")
    if not path.is_file():
        return 0
    dest: MutableMapping[str, str] = target_env if target_env is not None else os.environ
    loaded_count = 0
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key not in dest:
            dest[key] = val
            loaded_count += 1
    return loaded_count


def _bootstrap_initial_admin_if_empty(app) -> None:
    """当用户表为空时初始化首个管理员账号；生产模式必须显式提供 BOOTSTRAP_ADMIN_PASSWORD。"""
    settings: AppSettings = app.state.settings
    with Session(app.state.engine) as session:
        user_count = int(session.execute(select(func.count()).select_from(UserORM)).scalar_one() or 0)
    if user_count > 0:
        return

    username = os.environ.get("BOOTSTRAP_ADMIN_USERNAME", "admin").strip() or "admin"
    display_name = os.environ.get("BOOTSTRAP_ADMIN_DISPLAY_NAME", "系统管理员").strip() or "系统管理员"
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "").strip()
    if not password:
        if settings.model_env.lower() == "prod":
            return
        password = "Admin#2026"
    app.state.auth_service.ensure_user(
        username=username,
        display_name=display_name,
        password=password,
        role="ADMIN",
    )


def build_runtime_app():
    load_dotenv_file()
    os.environ.setdefault("AUTO_SYNC_BACKGROUND_ENABLED", "true")
    cfg = AppSettings.from_env()
    db_engine = create_db_engine(settings=cfg)
    with pg_startup_advisory_lock(db_engine):
        app = create_backend_app(settings=cfg, engine=db_engine)
        _bootstrap_initial_admin_if_empty(app)
    return app


app = build_runtime_app()
