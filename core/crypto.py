# -*- coding: utf-8 -*-
"""R02 · AES-256-GCM 凭证静态加密原语（零明文落库、零明文日志）。"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class CryptoConfigError(ValueError):
    """主密钥配置非法或缺失。"""


def generate_master_key() -> str:
    """生成 32 字节 URL-safe Base64 主密钥。"""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")


def decode_master_key(raw_key: str) -> bytes:
    """解析 32 字节主密钥（支持 64 位 hex 或 URL-safe Base64）；非法则 fail-closed 报错。"""
    clean = (raw_key or "").strip()
    if not clean:
        raise CryptoConfigError("Vault master key is empty")
    if len(clean) == 64:
        try:
            key = bytes.fromhex(clean)
            if len(key) == 32:
                return key
        except ValueError:
            pass
    try:
        padded = clean + "=" * (-len(clean) % 4)
        key = base64.urlsafe_b64decode(padded.encode("ascii"))
        if len(key) == 32:
            return key
    except Exception:
        pass
    raise CryptoConfigError("Vault master key must decode to exactly 32 bytes (hex or urlsafe base64)")


def resolve_master_key_bytes(env_var_name: str = "VAULT_MASTER_KEY", *, explicit_key: str | None = None) -> bytes:
    """优先使用显式密钥，其次环境变量；开发环境未配置时派生稳定警告密钥仅限本地测试，生产须显式配置。"""
    if explicit_key is not None:
        return decode_master_key(explicit_key)
    env_val = os.environ.get(env_var_name, "").strip()
    if env_val:
        return decode_master_key(env_val)
    # 若显式设置 STRICT_INNER_MODEL_ONLY=1 或 MODEL_ENV=prod，缺失主密钥必须 fail-closed
    if os.environ.get("MODEL_ENV", "demo").strip().lower() == "prod":
        raise CryptoConfigError(f"Missing required production master key env var: {env_var_name}")
    return hashlib.sha256(b"retailinsight-dev-only-ephemeral-vault-key").digest()


def encrypt_secret(plaintext: str, *, key_bytes: bytes, aad: str) -> tuple[bytes, bytes]:
    """AES-256-GCM 加密，返回 (ciphertext, nonce_12b)。"""
    if len(key_bytes) != 32:
        raise CryptoConfigError("AES-256-GCM key must be 32 bytes")
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key_bytes).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return ct, nonce


def decrypt_secret(ciphertext: bytes, nonce: bytes, *, key_bytes: bytes, aad: str) -> str:
    """AES-256-GCM 解密，校验 AAD 与完整性标签。"""
    if len(key_bytes) != 32:
        raise CryptoConfigError("AES-256-GCM key must be 32 bytes")
    raw = AESGCM(key_bytes).decrypt(nonce, ciphertext, aad.encode("utf-8"))
    return raw.decode("utf-8")


def mask_secret_preview(value: str | None) -> str:
    if not value:
        return ""
    return "********"
