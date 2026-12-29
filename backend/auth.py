# -*- coding: utf-8 -*-
"""R02 · 用户认证（scrypt + HS256 JWT）与三角色 RBAC 权限矩阵。"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
from typing import Any, Literal, Sequence

from fastapi import HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.db_models import AuditLogORM, UserORM
from core.settings import AppSettings
from core.time_utils import format_cn_iso

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")

RoleKind = Literal["ADMIN", "ANALYST", "VIEWER"]

PERM_UPSTREAM_MANAGE = "upstream:manage"
PERM_SNAPSHOT_WRITE = "snapshot:write"
PERM_SNAPSHOT_READ = "snapshot:read"
PERM_AUDIT_READ = "audit:read"
PERM_USER_MANAGE = "user:manage"

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "ADMIN": frozenset(
        {
            PERM_UPSTREAM_MANAGE,
            PERM_SNAPSHOT_WRITE,
            PERM_SNAPSHOT_READ,
            PERM_AUDIT_READ,
            PERM_USER_MANAGE,
        }
    ),
    "ANALYST": frozenset({PERM_SNAPSHOT_WRITE, PERM_SNAPSHOT_READ, PERM_AUDIT_READ}),
    "VIEWER": frozenset({PERM_SNAPSHOT_READ}),
}


class AuthError(PermissionError):
    """认证或鉴权失败。"""


class UserManagementError(ValueError):
    """账号与权限管理校验失败。"""


class UserConflictError(UserManagementError):
    """账号冲突（如用户名重复或尝试停用/降权最后一名活跃管理员）。"""


class UserNotFoundError(LookupError):
    """目标账号不存在。"""


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: int
    username: str
    display_name: str
    role: str
    scope_supervisors: tuple[str, ...] = ()


def hash_password(password: str, *, salt_hex: str | None = None) -> tuple[str, str]:
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    salt = salt_hex or secrets.token_hex(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=16384, r=8, p=1, dklen=32)
    return base64.urlsafe_b64encode(dk).decode("ascii"), salt


def verify_password(password: str, stored_hash: str, salt_hex: str) -> bool:
    if not password or not stored_hash or not salt_hex:
        return False
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt_hex.encode("utf-8"), n=16384, r=8, p=1, dklen=32)
    candidate = base64.urlsafe_b64encode(dk).decode("ascii")
    return hmac.compare_digest(candidate, stored_hash)


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def resolve_jwt_secret(settings: AppSettings, *, explicit_secret: str | None = None) -> bytes:
    raw = (explicit_secret if explicit_secret is not None else os.environ.get(settings.jwt_secret_key_env, "")).strip()
    if raw:
        if len(raw.encode("utf-8")) < 32:
            raise ValueError("JWT secret must be at least 32 bytes")
        return raw.encode("utf-8")
    if settings.model_env.lower() == "prod":
        raise ValueError(f"Missing required production JWT secret env var: {settings.jwt_secret_key_env}")
    return hashlib.sha256(b"retailinsight-dev-only-jwt-secret-key").digest()


class AuthService:
    def __init__(
        self,
        *,
        engine: Engine,
        settings: AppSettings,
        jwt_secret: str | None = None,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self._jwt_secret = resolve_jwt_secret(settings, explicit_secret=jwt_secret)

    def ensure_user(
        self,
        *,
        username: str,
        display_name: str,
        password: str,
        role: RoleKind = "VIEWER",
        scope_supervisors: tuple[str, ...] = (),
    ) -> AuthenticatedUser:
        clean_user = username.strip()
        with Session(self.engine) as session:
            existing = session.execute(select(UserORM).where(UserORM.username == clean_user)).scalar_one_or_none()
            if existing is not None:
                return self._orm_to_user(existing)
            pw_hash, salt = hash_password(password)
            row = UserORM(
                username=clean_user,
                display_name=display_name.strip() or clean_user,
                role=role,
                password_hash=pw_hash,
                password_salt=salt,
                scope_supervisors_json=json.dumps(list(scope_supervisors), ensure_ascii=False),
                is_active=True,
            )
            try:
                session.add(row)
                session.commit()
                session.refresh(row)
                return self._orm_to_user(row)
            except IntegrityError:
                session.rollback()
                existing_retry = session.execute(
                    select(UserORM).where(UserORM.username == clean_user)
                ).scalar_one_or_none()
                if existing_retry is not None:
                    return self._orm_to_user(existing_retry)
                raise

    def authenticate(self, username: str, password: str) -> AuthenticatedUser:
        clean_user = username.strip()
        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.username == clean_user)).scalar_one_or_none()
            if row is None or not row.is_active:
                raise AuthError("Invalid username or password")
            if not verify_password(password, row.password_hash, row.password_salt):
                raise AuthError("Invalid username or password")
            return self._orm_to_user(row)

    def issue_token(self, user: AuthenticatedUser) -> tuple[str, str]:
        now = datetime.now(timezone.utc)
        exp = now + timedelta(minutes=self.settings.jwt_expire_minutes)
        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "sub": str(user.user_id),
            "usr": user.username,
            "role": user.role,
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
        }
        signing_input = (
            f"{_b64u_encode(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
            f"{_b64u_encode(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
        )
        sig = hmac.new(self._jwt_secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        token = f"{signing_input}.{_b64u_encode(sig)}"
        return token, exp.isoformat()

    def verify_token(self, token: str) -> AuthenticatedUser:
        parts = (token or "").strip().split(".")
        if len(parts) != 3:
            raise AuthError("Malformed bearer token")
        signing_input = f"{parts[0]}.{parts[1]}"
        expected_sig = hmac.new(self._jwt_secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        try:
            actual_sig = _b64u_decode(parts[2])
        except Exception as exc:
            raise AuthError("Invalid token signature encoding") from exc
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise AuthError("Invalid token signature")
        try:
            payload = json.loads(_b64u_decode(parts[1]).decode("utf-8"))
        except Exception as exc:
            raise AuthError("Invalid token payload") from exc
        exp_ts = int(payload.get("exp") or 0)
        if exp_ts < int(datetime.now(timezone.utc).timestamp()):
            raise AuthError("Token expired")
        username = str(payload.get("usr") or "").strip()
        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.username == username)).scalar_one_or_none()
            if row is None or not row.is_active:
                raise AuthError("User disabled or not found")
            return self._orm_to_user(row)

    def _orm_to_user(self, row: UserORM) -> AuthenticatedUser:
        scopes = json.loads(row.scope_supervisors_json or "[]")
        return AuthenticatedUser(
            user_id=row.id,
            username=row.username,
            display_name=row.display_name,
            role=row.role,
            scope_supervisors=tuple(str(s) for s in scopes),
        )

    def _clean_scopes(self, scope_supervisors: Sequence[str] | None) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in scope_supervisors or ():
            clean = str(raw or "").strip()
            if clean and clean not in seen:
                out.append(clean)
                seen.add(clean)
        return out

    def _orm_to_admin_dict(self, row: UserORM) -> dict[str, Any]:
        """管理视图序列化：严禁返回 password_hash 与 password_salt，时间统一东八区。"""
        scopes = self._clean_scopes(json.loads(row.scope_supervisors_json or "[]"))
        return {
            "user_id": row.id,
            "username": row.username,
            "display_name": row.display_name,
            "role": row.role,
            "scope_supervisors": scopes,
            "is_active": bool(row.is_active),
            "created_at": format_cn_iso(row.created_at),
        }

    def list_users(self) -> list[dict[str, Any]]:
        with Session(self.engine) as session:
            rows = session.execute(select(UserORM).order_by(UserORM.id.asc())).scalars().all()
            role_rank = {"ADMIN": 0, "ANALYST": 1, "VIEWER": 2}
            rows_sorted = sorted(rows, key=lambda r: (role_rank.get(r.role, 9), r.id))
            return [self._orm_to_admin_dict(r) for r in rows_sorted]

    def create_user(
        self,
        *,
        username: str,
        display_name: str,
        password: str,
        role: RoleKind = "VIEWER",
        scope_supervisors: Sequence[str] = (),
        is_active: bool = True,
        actor_username: str = "admin",
        actor_role: str = "ADMIN",
    ) -> dict[str, Any]:
        clean_user = (username or "").strip()
        if not _USERNAME_RE.match(clean_user):
            raise UserManagementError("用户名须为 3-64 位字母、数字、下划线、点或连字符。")
        clean_name = (display_name or "").strip() or clean_user
        clean_scopes = self._clean_scopes(scope_supervisors)
        if role != "VIEWER" and clean_scopes:
            raise UserManagementError("仅「只读（VIEWER）」角色支持限定运营负责人数据范围，管理员与分析师默认为全区权限。")
        try:
            pw_hash, salt = hash_password(password)
        except ValueError as exc:
            raise UserManagementError("初始密码长度至少为 8 位。") from exc

        with Session(self.engine) as session:
            existing = session.execute(select(UserORM).where(UserORM.username == clean_user)).scalar_one_or_none()
            if existing is not None:
                raise UserConflictError(f"用户名「{clean_user}」已存在，请更换。")
            row = UserORM(
                username=clean_user,
                display_name=clean_name,
                role=role,
                password_hash=pw_hash,
                password_salt=salt,
                scope_supervisors_json=json.dumps(clean_scopes, ensure_ascii=False),
                is_active=bool(is_active),
            )
            session.add(row)
            session.flush()
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="USER_CREATED",
                    target_type="user",
                    target_id=clean_user,
                    detail_json=json.dumps(
                        {
                            "user_id": row.id,
                            "role": role,
                            "scope_supervisors": clean_scopes,
                            "is_active": bool(is_active),
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()
            session.refresh(row)
            return self._orm_to_admin_dict(row)

    def change_password(
        self,
        user_id: int,
        *,
        old_password: str,
        new_password: str,
        actor_role: str = "VIEWER",
    ) -> None:
        """全角色自助修改密码：校验原密码、新密码 >= 8 位、新旧不可相同并落 PASSWORD_CHANGED 审计日志。"""
        if not new_password or len(new_password) < 8:
            raise UserManagementError("新密码长度至少为 8 位。")
        if new_password == old_password:
            raise UserManagementError("新密码不能与原密码相同，请更换其他密码。")
        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user_id)).scalar_one_or_none()
            if row is None or not row.is_active:
                raise AuthError("当前账号不存在或已被停用。")
            if not verify_password(old_password, row.password_hash, row.password_salt):
                raise AuthError("原密码输入错误，请重新核对。")
            pw_hash, salt = hash_password(new_password)
            row.password_hash = pw_hash
            row.password_salt = salt
            session.add(
                AuditLogORM(
                    actor_username=row.username,
                    actor_role=actor_role,
                    action="PASSWORD_CHANGED",
                    target_type="user",
                    target_id=row.username,
                    detail_json=json.dumps({"user_id": row.id, "self_service": True}, ensure_ascii=False),
                )
            )
            session.commit()

    def update_user(
        self,
        user_id: int,
        *,
        display_name: str | None = None,
        role: RoleKind | None = None,
        scope_supervisors: Sequence[str] | None = None,
        is_active: bool | None = None,
        new_password: str | None = None,
        actor_username: str = "admin",
        actor_role: str = "ADMIN",
    ) -> dict[str, Any]:
        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user_id)).scalar_one_or_none()
            if row is None:
                raise UserNotFoundError(f"账号不存在（ID={user_id}）。")

            next_role = role if role is not None else row.role
            next_active = bool(is_active) if is_active is not None else bool(row.is_active)
            next_scopes = (
                self._clean_scopes(scope_supervisors)
                if scope_supervisors is not None
                else self._clean_scopes(json.loads(row.scope_supervisors_json or "[]"))
            )
            if next_role != "VIEWER" and next_scopes:
                raise UserManagementError("仅「只读（VIEWER）」角色支持限定运营负责人数据范围，请先将范围改为全部区域。")

            # 防误操作红线：禁止停用或降权系统中最后一名活跃管理员
            if row.role == "ADMIN" and row.is_active and (next_role != "ADMIN" or not next_active):
                active_admins = int(
                    session.execute(
                        select(func.count())
                        .select_from(UserORM)
                        .where(UserORM.role == "ADMIN", UserORM.is_active.is_(True))
                    ).scalar_one()
                    or 0
                )
                if active_admins <= 1:
                    raise UserConflictError("系统至少须保留一名活跃管理员，禁止停用或降权最后一名管理员。")

            if display_name is not None:
                clean_name = display_name.strip()
                if not clean_name:
                    raise UserManagementError("显示名称不能为空。")
                row.display_name = clean_name
            row.role = next_role
            row.is_active = next_active
            if scope_supervisors is not None:
                row.scope_supervisors_json = json.dumps(next_scopes, ensure_ascii=False)

            pwd_reset = False
            if new_password is not None and new_password != "":
                try:
                    pw_hash, salt = hash_password(new_password)
                except ValueError as exc:
                    raise UserManagementError("新密码长度至少为 8 位。") from exc
                row.password_hash = pw_hash
                row.password_salt = salt
                pwd_reset = True

            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="USER_UPDATED",
                    target_type="user",
                    target_id=row.username,
                    detail_json=json.dumps(
                        {
                            "user_id": row.id,
                            "role": row.role,
                            "scope_supervisors": self._clean_scopes(json.loads(row.scope_supervisors_json or "[]")),
                            "is_active": bool(row.is_active),
                            "password_reset": pwd_reset,
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()
            session.refresh(row)
            return self._orm_to_admin_dict(row)

    def change_password(
        self,
        user_id: int,
        *,
        old_password: str,
        new_password: str,
        actor_role: str = "VIEWER",
    ) -> None:
        """全角色自助修改密码：校验原密码、新密码 >= 8 位、新旧不可相同并落 PASSWORD_CHANGED 审计日志。"""
        if not new_password or len(new_password) < 8:
            raise UserManagementError("新密码长度至少为 8 位。")
        if new_password == old_password:
            raise UserManagementError("新密码不能与原密码相同，请更换其他密码。")
        with Session(self.engine) as session:
            row = session.execute(select(UserORM).where(UserORM.id == user_id)).scalar_one_or_none()
            if row is None or not row.is_active:
                raise AuthError("当前账号不存在或已被停用。")
            if not verify_password(old_password, row.password_hash, row.password_salt):
                raise AuthError("原密码输入错误，请重新核对。")
            pw_hash, salt = hash_password(new_password)
            row.password_hash = pw_hash
            row.password_salt = salt
            session.add(
                AuditLogORM(
                    actor_username=row.username,
                    actor_role=actor_role,
                    action="PASSWORD_CHANGED",
                    target_type="user",
                    target_id=row.username,
                    detail_json=json.dumps({"user_id": row.id, "self_service": True}, ensure_ascii=False),
                )
            )
            session.commit()


def assert_permission(user: AuthenticatedUser, permission: str) -> None:
    perms = ROLE_PERMISSIONS.get(user.role, frozenset())
    if permission not in perms:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: requires {permission}",
        )


def authenticate_bearer(request: Request) -> AuthenticatedUser:
    auth_header = (request.headers.get("Authorization") or "").strip()
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    token = auth_header[7:].strip()
    auth_service: AuthService = request.app.state.auth_service
    try:
        return auth_service.verify_token(token)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from None
