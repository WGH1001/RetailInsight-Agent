# -*- coding: utf-8 -*-
"""R06 · LLM 统一网关（双通道 demo 硅基流动 / prod 内网网关、出网脱敏、内网隔离、Decimal 百万 Token 计价与结构化自愈）。"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Mapping, Sequence, TypeVar
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError
import yaml

from core.settings import AppSettings

_LOGGER = logging.getLogger(__name__)
TModel = TypeVar("TModel", bound=BaseModel)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_COST_QUANT = Decimal("0.0001")
_PRICE_UNIT_1M = Decimal("1000000")
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)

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


class LLMGateway:
    """RetailInsight-Agent 统一大模型调用网关（收敛全站全部模型出网调用）。"""

    def __init__(
        self,
        *,
        settings: AppSettings | None = None,
        transport: httpx.BaseTransport | None = None,
        env_overrides: Mapping[str, str] | None = None,
    ) -> None:
        self.settings = settings or AppSettings.from_env(env_overrides)
        self._transport = transport
        self._env_overrides = dict(env_overrides) if env_overrides is not None else None
        self._yaml_cfg = _load_models_yaml(self.settings.llm_config_path)

    def _resolve_route(self, *, env_name: str | None = None, model_alias: str | None = None) -> tuple[ModelRouteConfig, str]:
        env_key = (env_name or self.settings.model_env or "demo").strip().lower()
        if env_key not in ("demo", "prod"):
            env_key = "demo"

        envs = self._yaml_cfg.get("environments") if isinstance(self._yaml_cfg, dict) else {}
        env_cfg = envs.get(env_key) if isinstance(envs, dict) else None
        if not isinstance(env_cfg, dict):
            env_cfg = {}
        models_map = env_cfg.get("models") if isinstance(env_cfg.get("models"), dict) else {}
        chosen_alias = model_alias or str(env_cfg.get("default_model") or "")
        m_cfg = models_map.get(chosen_alias) if chosen_alias in models_map else None
        if not isinstance(m_cfg, dict):
            if env_key == "prod":
                m_cfg = {
                    "model_name": "DeepSeek-V4.1-Flash-1214",
                    "base_url": "http://10.0.2.81:3000/v1",
                    "api_key_env": "PRIVATE_API_KEY",
                    "timeout_sec": 75,
                    "temperature": 0.15,
                    "price_in_per_1m": "2.0000",
                    "price_out_per_1m": "8.0000",
                }
                chosen_alias = "deepseek_v41_flash_inner"
            else:
                m_cfg = {
                    "model_name": "deepseek-ai/DeepSeek-V4.1-Flash",
                    "base_url": "https://api.siliconflow.cn/v1",
                    "api_key_env": "SILICONFLOW_API_KEY",
                    "timeout_sec": 75,
                    "temperature": 0.15,
                    "price_in_per_1m": "2.0000",
                    "price_out_per_1m": "8.0000",
                }
                chosen_alias = "sf_deepseek_v41_flash"

        # 环境变量与 AppSettings 覆盖（优先精确字段，再通用字段）
        base_url = str(m_cfg.get("base_url") or "")
        if env_key == "prod" and self.settings.private_base_url:
            base_url = self.settings.private_base_url
        elif env_key == "demo" and self.settings.siliconflow_base_url:
            base_url = self.settings.siliconflow_base_url
        if self.settings.llm_base_url:
            base_url = self.settings.llm_base_url
        base_url = base_url.rstrip("/")

        model_name = self.settings.llm_model or str(m_cfg.get("model_name") or "")
        api_key_env = str(m_cfg.get("api_key_env") or ("PRIVATE_API_KEY" if env_key == "prod" else "SILICONFLOW_API_KEY"))

        def _unwrap_secret(val: Any) -> str:
            if val is None:
                return ""
            getter = getattr(val, "get_secret_value", None)
            if callable(getter):
                return str(getter()).strip()
            return str(val).strip()

        api_key = ""
        cfg_llm_key = _unwrap_secret(self.settings.llm_api_key)
        cfg_priv_key = _unwrap_secret(self.settings.private_api_key)
        cfg_sf_key = _unwrap_secret(self.settings.siliconflow_api_key)
        if cfg_llm_key:
            api_key = cfg_llm_key
        elif env_key == "prod" and cfg_priv_key:
            api_key = cfg_priv_key
        elif env_key == "demo" and cfg_sf_key:
            api_key = cfg_sf_key
        elif self._env_overrides is not None:
            api_key = (self._env_overrides.get(api_key_env) or "").strip()
        else:
            api_key = (os.environ.get(api_key_env) or "").strip()

        timeout_sec = float(m_cfg.get("timeout_sec") or self.settings.llm_timeout_sec or 60.0)
        if self.settings.llm_timeout_sec and self.settings.llm_timeout_sec != 60.0:
            timeout_sec = float(self.settings.llm_timeout_sec)

        channel_label = "企业内网大模型网关" if env_key == "prod" else "硅基流动通道"
        route = ModelRouteConfig(
            env=env_key,
            channel_label=channel_label,
            model_alias=chosen_alias,
            model_name=model_name,
            base_url=base_url,
            api_key_env=api_key_env,
            timeout_sec=timeout_sec,
            temperature=float(m_cfg.get("temperature") or 0.15),
            price_in_per_1m=Decimal(str(m_cfg.get("price_in_per_1m") or "2.0000")),
            price_out_per_1m=Decimal(str(m_cfg.get("price_out_per_1m") or "8.0000")),
        )
        return route, api_key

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
            "mode_hint": mode_hint,
        }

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
    ) -> LLMResponse:
        route, api_key = self._resolve_route(env_name=env_name, model_alias=model_alias)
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
        if response_format is not None:
            payload["response_format"] = response_format

        endpoint = f"{route.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        t0 = time.monotonic()
        last_err: Exception | None = None

        with httpx.Client(timeout=route.timeout_sec, transport=self._transport) as client:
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
                    )
                except LLMGatewayError:
                    raise
                except Exception as exc:
                    last_err = exc
                    if attempt < max_http_retries:
                        time.sleep(min(0.4 * (attempt + 1), 1.5))
                        continue
                    safe_err = sanitize_text(str(exc), extra_secrets=(api_key,))
                    raise LLMGatewayError(f"LLM request failed: {safe_err}") from None

        raise LLMGatewayError(f"LLM request failed: {sanitize_text(str(last_err), extra_secrets=(api_key,))}")

    def chat_structured_with_repair(
        self,
        messages: Sequence[Mapping[str, Any]],
        schema_cls: type[TModel],
        *,
        env_name: str | None = None,
        model_alias: str | None = None,
        temperature: float | None = 0.1,
        max_tokens: int = 2000,
        max_retries: int = 2,
    ) -> tuple[TModel, LLMResponse]:
        """调用大模型并按 Pydantic Schema 强校验，格式/字段错误时自动回灌精准报错自愈（最多 max_retries 轮）。"""
        convo: list[dict[str, str]] = [
            {"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")}
            for m in messages
        ]
        total_prompt = 0
        total_completion = 0
        total_cost = Decimal("0.0000")
        total_latency = 0
        last_resp: LLMResponse | None = None
        last_err_msg = ""

        for attempt in range(max_retries + 1):
            resp = self.chat(
                convo,
                env_name=env_name,
                model_alias=model_alias,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )
            last_resp = resp
            total_prompt += resp.prompt_tokens
            total_completion += resp.completion_tokens
            total_cost = (total_cost + resp.cost_rmb).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
            total_latency += resp.latency_ms

            try:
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
                )
                return validated, agg_resp
            except (ValueError, ValidationError, json.JSONDecodeError) as exc:
                last_err_msg = str(exc)[:600]
                if attempt >= max_retries:
                    break
                convo.append({"role": "assistant", "content": resp.content})
                convo.append(
                    {
                        "role": "user",
                        "content": (
                            f"你刚才返回的 JSON 未通过严格 Schema 校验，错误信息如下：\n{last_err_msg}\n"
                            "请严格修复上述字段结构与类型，仅返回合法 JSON 对象，不要包含额外字段或解释。"
                        ),
                    }
                )

        raise StructuredRepairError(f"Structured output repair failed after {max_retries + 1} attempts: {last_err_msg}")
