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
import secrets
from typing import Literal

from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.db_models import UserORM
from core.settings import AppSettings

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
            session.add(row)
            session.commit()
            session.refresh(row)
            return self._orm_to_user(row)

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
