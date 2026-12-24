# -*- coding: utf-8 -*-
"""R01 · PII 不可逆加盐哈希脱敏原语（零明文手机号/姓名/unionId 落库）。"""
from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

_NON_DIGIT_RE = re.compile(r"\D+")


def normalize_phone(raw: Any) -> str:
    """规范化手机号文本（剥离 Excel 浮点尾缀 .0 与非数字字符）。"""
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    digits = _NON_DIGIT_RE.sub("", text)
    return digits


def hash_pii(raw: str | None, *, salt: str, namespace: str = "member") -> str:
    """使用 HMAC-SHA256 生成不可逆脱敏标识；空串返回空串，绝不回显原文。"""
    if raw is None:
        return ""
    cleaned = str(raw).strip()
    if not cleaned:
        return ""
    ns = (namespace or "member").strip().lower()
    if ns == "phone":
        cleaned = normalize_phone(cleaned) or cleaned
    key = (salt or "retailinsight-default-salt").encode("utf-8")
    msg = f"{ns}|{cleaned}".encode("utf-8")
    digest = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return f"pii_{ns}_{digest[:20]}"
