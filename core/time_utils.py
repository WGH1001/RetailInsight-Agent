# -*- coding: utf-8 -*-
"""R06 · 统一北京时间（UTC+8）时间处理与 ISO 序列化辅助（兼容 SQLite 丢时区后缀历史记录）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

CN_TZ = timezone(timedelta(hours=8))


def now_cn() -> datetime:
    """返回带 +08:00 时区的当前北京时间。"""
    return datetime.now(CN_TZ)


def to_cn_datetime(dt: datetime | None) -> datetime | None:
    """将数据库读出的 datetime 归一化为北京时间（UTC+8）。

    SQLite 读取 DateTime(timezone=True) 会丢弃时区信息，历史与当前落库均使用 UTC（_utcnow），
    因此对无 tzinfo 的 naive datetime 按 UTC 解释后再转换为东八区。
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CN_TZ)


def format_cn_iso(dt: datetime | None) -> str:
    """将 datetime 序列化为带 +08:00 的标准 ISO-8601 北京时间字符串。"""
    cn = to_cn_datetime(dt)
    if cn is None:
        return ""
    return cn.isoformat(timespec="seconds")


def format_cn_display(dt: datetime | None) -> str:
    """将 datetime 格式化为中文界面常用的 YYYY-MM-DD HH:MM:SS 北京时间。"""
    cn = to_cn_datetime(dt)
    if cn is None:
        return ""
    return cn.strftime("%Y-%m-%d %H:%M:%S")
