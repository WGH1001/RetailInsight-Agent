# -*- coding: utf-8 -*-
"""R03 · 基础规则层（品牌合并、条线映射、门店覆写、口径开关、预警阈值与持久化）。"""
from __future__ import annotations

from decimal import Decimal
import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.db_models import AuditLogORM, RuleProfileORM
from core.time_utils import format_cn_iso

DEFAULT_RULE_TYPE = "dashboard_bundle"
DEFAULT_RULE_NAME = "东北区域默认经营口径"

DEFAULT_CORE_INVITE_TASKS: tuple[str, ...] = (
    "黑金卡_常规",
    "30天即将降级_黑金卡",
    "金卡_常规",
    "30天即将降级_金卡",
    "即将升级_准黑金卡",
    "有效休眠生日维护",
)

DEFAULT_BRAND_MERGE_MAP: dict[str, str] = {"L": "N"}

DEFAULT_LINE_BRAND_MAP: dict[str, str] = {
    "K": "KR",
    "R": "KR",
    "N": "N",
    "L": "N",
    "X": "XCEM",
    "C": "XCEM",
    "E": "XCEM",
    "M": "XCEM",
}

DEFAULT_BRAND_LABELS: dict[str, str] = {
    "K": "K · 珂莱蒂尔",
    "N": "N · 娜尔思(含L)",
    "R": "R · 拉珂蒂",
    "E": "E · 珂思",
    "C": "C · 卡迪黛尔",
    "X": "X · 奈蔻",
    "M": "M · M所",
    "其它": "其它",
}

DEFAULT_CHANNEL_RULES: dict[str, list[str]] = {
    "eeka_mall": ["EEKA"],
    "brand_mall": ["商城", "小程序"],
    "pos": ["POS"],
}


class StoreOverrideRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supervisor: str | None = Field(default=None, max_length=64)
    line_name: str | None = Field(default=None, max_length=32)
    brand_code: str | None = Field(default=None, max_length=16)
    biz_type: str | None = Field(default=None, max_length=32)
    is_closed: bool | None = None


class CaliberSwitches(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prior_sales_source: Literal["2101", "4204"] = "2101"
    wecom_mode: Literal["cumulative", "period_new"] = "cumulative"
    birthday_source: Literal["4104_all", "4302_active_dormant"] = "4302_active_dormant"
    recharge_pickup_source: Literal["pos_principal", "cs_card"] = "pos_principal"
    points_digestion_mode: Literal["used_over_gain", "total_deduct_over_gain"] = "used_over_gain"
    completion_benchmark_mode: Literal["monthly_target", "time_pace"] = "monthly_target"
    ec_invite_task_names: list[str] = Field(default_factory=lambda: list(DEFAULT_CORE_INVITE_TASKS))


class AlertThresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completion_good_pct: Decimal = Field(default=Decimal("100.00"))
    completion_warn_pct: Decimal = Field(default=Decimal("90.00"))
    yoy_warn_pct: Decimal = Field(default=Decimal("-15.00"))
    wecom_warn_pct: Decimal = Field(default=Decimal("50.00"))
    task_exec_warn_pct: Decimal = Field(default=Decimal("80.00"))
    invite_warn_pct: Decimal = Field(default=Decimal("70.00"))


class RuleProfileConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_merge_map: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_BRAND_MERGE_MAP))
    line_brand_map: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_LINE_BRAND_MAP))
    brand_labels: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_BRAND_LABELS))
    channel_rules: dict[str, list[str]] = Field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_CHANNEL_RULES.items()}
    )
    store_overrides: dict[str, StoreOverrideRule] = Field(default_factory=dict)
    caliber: CaliberSwitches = Field(default_factory=CaliberSwitches)
    thresholds: AlertThresholds = Field(default_factory=AlertThresholds)

    def to_canonical_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def compute_rule_hash(self) -> str:
        return hashlib.sha256(self.to_canonical_json().encode("utf-8")).hexdigest()[:24]

    def resolve_brand(self, raw_brand: str) -> str:
        code = (raw_brand or "").strip().upper()
        if not code:
            return "其它"
        merged = self.brand_merge_map.get(code, code)
        return merged.strip().upper() or "其它"

    def resolve_line(self, raw_line: str, resolved_brand: str) -> str:
        line = (raw_line or "").strip()
        if line in ("KR", "N", "XCEM"):
            return line
        if resolved_brand in self.line_brand_map:
            return self.line_brand_map[resolved_brand]
        return "其它"


def default_rule_config() -> RuleProfileConfig:
    return RuleProfileConfig()


class RuleNotFoundError(LookupError):
    """指定规则版本不存在。"""


