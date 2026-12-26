# -*- coding: utf-8 -*-
"""R10 · 幂等初始化或重置系统管理员账号脚本（供 install.sh 与运维命令行调用）。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.auth import AuthService, hash_password  # noqa: E402
from core.db_engine import create_db_engine  # noqa: E402
from core.db_models import UserORM, init_database  # noqa: E402
from core.settings import AppSettings  # noqa: E402


def _load_dotenv_if_present() -> None:
    env_path = _REPO_ROOT / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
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
        if key not in os.environ:
            os.environ[key] = val


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="幂等初始化或重置 RetailInsight-Agent 管理员账号")
    parser.add_argument("--username", default="", help="管理员用户名（默认取 BOOTSTRAP_ADMIN_USERNAME 或 admin）")
    parser.add_argument("--display-name", default="", help="管理员显示名（默认取 BOOTSTRAP_ADMIN_DISPLAY_NAME 或 系统管理员）")
    parser.add_argument("--password", default="", help="管理员密码（默认取 BOOTSTRAP_ADMIN_PASSWORD）")
    parser.add_argument("--reset", action="store_true", help="若账号已存在，强制按指定密码重置口令并启用")
    args = parser.parse_args(argv)

    _load_dotenv_if_present()
    cfg = AppSettings.from_env()
    username = (args.username or os.environ.get("BOOTSTRAP_ADMIN_USERNAME", "admin")).strip() or "admin"
    display_name = (args.display_name or os.environ.get("BOOTSTRAP_ADMIN_DISPLAY_NAME", "系统管理员")).strip() or "系统管理员"
    password = (args.password or os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")).strip()

    if len(password) < 8:
        print("[ERROR] BOOTSTRAP_ADMIN_PASSWORD 缺失或少于 8 位，拒绝初始化弱口令管理员。", file=sys.stderr)
        return 1

    engine = create_db_engine(settings=cfg)
    try:
        init_database(engine)
        auth = AuthService(engine=engine, settings=cfg)
        with Session(engine) as session:
            existing = session.execute(select(UserORM).where(UserORM.username == username)).scalar_one_or_none()
            if existing is None:
                auth.ensure_user(
                    username=username,
                    display_name=display_name,
                    password=password,
                    role="ADMIN",
                )
                print(f"created {username} (ADMIN)")
                return 0
            if args.reset:
                pwd_hash, pwd_salt = hash_password(password)
                existing.password_hash = pwd_hash
                existing.password_salt = pwd_salt
                existing.role = "ADMIN"
                existing.is_active = True
                existing.display_name = display_name
                session.commit()
                print(f"reset {username} (ADMIN)")
                return 0
            print(f"exists {username} (role={existing.role})")
            return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
