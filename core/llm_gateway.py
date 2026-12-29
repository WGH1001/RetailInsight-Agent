# -*- coding: utf-8 -*-
"""R06/R08.1 · LLM 统一网关（团队统一 models.yaml、运行时加密覆写、chat_options 透传、脱敏、内网隔离与结构化自愈）。"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Literal, Mapping, Sequence, TypeVar
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
import yaml

from core.crypto import decrypt_secret, encrypt_secret, mask_secret_preview, resolve_master_key_bytes
from core.db_models import AuditLogORM, RuleProfileORM
from core.settings import AppSettings
from core.time_utils import format_cn_iso

_LOGGER = logging.getLogger(__name__)
TModel = TypeVar("TModel", bound=BaseModel)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_COST_QUANT = Decimal("0.0001")
_PRICE_UNIT_1M = Decimal("1000000")
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)

RUNTIME_CONFIG_RULE_TYPE = "llm_runtime_config"
RUNTIME_CONFIG_RULE_NAME = "大模型运行时配置"
_RUNTIME_CONFIG_AAD = "retailinsight:llm_runtime_config:v1"

# 统一脱敏规则：严禁手机号、身份证号、API 密钥或密码明文出网或写入日志
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_ID_CARD_RE = re.compile(r"(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE)
_SK_KEY_RE = re.compile(r"\b(sk-[A-Za-z0-9_\-]{8,}|wo_ro_[A-Za-z0-9_\-]{6,})\b")
_KV_SECRET_RE = re.compile(
    r"((?:api[_-]?key|password|passwd|secret|access_token)\s*[:=]\s*[\"']?)([^\s\"',;}{]+)",
    re.IGNORECASE,
)


class LLMGatewayError(RuntimeError):
    """LLM 网关通用异常。"""


class LLMNotConfiguredError(LLMGatewayError):
    """当前通道未配置有效 API Key，调用方应优雅降级为确定性规则路径。"""


class InnerModelHostForbiddenError(LLMGatewayError):
    """启用 STRICT_INNER_MODEL_ONLY 后尝试访问公网或非白名单模型端点时 fail-closed 拦截。"""


class StructuredRepairError(LLMGatewayError):
    """结构化输出经有界自愈重试后仍无法通过 Pydantic Schema 校验。"""


class LLMRuntimeConfigError(ValueError):
    """运行时模型配置参数非法。"""


class LLMRuntimeConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    env: Literal["prod", "demo"] = "prod"
    base_url: str = Field(min_length=8, max_length=256)
    model_name: str = Field(min_length=1, max_length=128)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    timeout_sec: float = Field(default=60.0, ge=5.0, le=300.0)
    price_in_per_1m: Decimal = Field(default=Decimal("2.0"), ge=Decimal("0"), le=Decimal("10000"))
    price_out_per_1m: Decimal = Field(default=Decimal("8.0"), ge=Decimal("0"), le=Decimal("10000"))
    reasoning_effort: Literal["", "low", "medium", "high"] = "low"

    @field_validator("base_url")
    @classmethod
    def _clean_base_url(cls, v: str) -> str:
        clean = (v or "").strip().rstrip("/")
        parsed = urlparse(clean)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("接口地址必须为合法的 http:// 或 https:// 地址。")
        return clean

    @field_validator("model_name")
    @classmethod
    def _clean_model_name(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean:
            raise ValueError("模型名称不能为空。")
        return clean


class LLMProbeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    env: Literal["prod", "demo"] | None = None
    base_url: str | None = Field(default=None, max_length=256)
    model_name: str | None = Field(default=None, max_length=128)
    api_key: str | None = Field(default=None, max_length=512)
    timeout_sec: float | None = Field(default=None, ge=5.0, le=300.0)
    reasoning_effort: Literal["", "low", "medium", "high"] | None = None

    @field_validator("base_url")
    @classmethod
    def _clean_opt_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        clean = v.strip().rstrip("/")
        if not clean:
            return None
        parsed = urlparse(clean)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("接口地址必须为合法的 http:// 或 https:// 地址。")
        return clean


@dataclass(frozen=True)
class ModelRouteConfig:
    env: str
    channel_label: str
    model_alias: str
    model_name: str
    base_url: str
    api_key_env: str
    timeout_sec: float
    temperature: float
    price_in_per_1m: Decimal
    price_out_per_1m: Decimal
    chat_options: dict[str, Any] = field(default_factory=dict)
    source: str = "yaml_env"
    api_key_source: str = "none"
    updated_by: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class LLMResponse:
    content: str
    model_name: str
    env: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_rmb: Decimal
    latency_ms: int
    raw_finish_reason: str = ""
    reasoning_tokens: int = 0


def sanitize_text(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """对发往模型或写入日志的文本执行统一 PII 与密钥脱敏。"""
    if not text:
        return ""
    out = str(text)
    for sec in extra_secrets:
        clean_sec = (sec or "").strip()
        if len(clean_sec) >= 6:
            out = out.replace(clean_sec, "[SECRET_REDACTED]")
    out = _BEARER_RE.sub(r"\1[TOKEN_REDACTED]", out)
    out = _SK_KEY_RE.sub("[KEY_REDACTED]", out)
    out = _KV_SECRET_RE.sub(r"\1[SECRET_REDACTED]", out)
    out = _ID_CARD_RE.sub("[ID_REDACTED]", out)
    out = _PHONE_RE.sub("[PHONE_REDACTED]", out)
    return out


def sanitize_messages(
    messages: Sequence[Mapping[str, Any]],
    extra_secrets: Sequence[str] = (),
) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    for msg in messages:
        role = str(msg.get("role") or "user").strip() or "user"
        content = sanitize_text(str(msg.get("content") or ""), extra_secrets=extra_secrets)
        cleaned.append({"role": role, "content": content})
    return cleaned


def calculate_cost_rmb(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    price_in_per_1m: Decimal,
    price_out_per_1m: Decimal,
) -> Decimal:
    """按「元 / 百万 Tokens」Decimal 精算费用，ROUND_HALF_UP 量化至 0.0001 元。"""
    p_tok = Decimal(max(0, int(prompt_tokens)))
    c_tok = Decimal(max(0, int(completion_tokens)))
    raw = (p_tok * price_in_per_1m + c_tok * price_out_per_1m) / _PRICE_UNIT_1M
    return raw.quantize(_COST_QUANT, rounding=ROUND_HALF_UP)


def is_inner_or_whitelisted_host(base_url: str, whitelist_csv: str = "") -> bool:
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    whitelist = {x.strip().lower() for x in whitelist_csv.split(",") if x.strip()}
    if host in whitelist:
        return True
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".internal") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        return False


def _extract_json_payload(raw_text: str) -> str:
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("Empty model response")
    m = _JSON_FENCE_RE.search(txt)
    if m:
        return m.group(1).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        return txt[start : end + 1].strip()
    return txt


def _load_models_yaml(config_path: str) -> dict[str, Any]:
    path = Path(config_path)
    if not path.is_absolute():
        path = _PROJECT_ROOT / path
    if not path.exists():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception as exc:
        _LOGGER.warning("Failed to load LLM config %s: %s", path, exc)
        return {}


def _safe_decimal(val: Any, default: str) -> Decimal:
    try:
        if val is None or val == "":
            return Decimal(default)
        return Decimal(str(val))
    except InvalidOperation:
        return Decimal(default)


def _lookup_pricing(pricing_node: Mapping[str, Any] | None, model_name: str, default_in: str, default_out: str) -> tuple[Decimal, Decimal]:
    if not isinstance(pricing_node, Mapping):
        return Decimal(default_in), Decimal(default_out)
    entry: Any = pricing_node.get(model_name)
    if not isinstance(entry, Mapping):
        lowered = (model_name or "").strip().lower()
        for k, v in pricing_node.items():
            if isinstance(v, Mapping) and str(k).strip().lower() == lowered:
                entry = v
                break
    if isinstance(entry, Mapping):
        p_in = entry.get("prompt_per_1m") if entry.get("prompt_per_1m") is not None else entry.get("price_in_per_1m")
        p_out = entry.get("completion_per_1m") if entry.get("completion_per_1m") is not None else entry.get("price_out_per_1m")
        return _safe_decimal(p_in, default_in), _safe_decimal(p_out, default_out)
    return Decimal(default_in), Decimal(default_out)


def _resolve_channel_label(env_key: str, provider: str, base_url: str, api_key_env: str) -> str:
    low_url = (base_url or "").lower()
    if env_key == "prod" or provider == "private":
        return "企业内网大模型网关"
    if "bigmodel.cn" in low_url or api_key_env == "ZHIPU_API_KEY":
        return "智谱云端开发通道"
    if "siliconflow" in low_url or api_key_env == "SILICONFLOW_API_KEY":
        return "硅基流动通道"
    return "云端大模型通道"


class LLMRuntimeConfigStore:
    """复用 RuleProfileORM(rule_type='llm_runtime_config') 存储加密后的运行时模型配置，零表结构变更。"""

    def __init__(
        self,
        *,
        engine: Engine,
        settings: AppSettings,
        master_key: str | None = None,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self._explicit_master_key = master_key

    def _master_key_bytes(self) -> bytes:
        return resolve_master_key_bytes(
            self.settings.vault_master_key_env,
            explicit_key=self._explicit_master_key,
        )

    def _decrypt_key(self, raw_cfg: Mapping[str, Any]) -> str:
        enc_b64 = str(raw_cfg.get("api_key_enc_b64") or "").strip()
        nonce_b64 = str(raw_cfg.get("api_key_nonce_b64") or "").strip()
        if not enc_b64 or not nonce_b64:
            return ""
        try:
            ct = base64.b64decode(enc_b64.encode("ascii"))
            nonce = base64.b64decode(nonce_b64.encode("ascii"))
            return decrypt_secret(ct, nonce, key_bytes=self._master_key_bytes(), aad=_RUNTIME_CONFIG_AAD)
        except Exception:
            return ""

    def get_active_override(self) -> dict[str, Any] | None:
        with Session(self.engine) as session:
            row = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == RUNTIME_CONFIG_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            if row is None:
                return None
            raw = json.loads(row.config_json or "{}")
            if not isinstance(raw, dict):
                return None
            api_key_plain = self._decrypt_key(raw)
            return {
                "id": row.id,
                "env": str(raw.get("env") or "prod"),
                "base_url": str(raw.get("base_url") or "").rstrip("/"),
                "model_name": str(raw.get("model_name") or ""),
                "timeout_sec": float(raw.get("timeout_sec") or 60.0),
                "price_in_per_1m": _safe_decimal(raw.get("price_in_per_1m"), "2.0"),
                "price_out_per_1m": _safe_decimal(raw.get("price_out_per_1m"), "8.0"),
                "reasoning_effort": str(raw.get("reasoning_effort") if raw.get("reasoning_effort") is not None else "low"),
                "api_key": api_key_plain,
                "has_db_api_key": bool(api_key_plain),
                "updated_by": row.updated_by,
                "updated_at": format_cn_iso(row.updated_at),
            }

    def save_override(
        self,
        payload: LLMRuntimeConfigUpdate,
        *,
        actor_username: str,
        actor_role: str,
    ) -> None:
        with Session(self.engine) as session:
            prev = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == RUNTIME_CONFIG_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            prev_raw = json.loads(prev.config_json or "{}") if prev is not None else {}

            enc_b64 = ""
            nonce_b64 = ""
            clean_new_key = (payload.api_key or "").strip()
            prev_env = str(prev_raw.get("env") or "").strip()
            prev_base_url = str(prev_raw.get("base_url") or "").strip().rstrip("/")
            endpoint_changed = bool(
                prev is not None
                and (payload.env != prev_env or payload.base_url.rstrip("/") != prev_base_url)
            )
            if clean_new_key:
                ct, nonce = encrypt_secret(
                    clean_new_key,
                    key_bytes=self._master_key_bytes(),
                    aad=_RUNTIME_CONFIG_AAD,
                )
                enc_b64 = base64.b64encode(ct).decode("ascii")
                nonce_b64 = base64.b64encode(nonce).decode("ascii")
            elif not payload.clear_api_key and not endpoint_changed:
                enc_b64 = str(prev_raw.get("api_key_enc_b64") or "")
                nonce_b64 = str(prev_raw.get("api_key_nonce_b64") or "")

            stored = {
                "env": payload.env,
                "base_url": payload.base_url,
                "model_name": payload.model_name,
                "timeout_sec": float(payload.timeout_sec),
                "price_in_per_1m": str(payload.price_in_per_1m),
                "price_out_per_1m": str(payload.price_out_per_1m),
                "reasoning_effort": payload.reasoning_effort,
                "api_key_enc_b64": enc_b64,
                "api_key_nonce_b64": nonce_b64,
            }

            session.execute(
                update(RuleProfileORM)
                .where(RuleProfileORM.rule_type == RUNTIME_CONFIG_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .values(is_active=False)
            )
            session.add(
                RuleProfileORM(
                    rule_type=RUNTIME_CONFIG_RULE_TYPE,
                    name=RUNTIME_CONFIG_RULE_NAME,
                    config_json=json.dumps(stored, ensure_ascii=False, sort_keys=True),
                    is_active=True,
                    updated_by=actor_username,
                )
            )
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="LLM_MODEL_CONFIG_UPDATED",
                    target_type="llm_model_config",
                    target_id=payload.env,
                    detail_json=json.dumps(
                        {
                            "env": payload.env,
                            "base_url_host": urlparse(payload.base_url).hostname or "",
                            "model_name": payload.model_name,
                            "timeout_sec": float(payload.timeout_sec),
                            "reasoning_effort": payload.reasoning_effort,
                            "has_db_api_key": bool(enc_b64),
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()

    def reset_override(self, *, actor_username: str, actor_role: str) -> None:
        with Session(self.engine) as session:
            session.execute(
                update(RuleProfileORM)
                .where(RuleProfileORM.rule_type == RUNTIME_CONFIG_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .values(is_active=False)
            )
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="LLM_MODEL_CONFIG_RESET",
                    target_type="llm_model_config",
                    target_id="default",
                    detail_json=json.dumps({"reset_to": "models.yaml+.env"}, ensure_ascii=False),
                )
            )
            session.commit()


class LLMGateway:
    """RetailInsight-Agent 统一大模型调用网关（收敛全站全部模型出网调用）。"""

    def __init__(
        self,
        *,
        settings: AppSettings | None = None,
        transport: httpx.BaseTransport | None = None,
        env_overrides: Mapping[str, str] | None = None,
        runtime_config_store: LLMRuntimeConfigStore | None = None,
    ) -> None:
        self.settings = settings or AppSettings.from_env(env_overrides)
        self._transport = transport
        self._env_overrides = dict(env_overrides) if env_overrides is not None else None
        self._runtime_store = runtime_config_store
        self._yaml_cfg = _load_models_yaml(self.settings.llm_config_path)

    def _unwrap_secret(self, val: Any) -> str:
        if val is None:
            return ""
        getter = getattr(val, "get_secret_value", None)
        if callable(getter):
            return str(getter()).strip()
        return str(val).strip()

    def _resolve_env_api_key(self, env_key: str, api_key_env: str) -> str:
        cfg_llm_key = self._unwrap_secret(self.settings.llm_api_key)
        cfg_priv_key = self._unwrap_secret(self.settings.private_api_key)
        cfg_zhipu_key = self._unwrap_secret(self.settings.zhipu_api_key)
        cfg_sf_key = self._unwrap_secret(self.settings.siliconflow_api_key)
        if cfg_llm_key:
            return cfg_llm_key
        if env_key == "prod" and cfg_priv_key:
            return cfg_priv_key
        if env_key == "demo":
            if api_key_env == "ZHIPU_API_KEY":
                if cfg_zhipu_key:
                    return cfg_zhipu_key
                if cfg_sf_key:
                    return cfg_sf_key
            else:
                if cfg_sf_key:
                    return cfg_sf_key
                if cfg_zhipu_key:
                    return cfg_zhipu_key
        if self._env_overrides is not None:
            return (self._env_overrides.get(api_key_env) or "").strip()
        return (os.environ.get(api_key_env) or "").strip()

    def _resolve_yaml_route(self, *, env_name: str | None = None, model_alias: str | None = None) -> tuple[ModelRouteConfig, str]:
        yaml_default_env = str(self._yaml_cfg.get("default_env") or "prod").strip().lower()
        if yaml_default_env.startswith("${") or yaml_default_env not in ("demo", "prod"):
            yaml_default_env = "prod"
        env_key = (env_name or self.settings.model_env or yaml_default_env).strip().lower()
        if env_key not in ("demo", "prod"):
            env_key = yaml_default_env

        # 优先解析 R08.1 团队统一扁平 envs 结构；同时向后兼容旧版 environments 结构
        new_envs = self._yaml_cfg.get("envs") if isinstance(self._yaml_cfg, dict) else None
        old_envs = self._yaml_cfg.get("environments") if isinstance(self._yaml_cfg, dict) else None

        provider = "private" if env_key == "prod" else "cloud"
        chat_options: dict[str, Any] = {"reasoning_effort": "low"}
        temperature = 0.15

        if isinstance(new_envs, dict) and isinstance(new_envs.get(env_key), dict):
            env_cfg = new_envs[env_key]
            provider = str(env_cfg.get("provider") or provider).strip()
            base_url = str(env_cfg.get("base_url") or "")
            api_key_env = str(env_cfg.get("api_key_env") or ("PRIVATE_API_KEY" if env_key == "prod" else "ZHIPU_API_KEY"))
            timeout_sec = float(env_cfg.get("timeout") or env_cfg.get("timeout_sec") or 60.0)
            models_map = env_cfg.get("models") if isinstance(env_cfg.get("models"), dict) else {}
            chosen_alias = (model_alias or "flagship").strip()
            if chosen_alias in models_map:
                model_name = str(models_map[chosen_alias])
            elif model_alias:
                model_name = str(model_alias)
            else:
                model_name = str(models_map.get("flagship") or models_map.get("flash") or "")
            raw_opts = env_cfg.get("chat_options")
            chat_options = dict(raw_opts) if isinstance(raw_opts, dict) else {}
            if env_cfg.get("temperature") is not None:
                temperature = float(env_cfg["temperature"])
            default_in = "2.0" if env_key == "prod" else "0.8"
            default_out = "8.0" if env_key == "prod" else "2.8"
            price_in, price_out = _lookup_pricing(env_cfg.get("pricing"), model_name, default_in, default_out)
        elif isinstance(old_envs, dict) and isinstance(old_envs.get(env_key), dict):
            env_cfg = old_envs[env_key]
            models_map = env_cfg.get("models") if isinstance(env_cfg.get("models"), dict) else {}
            chosen_alias = model_alias or str(env_cfg.get("default_model") or "")
            m_cfg = models_map.get(chosen_alias) if chosen_alias in models_map else {}
            if not isinstance(m_cfg, dict):
                m_cfg = {}
            base_url = str(m_cfg.get("base_url") or "")
            model_name = str(m_cfg.get("model_name") or "")
            api_key_env = str(m_cfg.get("api_key_env") or ("PRIVATE_API_KEY" if env_key == "prod" else "ZHIPU_API_KEY"))
            timeout_sec = float(m_cfg.get("timeout_sec") or 60.0)
            temperature = float(m_cfg.get("temperature") or 0.15)
            price_in = _safe_decimal(m_cfg.get("price_in_per_1m"), "2.0")
            price_out = _safe_decimal(m_cfg.get("price_out_per_1m"), "8.0")
            raw_opts = m_cfg.get("chat_options")
            chat_options = dict(raw_opts) if isinstance(raw_opts, dict) else {"reasoning_effort": "low"}
        else:
            if env_key == "prod":
                base_url = "http://10.0.2.81:3000/v1"
                model_name = "DeepSeek-V4.1-Flash-1214"
                api_key_env = "PRIVATE_API_KEY"
                chosen_alias = "flagship"
                price_in, price_out = Decimal("2.0"), Decimal("8.0")
            else:
                base_url = "https://open.bigmodel.cn/api/paas/v4"
                model_name = "glm-5.3-flash"
                api_key_env = "ZHIPU_API_KEY"
                chosen_alias = "flagship"
                price_in, price_out = Decimal("0.8"), Decimal("2.8")
            timeout_sec = 60.0

        # 环境变量 / AppSettings 覆盖
        if env_key == "prod" and self.settings.private_base_url:
            base_url = self.settings.private_base_url
        elif env_key == "demo":
            if self.settings.zhipu_base_url:
                base_url = self.settings.zhipu_base_url
            elif self.settings.siliconflow_base_url:
                base_url = self.settings.siliconflow_base_url
        if self.settings.llm_base_url:
            base_url = self.settings.llm_base_url
        base_url = base_url.rstrip("/")

        if self.settings.llm_model:
            model_name = self.settings.llm_model
            if isinstance(new_envs, dict) and isinstance(new_envs.get(env_key), dict):
                price_in, price_out = _lookup_pricing(
                    new_envs[env_key].get("pricing"),
                    model_name,
                    str(price_in),
                    str(price_out),
                )

        if self.settings.llm_timeout_sec and self.settings.llm_timeout_sec != 60.0:
            timeout_sec = float(self.settings.llm_timeout_sec)

        api_key = self._resolve_env_api_key(env_key, api_key_env)
        channel_label = _resolve_channel_label(env_key, provider, base_url, api_key_env)

        route = ModelRouteConfig(
            env=env_key,
            channel_label=channel_label,
            model_alias=chosen_alias,
            model_name=model_name,
            base_url=base_url,
            api_key_env=api_key_env,
            timeout_sec=timeout_sec,
            temperature=temperature,
            price_in_per_1m=price_in,
            price_out_per_1m=price_out,
            chat_options=chat_options,
            source="yaml_env",
            api_key_source="env" if api_key else "none",
        )
        return route, api_key

    def _resolve_route(
        self,
        *,
        env_name: str | None = None,
        model_alias: str | None = None,
        probe_draft: LLMProbeDraft | None = None,
    ) -> tuple[ModelRouteConfig, str]:
        override = self._runtime_store.get_active_override() if self._runtime_store is not None else None

        if override is not None and env_name is None:
            ov_env = override["env"] if override["env"] in ("prod", "demo") else "prod"
            base_route, env_api_key = self._resolve_yaml_route(env_name=ov_env, model_alias=model_alias)
            base_url = override["base_url"] or base_route.base_url
            model_name = override["model_name"] or base_route.model_name
            eff_key = override["api_key"] or env_api_key
            key_src = "db_encrypted" if override["has_db_api_key"] else ("env" if env_api_key else "none")
            opts = dict(base_route.chat_options)
            re_effort = override["reasoning_effort"]
            if re_effort:
                opts["reasoning_effort"] = re_effort
            else:
                opts.pop("reasoning_effort", None)
            channel_label = _resolve_channel_label(
                ov_env,
                "private" if ov_env == "prod" else "cloud",
                base_url,
                base_route.api_key_env,
            )
            route = ModelRouteConfig(
                env=ov_env,
                channel_label=channel_label,
                model_alias=base_route.model_alias,
                model_name=model_name,
                base_url=base_url.rstrip("/"),
                api_key_env=base_route.api_key_env,
                timeout_sec=float(override["timeout_sec"] or base_route.timeout_sec),
                temperature=base_route.temperature,
                price_in_per_1m=override["price_in_per_1m"],
                price_out_per_1m=override["price_out_per_1m"],
                chat_options=opts,
                source="runtime_override",
                api_key_source=key_src,
                updated_by=override["updated_by"],
                updated_at=override["updated_at"],
            )
            api_key = eff_key
        else:
            route, api_key = self._resolve_yaml_route(env_name=env_name, model_alias=model_alias)

        if probe_draft is not None:
            draft_env = probe_draft.env or route.env
            custom_base_url_changed = bool(
                probe_draft.base_url and probe_draft.base_url.rstrip("/") != route.base_url.rstrip("/")
            )
            if probe_draft.env and probe_draft.env != route.env and not probe_draft.base_url:
                draft_base_route, draft_env_key = self._resolve_yaml_route(env_name=draft_env)
            else:
                draft_base_route, draft_env_key = route, self._resolve_env_api_key(
                    draft_env,
                    "PRIVATE_API_KEY" if draft_env == "prod" else "ZHIPU_API_KEY",
                )
            d_url = (probe_draft.base_url or draft_base_route.base_url).rstrip("/")
            d_model = (probe_draft.model_name or draft_base_route.model_name).strip()
            d_timeout = float(probe_draft.timeout_sec if probe_draft.timeout_sec is not None else route.timeout_sec)
            d_opts = dict(route.chat_options)
            if probe_draft.reasoning_effort is not None:
                if probe_draft.reasoning_effort:
                    d_opts["reasoning_effort"] = probe_draft.reasoning_effort
                else:
                    d_opts.pop("reasoning_effort", None)
            draft_key = (probe_draft.api_key or "").strip()
            if custom_base_url_changed:
                # 安全防挟持红线：探测自定义 base_url 时严禁复用任何 DB/环境变量既有密钥，必须显式提供 api_key
                api_key = draft_key
            elif draft_key:
                api_key = draft_key
            elif probe_draft.env and probe_draft.env != route.env:
                api_key = draft_env_key
            route = ModelRouteConfig(
                env=draft_env,
                channel_label=_resolve_channel_label(
                    draft_env,
                    "private" if draft_env == "prod" else "cloud",
                    d_url,
                    draft_base_route.api_key_env,
                ),
                model_alias=route.model_alias,
                model_name=d_model,
                base_url=d_url,
                api_key_env=draft_base_route.api_key_env,
                timeout_sec=d_timeout,
                temperature=route.temperature,
                price_in_per_1m=route.price_in_per_1m,
                price_out_per_1m=route.price_out_per_1m,
                chat_options=d_opts,
                source=route.source,
                api_key_source=route.api_key_source,
                updated_by=route.updated_by,
                updated_at=route.updated_at,
            )

        return route, api_key

    def get_presets(self) -> list[dict[str, Any]]:
        """从 config/models.yaml 提炼前端一键切换预设模板列表。"""
        presets: list[dict[str, Any]] = []
        new_envs = self._yaml_cfg.get("envs") if isinstance(self._yaml_cfg, dict) else None
        if isinstance(new_envs, dict):
            for env_key in ("prod", "demo"):
                ecfg = new_envs.get(env_key)
                if not isinstance(ecfg, dict):
                    continue
                base_url = str(ecfg.get("base_url") or "").rstrip("/")
                timeout_sec = float(ecfg.get("timeout") or 60.0)
                opts = ecfg.get("chat_options") if isinstance(ecfg.get("chat_options"), dict) else {}
                re_effort = str(opts.get("reasoning_effort") or "low")
                pricing = ecfg.get("pricing") if isinstance(ecfg.get("pricing"), dict) else {}
                models_node = ecfg.get("models") if isinstance(ecfg.get("models"), dict) else {}
                flagship = str(models_node.get("flagship") or models_node.get("flash") or "").strip()

                model_candidates: list[str] = []
                if flagship:
                    model_candidates.append(flagship)
                for k, v in pricing.items():
                    if isinstance(v, Mapping) and str(k) not in model_candidates:
                        model_candidates.append(str(k))

                prefix = "企业内网" if env_key == "prod" else "智谱云端"
                for mname in model_candidates:
                    p_in, p_out = _lookup_pricing(pricing, mname, "2.0" if env_key == "prod" else "0.8", "8.0" if env_key == "prod" else "2.8")
                    presets.append(
                        {
                            "id": f"{env_key}:{mname}",
                            "label": f"{prefix} · {mname}",
                            "env": env_key,
                            "base_url": base_url,
                            "model_name": mname,
                            "timeout_sec": timeout_sec,
                            "price_in_per_1m": str(p_in),
                            "price_out_per_1m": str(p_out),
                            "reasoning_effort": re_effort,
                            "is_default": env_key == "prod" and mname == flagship,
                        }
                    )
        return presets

    def is_configured(self, *, env_name: str | None = None) -> bool:
        route, api_key = self._resolve_route(env_name=env_name)
        if not route.base_url or not route.model_name or not api_key:
            return False
        if self.settings.strict_inner_model_only and not is_inner_or_whitelisted_host(
            route.base_url, self.settings.inner_llm_host_whitelist
        ):
            return False
        return True

    def get_status(self, *, env_name: str | None = None) -> dict[str, Any]:
        route, api_key = self._resolve_route(env_name=env_name)
        host = (urlparse(route.base_url).hostname or "").strip()
        inner_allowed = (
            is_inner_or_whitelisted_host(route.base_url, self.settings.inner_llm_host_whitelist)
            if self.settings.strict_inner_model_only
            else True
        )
        configured = bool(route.base_url and route.model_name and api_key and inner_allowed)
        if not api_key:
            mode_hint = "当前未配置大模型密钥，将自动使用确定性规则引擎生成经营简报（零幻觉、零费用）。"
        elif not inner_allowed:
            mode_hint = "当前启用了仅内网模型限制，非内网端点已被安全策略拦截，将自动降级为确定性规则简报。"
        else:
            mode_hint = f"已就绪（{route.channel_label} · {route.model_name}），支持结构化经营总结与异常建议。"
        return {
            "env": route.env,
            "channel_label": route.channel_label,
            "model_name": route.model_name,
            "base_url_host": host,
            "configured": configured,
            "strict_inner_model_only": self.settings.strict_inner_model_only,
            "inner_host_allowed": inner_allowed,
            "pricing_unit": "元/百万Tokens",
            "price_in_per_1m": str(route.price_in_per_1m),
            "price_out_per_1m": str(route.price_out_per_1m),
            "reasoning_effort": str(route.chat_options.get("reasoning_effort") or ""),
            "config_source": route.source,
            "mode_hint": mode_hint,
        }

    def get_model_config_view(self, *, role: str) -> dict[str, Any]:
        route, api_key = self._resolve_route()
        status_info = self.get_status()
        return {
            "source": route.source,
            "env": route.env,
            "channel_label": route.channel_label,
            "base_url": route.base_url,
            "model_name": route.model_name,
            "api_key_env": route.api_key_env,
            "timeout_sec": route.timeout_sec,
            "price_in_per_1m": str(route.price_in_per_1m),
            "price_out_per_1m": str(route.price_out_per_1m),
            "reasoning_effort": str(route.chat_options.get("reasoning_effort") or ""),
            "has_api_key": bool(api_key),
            "api_key_source": route.api_key_source,
            "api_key_masked": mask_secret_preview(api_key),
            "configured": status_info["configured"],
            "strict_inner_model_only": self.settings.strict_inner_model_only,
            "inner_host_allowed": status_info["inner_host_allowed"],
            "mode_hint": status_info["mode_hint"],
            "updated_by": route.updated_by,
            "updated_at": route.updated_at,
            "can_manage": role == "ADMIN",
            "can_probe": role in ("ADMIN", "ANALYST"),
            "presets": self.get_presets(),
        }

    def update_runtime_config(
        self,
        payload: LLMRuntimeConfigUpdate,
        *,
        actor_username: str,
        actor_role: str,
    ) -> dict[str, Any]:
        if self._runtime_store is None:
            raise LLMRuntimeConfigError("当前运行实例未挂载持久化模型配置存储。")
        self._runtime_store.save_override(payload, actor_username=actor_username, actor_role=actor_role)
        return self.get_model_config_view(role=actor_role)

    def reset_runtime_config(self, *, actor_username: str, actor_role: str) -> dict[str, Any]:
        if self._runtime_store is None:
            raise LLMRuntimeConfigError("当前运行实例未挂载持久化模型配置存储。")
        self._runtime_store.reset_override(actor_username=actor_username, actor_role=actor_role)
        return self.get_model_config_view(role=actor_role)

    def probe_connection(self, draft: LLMProbeDraft | None = None) -> dict[str, Any]:
        """发送轻量探测请求验证当前配置或草稿配置连通性与延迟，严格遵守内网隔离。"""
        route, api_key = self._resolve_route(probe_draft=draft)
        resp = self._chat_with_route(
            [{"role": "user", "content": "请仅回复 OK"}],
            route=route,
            api_key=api_key,
            temperature=0.0,
            max_tokens=128,
            response_format=None,
            max_http_retries=0,
        )
        preview = sanitize_text(resp.content, extra_secrets=(api_key,))[:80]
        if not preview:
            raise LLMGatewayError(
                "模型返回空内容，请检查模型兼容性或思考深度设置"
                f"（finish_reason={resp.raw_finish_reason or 'unknown'}，"
                f"completion_tokens={resp.completion_tokens}，reasoning_tokens={resp.reasoning_tokens}）"
            )
        return {
            "ok": True,
            "env": resp.env,
            "channel_label": route.channel_label,
            "model_name": resp.model_name,
            "base_url_host": (urlparse(route.base_url).hostname or "").strip(),
            "latency_ms": resp.latency_ms,
            "reply_preview": preview,
            "finish_reason": resp.raw_finish_reason,
            "reasoning_tokens": resp.reasoning_tokens,
            "prompt_tokens": resp.prompt_tokens,
            "completion_tokens": resp.completion_tokens,
            "cost_rmb": str(resp.cost_rmb),
        }

    def _chat_with_route(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        route: ModelRouteConfig,
        api_key: str,
        temperature: float | None = None,
        max_tokens: int = 1800,
        response_format: dict[str, Any] | None = None,
        max_http_retries: int = 2,
        timeout_sec_override: float | None = None,
    ) -> LLMResponse:
        if self.settings.strict_inner_model_only and not is_inner_or_whitelisted_host(
            route.base_url, self.settings.inner_llm_host_whitelist
        ):
            raise InnerModelHostForbiddenError(
                f"STRICT_INNER_MODEL_ONLY blocks outbound LLM host: {urlparse(route.base_url).hostname or route.base_url}"
            )
        if not api_key:
            raise LLMNotConfiguredError(
                f"LLM API key is not configured for channel '{route.env}' (env {route.api_key_env})"
            )

        clean_messages = sanitize_messages(messages, extra_secrets=(api_key,))
        payload: dict[str, Any] = {
            "model": route.model_name,
            "messages": clean_messages,
            "temperature": route.temperature if temperature is None else float(temperature),
            "max_tokens": int(max_tokens),
            "stream": False,
        }
        # 透传 models.yaml / 运行时配置的 chat_options（如 reasoning_effort: low）
        for opt_k, opt_v in (route.chat_options or {}).items():
            if opt_v is not None and opt_v != "" and opt_k not in payload:
                payload[opt_k] = opt_v
        if response_format is not None:
            payload["response_format"] = response_format

        endpoint = f"{route.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        t0 = time.monotonic()
        last_err: Exception | None = None
        eff_timeout = float(timeout_sec_override) if timeout_sec_override is not None else float(route.timeout_sec)

        with httpx.Client(timeout=max(1.0, eff_timeout), transport=self._transport) as client:
            for attempt in range(max_http_retries + 1):
                try:
                    resp = client.post(endpoint, headers=headers, json=payload)
                    if resp.status_code in _RETRYABLE_STATUSES and attempt < max_http_retries:
                        time.sleep(min(0.4 * (attempt + 1), 1.5))
                        continue
                    if resp.status_code >= 400:
                        safe_body = sanitize_text(resp.text[:300], extra_secrets=(api_key,))
                        raise LLMGatewayError(f"LLM HTTP {resp.status_code}: {safe_body}")
                    data = resp.json()
                    choices = data.get("choices") or []
                    if not choices:
                        raise LLMGatewayError("LLM returned empty choices")
                    msg_obj = choices[0].get("message") or {}
                    content = str(msg_obj.get("content") or "").strip()
                    finish_reason = str(choices[0].get("finish_reason") or "")
                    usage = data.get("usage") or {}
                    p_tok = int(usage.get("prompt_tokens") or 0)
                    c_tok = int(usage.get("completion_tokens") or 0)
                    t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))
                    c_details = usage.get("completion_tokens_details")
                    r_tok = int(c_details.get("reasoning_tokens") or 0) if isinstance(c_details, Mapping) else 0
                    cost = calculate_cost_rmb(
                        prompt_tokens=p_tok,
                        completion_tokens=c_tok,
                        price_in_per_1m=route.price_in_per_1m,
                        price_out_per_1m=route.price_out_per_1m,
                    )
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    return LLMResponse(
                        content=content,
                        model_name=str(data.get("model") or route.model_name),
                        env=route.env,
                        prompt_tokens=p_tok,
                        completion_tokens=c_tok,
                        total_tokens=t_tok,
                        cost_rmb=cost,
                        latency_ms=latency_ms,
                        raw_finish_reason=finish_reason,
                        reasoning_tokens=r_tok,
                    )
                except LLMGatewayError:
                    raise
                except httpx.TimeoutException as exc:
                    # 防 Nginx 504：超时后立即失败交由上层降级，绝不重复阻塞重试
                    safe_err = sanitize_text(str(exc), extra_secrets=(api_key,))
                    raise LLMGatewayError(f"LLM request timed out: {safe_err}") from None
                except Exception as exc:
                    last_err = exc
                    if attempt < max_http_retries:
                        time.sleep(min(0.4 * (attempt + 1), 1.5))
                        continue
                    safe_err = sanitize_text(str(exc), extra_secrets=(api_key,))
                    raise LLMGatewayError(f"LLM request failed: {safe_err}") from None

        raise LLMGatewayError(f"LLM request failed: {sanitize_text(str(last_err), extra_secrets=(api_key,))}")

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        env_name: str | None = None,
        model_alias: str | None = None,
        temperature: float | None = None,
        max_tokens: int = 1800,
        response_format: dict[str, Any] | None = None,
        max_http_retries: int = 2,
        timeout_sec_override: float | None = None,
    ) -> LLMResponse:
        route, api_key = self._resolve_route(env_name=env_name, model_alias=model_alias)
        return self._chat_with_route(
            messages,
            route=route,
            api_key=api_key,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            max_http_retries=max_http_retries,
            timeout_sec_override=timeout_sec_override,
        )

    def chat_structured_with_repair(
        self,
        messages: Sequence[Mapping[str, Any]],
        schema_cls: type[TModel],
        *,
        env_name: str | None = None,
        model_alias: str | None = None,
        temperature: float | None = 0.1,
        max_tokens: int = 8192,
        max_retries: int = 2,
        total_budget_sec: float | None = None,
    ) -> tuple[TModel, LLMResponse]:
        """调用大模型并按 Pydantic Schema 强校验，格式/字段错误时自动回灌精准报错自愈（最多 max_retries 轮）。"""
        convo: list[dict[str, str]] = [
            {"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")}
            for m in messages
        ]
        total_prompt = 0
        total_completion = 0
        total_reasoning = 0
        total_cost = Decimal("0.0000")
        total_latency = 0
        last_err_msg = ""
        t_start = time.monotonic()

        for attempt in range(max_retries + 1):
            timeout_override: float | None = None
            if total_budget_sec is not None:
                remaining = total_budget_sec - (time.monotonic() - t_start)
                if remaining <= 2.0:
                    raise LLMGatewayError(f"LLM total time budget ({total_budget_sec:.0f}s) exhausted")
                timeout_override = remaining
            resp = self.chat(
                convo,
                env_name=env_name,
                model_alias=model_alias,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
                timeout_sec_override=timeout_override,
            )
            total_prompt += resp.prompt_tokens
            total_completion += resp.completion_tokens
            total_reasoning += resp.reasoning_tokens
            total_cost = (total_cost + resp.cost_rmb).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
            total_latency += resp.latency_ms

            try:
                if not resp.content.strip():
                    raise ValueError(
                        "Empty model response "
                        f"(finish_reason={resp.raw_finish_reason or 'unknown'}, "
                        f"completion_tokens={resp.completion_tokens}, "
                        f"reasoning_tokens={resp.reasoning_tokens})"
                    )
                raw_json = _extract_json_payload(resp.content)
                parsed_obj = json.loads(raw_json)
                validated = schema_cls.model_validate(parsed_obj)
                agg_resp = LLMResponse(
                    content=resp.content,
                    model_name=resp.model_name,
                    env=resp.env,
                    prompt_tokens=total_prompt,
                    completion_tokens=total_completion,
                    total_tokens=total_prompt + total_completion,
                    cost_rmb=total_cost,
                    latency_ms=total_latency,
                    raw_finish_reason=resp.raw_finish_reason,
                    reasoning_tokens=total_reasoning,
                )
                return validated, agg_resp
            except (ValueError, ValidationError, json.JSONDecodeError) as exc:
                last_err_msg = str(exc)[:600]
                if attempt >= max_retries:
                    break
                if resp.content.strip():
                    convo.append({"role": "assistant", "content": resp.content})
                convo.append(
                    {
                        "role": "user",
                        "content": (
                            f"你刚才返回的 JSON 未通过严格 Schema 校验，错误信息如下：\n{last_err_msg}\n"
                            "请严格修复上述字段结构与类型，精简推理并仅返回合法 JSON 对象，不要包含额外字段或解释。"
                        ),
                    }
                )

        raise StructuredRepairError(f"Structured output repair failed after {max_retries + 1} attempts: {last_err_msg}")