class RuleStore:
    """规则档案持久化服务（与 RuleProfileORM 及操作审计联动）。"""

    def __init__(self, *, engine: Engine) -> None:
        self.engine = engine

    def ensure_default_profile(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            existing = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == DEFAULT_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            if existing is not None:
                return self._orm_to_dict(existing)
            cfg = default_rule_config()
            row = RuleProfileORM(
                rule_type=DEFAULT_RULE_TYPE,
                name=DEFAULT_RULE_NAME,
                config_json=cfg.to_canonical_json(),
                is_active=True,
                updated_by="system",
            )
            try:
                session.add(row)
                session.commit()
                session.refresh(row)
                return self._orm_to_dict(row)
            except IntegrityError:
                session.rollback()
                existing_retry = session.execute(
                    select(RuleProfileORM)
                    .where(RuleProfileORM.rule_type == DEFAULT_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                    .order_by(RuleProfileORM.id.desc())
                ).scalars().first()
                if existing_retry is not None:
                    return self._orm_to_dict(existing_retry)
                raise

    def get_active_profile(self) -> tuple[int, str, RuleProfileConfig]:
        with Session(self.engine) as session:
            row = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == DEFAULT_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            if row is None:
                cfg = default_rule_config()
                row = RuleProfileORM(
                    rule_type=DEFAULT_RULE_TYPE,
                    name=DEFAULT_RULE_NAME,
                    config_json=cfg.to_canonical_json(),
                    is_active=True,
                    updated_by="system",
                )
                session.add(row)
                session.commit()
                session.refresh(row)
            parsed = RuleProfileConfig.model_validate_json(row.config_json)
            return row.id, row.name, parsed

    def get_active_profile_dict(self) -> dict[str, Any]:
        self.ensure_default_profile()
        with Session(self.engine) as session:
            row = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == DEFAULT_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            assert row is not None
            return self._orm_to_dict(row)

    def update_active_profile(
        self,
        config: RuleProfileConfig,
        *,
        name: str | None = None,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> dict[str, Any]:
        with Session(self.engine) as session:
            session.execute(
                update(RuleProfileORM)
                .where(RuleProfileORM.rule_type == DEFAULT_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .values(is_active=False)
            )
            row = RuleProfileORM(
                rule_type=DEFAULT_RULE_TYPE,
                name=(name or DEFAULT_RULE_NAME).strip() or DEFAULT_RULE_NAME,
                config_json=config.to_canonical_json(),
                is_active=True,
                updated_by=actor_username,
            )
            session.add(row)
            session.flush()
            rule_hash = config.compute_rule_hash()
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="RULE_PROFILE_UPDATED",
                    target_type="rule_profile",
                    target_id=str(row.id),
                    detail_json=json.dumps(
                        {
                            "name": row.name,
                            "rule_hash": rule_hash,
                            "store_override_count": len(config.store_overrides),
                            "prior_sales_source": config.caliber.prior_sales_source,
                            "wecom_mode": config.caliber.wecom_mode,
                            "birthday_source": config.caliber.birthday_source,
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()
            session.refresh(row)
            return self._orm_to_dict(row)

    def reset_to_default(
        self,
        *,
        actor_username: str = "system",
        actor_role: str = "ADMIN",
    ) -> dict[str, Any]:
        return self.update_active_profile(
            default_rule_config(),
            name=DEFAULT_RULE_NAME,
            actor_username=actor_username,
            actor_role=actor_role,
        )

    def list_profile_history(self, *, limit: int = 20) -> list[dict[str, Any]]:
        self.ensure_default_profile()
        with Session(self.engine) as session:
            rows = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == DEFAULT_RULE_TYPE)
                .order_by(RuleProfileORM.id.desc())
                .limit(max(1, min(limit, 100)))
            ).scalars().all()
            out: list[dict[str, Any]] = []
            for row in rows:
                d = self._orm_to_dict(row)
                d["store_override_count"] = len(d["config"].get("store_overrides") or {})
                out.append(d)
            return out

    def activate_profile_by_id(
        self,
        rule_id: int,
        *,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
    ) -> dict[str, Any]:
        with Session(self.engine) as session:
            target = session.execute(
                select(RuleProfileORM).where(
                    RuleProfileORM.id == rule_id,
                    RuleProfileORM.rule_type == DEFAULT_RULE_TYPE,
                )
            ).scalar_one_or_none()
            if target is None:
                raise RuleNotFoundError(f"Rule profile not found: {rule_id}")
            session.execute(
                update(RuleProfileORM)
                .where(RuleProfileORM.rule_type == DEFAULT_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .values(is_active=False)
            )
            target.is_active = True
            cfg = RuleProfileConfig.model_validate_json(target.config_json)
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="RULE_PROFILE_ROLLBACK",
                    target_type="rule_profile",
                    target_id=str(target.id),
                    detail_json=json.dumps(
                        {"name": target.name, "rule_hash": cfg.compute_rule_hash()},
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()
            session.refresh(target)
            return self._orm_to_dict(target)

    def _orm_to_dict(self, row: RuleProfileORM) -> dict[str, Any]:
        cfg = RuleProfileConfig.model_validate_json(row.config_json)
        return {
            "id": row.id,
            "rule_type": row.rule_type,
            "name": row.name,
            "rule_hash": cfg.compute_rule_hash(),
            "is_active": bool(row.is_active),
            "updated_by": row.updated_by,
            "updated_at": format_cn_iso(row.updated_at),
            "config": cfg.model_dump(mode="json"),
        }
