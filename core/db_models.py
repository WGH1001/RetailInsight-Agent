# -*- coding: utf-8 -*-
"""R01 · 12 张核心 ORM 数据模型（SQLite / PostgreSQL 16 双驱动，schema='retail'）。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base

from core.db_engine import PG_SCHEMAS, PgNumericDecimalStr, ensure_schema_exists

Base = declarative_base()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UserORM(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": "retail"}

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), nullable=False, unique=True, index=True)
    display_name = Column(String(64), nullable=False)
    role = Column(String(24), nullable=False, default="VIEWER")  # ADMIN | ANALYST | VIEWER
    password_hash = Column(String(256), nullable=False)
    password_salt = Column(String(64), nullable=False)
    scope_supervisors_json = Column(Text, nullable=False, default="[]")
    preferences_json = Column(Text, nullable=False, default="{}")
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class UpstreamConnectionORM(Base):
    __tablename__ = "upstream_connections"
    __table_args__ = {"schema": "retail"}

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(64), nullable=False, unique=True)
    base_url = Column(String(256), nullable=False)
    tenant_id = Column(String(64), nullable=False, default="tenant_a")
    username = Column(String(64), nullable=False)
    password_ciphertext = Column(LargeBinary, nullable=False)
    password_nonce = Column(LargeBinary, nullable=False)
    default_area_code = Column(String(32), nullable=False, default="QY1201")
    is_default = Column(Boolean, nullable=False, default=True)
    is_enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class AuditLogORM(Base):
    __tablename__ = "audit_logs"
    __table_args__ = {"schema": "retail"}

    id = Column(Integer, primary_key=True, autoincrement=True)
    actor_username = Column(String(64), nullable=False, index=True)
    actor_role = Column(String(24), nullable=False)
    action = Column(String(64), nullable=False, index=True)
    target_type = Column(String(48), nullable=False, default="")
    target_id = Column(String(96), nullable=False, default="")
    detail_json = Column(Text, nullable=False, default="{}")
    cost_rmb = Column(PgNumericDecimalStr(scale=4), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, index=True)


class DatasetVersionORM(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = {"schema": "retail"}

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(64), nullable=False, unique=True, index=True)
    title = Column(String(128), nullable=False)
    source_type = Column(String(24), nullable=False)  # weboperon | upload
    upstream_job_id = Column(String(96), nullable=True, index=True)
    target_month = Column(String(7), nullable=False, index=True)
    period_start = Column(String(10), nullable=False, default="")
    period_end = Column(String(10), nullable=False, default="")
    area_code = Column(String(32), nullable=False, default="QY1201")
    status = Column(String(24), nullable=False, default="ready")  # ingesting | ready | failed
    is_active = Column(Boolean, nullable=False, default=False, index=True)
    snapshot_dir = Column(String(512), nullable=False, default="")
    manifest_json = Column(Text, nullable=False, default="{}")
    reconciliation_json = Column(Text, nullable=False, default="{}")
    created_by = Column(String(64), nullable=False, default="system")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


class DatasetFileORM(Base):
    __tablename__ = "dataset_files"
    __table_args__ = (
        UniqueConstraint("version_id", "report_key", name="uq_dataset_file_ver_key"),
        {"schema": "retail"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(64), nullable=False, index=True)
    report_key = Column(String(64), nullable=False)
    filename = Column(String(256), nullable=False)
    sha256 = Column(String(64), nullable=False)
    size_bytes = Column(Integer, nullable=False, default=0)
    row_count = Column(Integer, nullable=False, default=0)
    parse_status = Column(String(24), nullable=False, default="pending")  # pending | ok | failed | missing
    warnings_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


class DimStoreORM(Base):
    __tablename__ = "dim_stores"
    __table_args__ = (
        UniqueConstraint("version_id", "store_name", name="uq_dim_store_ver_name"),
        {"schema": "retail"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(64), nullable=False, index=True)
    store_name = Column(String(128), nullable=False)
    store_code = Column(String(32), nullable=False, default="")
    supervisor = Column(String(64), nullable=False, default="")  # 运营负责人
    line_name = Column(String(32), nullable=False, default="")  # KR | N | XCEM
    brand_code = Column(String(16), nullable=False, default="")  # K | N | R | E | C | X | M
    brand_name = Column(String(64), nullable=False, default="")
    biz_type = Column(String(32), nullable=False, default="")  # 购物中心 | 百货 | 奥特莱斯 | 其它
    store_level = Column(String(16), nullable=False, default="")
    combo_type = Column(String(32), nullable=False, default="")
    is_closed = Column(Boolean, nullable=False, default=False)


class FactStoreMonthlyORM(Base):
    """门店月度确定性基础分子/分母事实表（严禁存预计算比率，所有金额单位：元）。"""

    __tablename__ = "fact_store_monthly"
    __table_args__ = (
        UniqueConstraint("version_id", "store_name", name="uq_fact_monthly_ver_store"),
        {"schema": "retail"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(64), nullable=False, index=True)
    store_name = Column(String(128), nullable=False)
    # Page 1: 核心销售与行为（元 / 整数）
    target_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    prior_2101_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    prior_4204_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    orders_cnt = Column(Integer, nullable=True)
    prior_orders_cnt = Column(Integer, nullable=True)
    units_cnt = Column(Integer, nullable=True)
    prior_units_cnt = Column(Integer, nullable=True)
    big_order_cnt = Column(Integer, nullable=True)
    prior_big_order_cnt = Column(Integer, nullable=True)
    four_plus_order_cnt = Column(Integer, nullable=True)
    prior_four_plus_order_cnt = Column(Integer, nullable=True)
    new_cust_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    prior_new_cust_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    old_cust_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    prior_old_cust_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    # Page 2: 线上商城、企微与 EC 任务
    eeka_mall_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    eeka_mall_qty = Column(Integer, nullable=True)
    brand_mall_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    brand_mall_qty = Column(Integer, nullable=True)
    prior_mall_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    new_member_paid_cnt = Column(Integer, nullable=True)
    wecom_added_cum_cnt = Column(Integer, nullable=True)
    wecom_added_period_cnt = Column(Integer, nullable=True)
    ec_moment_target_cnt = Column(Integer, nullable=True)
    ec_moment_done_cnt = Column(Integer, nullable=True)
    ec_chat_target_cnt = Column(Integer, nullable=True)
    ec_chat_done_cnt = Column(Integer, nullable=True)
    ec_invite_target_cnt = Column(Integer, nullable=True)
    ec_invite_done_cnt = Column(Integer, nullable=True)
    # Page 4: 储值、积分与礼品核销
    recharge_principal_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    recharge_prior_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    pickup_pos_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    pickup_cs_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    stored_balance_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)
    points_gain = Column(Integer, nullable=True)
    points_used = Column(Integer, nullable=True)
    points_total_deduct = Column(Integer, nullable=True)
    gift_opening_stock = Column(Integer, nullable=True)
    gift_closing_stock = Column(Integer, nullable=True)
    gift_redeemed_cnt = Column(Integer, nullable=True)
    gift_order_cnt = Column(Integer, nullable=True)
    gift_driven_sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=True)


class FactStoreDailySalesORM(Base):
    __tablename__ = "fact_store_daily_sales"
    __table_args__ = (
        UniqueConstraint(
            "version_id", "period_type", "sale_date", "store_name", "channel_group", name="uq_fact_daily_key"
        ),
        {"schema": "retail"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(64), nullable=False, index=True)
    period_type = Column(String(16), nullable=False)  # current | prior
    sale_date = Column(String(10), nullable=False, index=True)
    store_name = Column(String(128), nullable=False)
    channel_group = Column(String(32), nullable=False)  # pos | eeka_mall | brand_mall
    sales_yuan = Column(PgNumericDecimalStr(scale=2), nullable=False)
    sales_qty = Column(Integer, nullable=False, default=0)


class FactMemberSegmentORM(Base):
    __tablename__ = "fact_member_segments"
    __table_args__ = (
        UniqueConstraint("version_id", "store_name", "segment_type", "segment_key", name="uq_fact_member_seg"),
        {"schema": "retail"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(64), nullable=False, index=True)
    store_name = Column(String(128), nullable=False)
    segment_type = Column(String(32), nullable=False)  # card_tier | duration | birthday | gold_plus
    segment_key = Column(String(32), nullable=False)
    member_cnt = Column(Integer, nullable=False, default=0)
    buyer_cnt = Column(Integer, nullable=False, default=0)
    contrib_yuan = Column(PgNumericDecimalStr(scale=2), nullable=False, default="0.00")
    prior_member_cnt = Column(Integer, nullable=False, default=0)
    prior_buyer_cnt = Column(Integer, nullable=False, default=0)
    prior_contrib_yuan = Column(PgNumericDecimalStr(scale=2), nullable=False, default="0.00")


class RuleProfileORM(Base):
    __tablename__ = "rule_profiles"
    __table_args__ = {"schema": "retail"}

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_type = Column(String(48), nullable=False, index=True)
    name = Column(String(96), nullable=False)
    config_json = Column(Text, nullable=False, default="{}")
    is_active = Column(Boolean, nullable=False, default=True)
    updated_by = Column(String(64), nullable=False, default="system")
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class SavedViewORM(Base):
    __tablename__ = "saved_views"
    __table_args__ = {"schema": "retail"}

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(96), nullable=False)
    page_key = Column(String(32), nullable=False)  # overview | online | member_structure | member_assets
    owner_username = Column(String(64), nullable=False, index=True)
    is_shared = Column(Boolean, nullable=False, default=False)
    view_spec_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


class AiReportORM(Base):
    __tablename__ = "ai_reports"
    __table_args__ = {"schema": "retail"}

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(64), nullable=False, index=True)
    rule_hash = Column(String(64), nullable=False)
    filter_hash = Column(String(64), nullable=False)
    facts_json = Column(Text, nullable=False, default="{}")
    anomalies_json = Column(Text, nullable=False, default="[]")
    summary_markdown = Column(Text, nullable=False, default="")
    model_name = Column(String(96), nullable=False, default="")
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    cost_rmb = Column(PgNumericDecimalStr(scale=4), nullable=True)
    created_by = Column(String(64), nullable=False, default="system")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


def init_database(engine: Engine) -> None:
    """在目标引擎上幂等初始化 schema 与全部 12 张表。"""
    for schema_name in PG_SCHEMAS:
        ensure_schema_exists(engine, schema_name)
    Base.metadata.create_all(engine)
