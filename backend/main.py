# -*- coding: utf-8 -*-
"""R04 · RetailInsight-Agent ASGI 启动入口（uvicorn backend.main:app）。"""
from __future__ import annotations

import os

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app import create_backend_app
from core.db_models import UserORM
from core.settings import AppSettings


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
    app = create_backend_app()
    _bootstrap_initial_admin_if_empty(app)
    return app


app = build_runtime_app()
