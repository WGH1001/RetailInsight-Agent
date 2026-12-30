# -*- coding: utf-8 -*-
"""R03 · 确定性 24 表物化流水线（原始不可变快照 -> 原子分子/分母事实表，全程 Decimal 精算）。"""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import gc
import hashlib
import json
from pathlib import Path
import re
import threading
from typing import Any, Iterator, Mapping

from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.db_models import (
    DatasetFileORM,
    DatasetVersionORM,
    DimStoreORM,
    FactMemberSegmentORM,
    FactStoreDailySalesORM,
    FactStoreMonthlyORM,
)
from core.parsers import ParsedReportResult, parse_report_file, verify_batch_reconciliation
from core.parsers.models import WAN_TO_YUAN
from core.parsers.pos_ec import CORE_INVITE_TASK_NAMES
from core.settings import AppSettings
from core.time_utils import format_cn_iso, now_cn

ZERO = Decimal("0.00")
Q2 = Decimal("0.01")
KNOWN_BRANDS = frozenset({"K", "N", "L", "R", "E", "C", "X", "M"})
CARD_TIERS = ("黑金卡", "金卡", "银卡", "积分卡")
DURATION_KEYS = ("6A", "6B", "6C", "invalid_400plus")

_CLOSED_SUFFIX_RE = re.compile(r"(?:[-－—]撤|[（(]撤[)）])$")
_VERSION_LOCKS_GUARD = threading.Lock()
_VERSION_LOCKS: dict[str, threading.Lock] = {}


def _get_version_lock(lock_id: str) -> threading.Lock:
    with _VERSION_LOCKS_GUARD:
        lk = _VERSION_LOCKS.get(lock_id)
        if lk is None:
            lk = threading.Lock()
            _VERSION_LOCKS[lock_id] = lk
        return lk


def _pg_advisory_key(namespace: str, key: str) -> int:
    digest = hashlib.blake2b(f"{namespace}:{key}".encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, byteorder="big", signed=True)


class EtlError(RuntimeError):
    """ETL 物化失败。"""


@dataclass(frozen=True)
class MaterializeResult:
    version_id: str
    store_count: int
    daily_row_count: int
    segment_row_count: int
    parsed_report_count: int
    already_materialized: bool = False


def _q2_str(val: Decimal) -> str:
    return str(val.quantize(Q2, rounding=ROUND_HALF_UP))


def _round_int(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _normalize_biz_type(raw: str) -> str:
    txt = (raw or "").strip()
    if "购物中心" in txt:
        return "购物中心"
    if "百货" in txt:
        return "百货"
    if "奥特莱斯" in txt or "奥莱" in txt:
        return "奥特莱斯"
    return "其它"


def _normalize_team_line(team_name: str) -> str:
    txt = (team_name or "").strip().upper()
    if not txt:
        return ""
    if "KR" in txt:
        return "KR"
    if "XCE" in txt or "XCEM" in txt:
        return "XCEM"
    if "N组" in txt or txt.endswith("N"):
        return "N"
    return ""


def _extract_raw_brand(store_name: str, combo_type: str = "", fallback_brand: str = "") -> str:
    clean = _CLOSED_SUFFIX_RE.sub("", (store_name or "").strip()).strip()
    if clean.endswith("M所") or "M所" in (combo_type or ""):
        return "M"
    if clean:
        last = clean[-1].upper()
        prev = clean[-2] if len(clean) >= 2 else ""
        if last in KNOWN_BRANDS and not ("A" <= prev.upper() <= "Z"):
            return last
    ct = (combo_type or "").strip().upper()
    if ct:
        if ct.startswith("M所") or ct.startswith("M"):
            return "M"
        if ct[0] in KNOWN_BRANDS:
            return ct[0]
    fb = (fallback_brand or "").strip().upper()
    if fb in KNOWN_BRANDS:
        return fb
    return "其它"


def _rate_to_fraction(rate: Decimal | None) -> Decimal:
    if rate is None or rate <= Decimal("0"):
        return Decimal("0")
    if rate > Decimal("1"):
        return rate / Decimal("100")
    return rate


class RetailEtlPipeline:
    """将快照版本中的 24 份标准报表确定性物化至维表与基础分子/分母事实表。"""

    def __init__(self, *, engine: Engine, settings: AppSettings) -> None:
        self.engine = engine
        self.settings = settings

    @contextmanager
    def _acquire_version_lock(self, lock_id: str) -> Iterator[None]:
        """按 version_id 维度加进程内互斥锁，并在 PostgreSQL 下叠加会话级 pg_advisory_lock 防止多 Worker 并发重复物化。"""
        local_lock = _get_version_lock(lock_id)
        local_lock.acquire()
        pg_conn = None
        pg_key = _pg_advisory_key("retailinsight_etl", lock_id)
        try:
            if self.engine.dialect.name == "postgresql":
                pg_conn = self.engine.connect()
                pg_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": pg_key})
                pg_conn.commit()
            yield
        finally:
            if pg_conn is not None:
                try:
                    pg_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": pg_key})
                    pg_conn.commit()
                except Exception:
                    pass
                finally:
                    pg_conn.close()
            local_lock.release()

    def _get_existing_materialized_result(self, session: Session, version_id: str) -> MaterializeResult | None:
        existing_stores = int(
            session.execute(
                select(func.count()).select_from(DimStoreORM).where(DimStoreORM.version_id == version_id)
            ).scalar_one()
            or 0
        )
        if existing_stores <= 0:
            return None
        existing_daily = int(
            session.execute(
                select(func.count())
                .select_from(FactStoreDailySalesORM)
                .where(FactStoreDailySalesORM.version_id == version_id)
            ).scalar_one()
            or 0
        )
        existing_seg = int(
            session.execute(
                select(func.count())
                .select_from(FactMemberSegmentORM)
                .where(FactMemberSegmentORM.version_id == version_id)
            ).scalar_one()
            or 0
        )
        return MaterializeResult(
            version_id=version_id,
            store_count=existing_stores,
            daily_row_count=existing_daily,
            segment_row_count=existing_seg,
            parsed_report_count=0,
            already_materialized=True,
        )

    def is_materialized(self, version_id: str) -> bool:
        with Session(self.engine) as session:
            cnt = session.execute(
                select(func.count()).select_from(DimStoreORM).where(DimStoreORM.version_id == version_id)
            ).scalar_one()
            return int(cnt or 0) > 0

    def ensure_coupon_4411_materialized(self, version_id: str) -> int:
        """为旧已物化快照按需快速补刷 bi_4411_current 券核销切片（复用主物化锁键、写前清理防唯一键冲突、标记已核查避免空表反复读盘）。"""
        with Session(self.engine) as session:
            ver_fast = session.execute(
                select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
            ).scalar_one_or_none()
            if ver_fast is None:
                return 0
            recon_fast = json.loads(ver_fast.reconciliation_json or "{}")
            if recon_fast.get("coupon_4411_checked") is True:
                return 0
            existing_cnt = int(
                session.execute(
                    select(func.count())
                    .select_from(FactMemberSegmentORM)
                    .where(
                        FactMemberSegmentORM.version_id == version_id,
                        FactMemberSegmentORM.segment_type == "coupon_4411",
                    )
                ).scalar_one()
                or 0
            )
            if existing_cnt > 0:
                return 0

        # 复用主物化锁键 version_id，确保与 materialize_version / 版本删除严格互斥
        with self._acquire_version_lock(version_id):
            with Session(self.engine) as session:
                ver = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
                if ver is None:
                    return 0
                recon = json.loads(ver.reconciliation_json or "{}")
                if recon.get("coupon_4411_checked") is True:
                    return 0
                existing_cnt = int(
                    session.execute(
                        select(func.count())
                        .select_from(FactMemberSegmentORM)
                        .where(
                            FactMemberSegmentORM.version_id == version_id,
                            FactMemberSegmentORM.segment_type == "coupon_4411",
                        )
                    ).scalar_one()
                    or 0
                )
                if existing_cnt > 0:
                    recon["coupon_4411_checked"] = True
                    ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
                    session.commit()
                    return 0
                f_row = session.execute(
                    select(DatasetFileORM).where(
                        DatasetFileORM.version_id == version_id,
                        DatasetFileORM.report_key == "bi_4411_current",
                        DatasetFileORM.parse_status == "ok",
                    )
                ).scalar_one_or_none()
                if f_row is None:
                    recon["coupon_4411_checked"] = True
                    ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
                    session.commit()
                    return 0
                fpath = Path(ver.snapshot_dir) / f_row.filename
                if not fpath.is_file():
                    recon["coupon_4411_checked"] = True
                    ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
                    session.commit()
                    return 0
                dim_stores = set(
                    session.execute(
                        select(DimStoreORM.store_name).where(DimStoreORM.version_id == version_id)
                    ).scalars().all()
                )
                area_code = ver.area_code or self.settings.default_area_code

            parsed_4411 = parse_report_file(
                "bi_4411_current",
                fpath,
                pii_salt=self.settings.pii_hash_salt,
                target_region=self.settings.default_region_name,
                area_code=area_code,
            )
            agg: dict[tuple[str, str], dict[str, Any]] = {}
            for rec in parsed_4411.records:
                st = (rec.get("store_name") or "").strip()
                if not st or (dim_stores and st not in dim_stores):
                    continue
                cat = (str(rec.get("coupon_category") or "").strip() or "未分类券")[:32]
                k = (st, cat)
                if k not in agg:
                    agg[k] = {
                        "member_cnt": 0,
                        "buyer_cnt": 0,
                        "contrib_yuan": Decimal("0"),
                        "prior_member_cnt": 0,
                        "prior_buyer_cnt": 0,
                        "prior_contrib_yuan": Decimal("0"),
                    }
                b = agg[k]
                b["member_cnt"] += int(rec.get("redeemed_cnt") or 0)
                b["buyer_cnt"] += _round_int(rec["coupon_amount_wan"] * Decimal("1000000"))
                b["contrib_yuan"] += rec["driven_sales_wan"] * WAN_TO_YUAN
                b["prior_member_cnt"] += int(rec.get("prior_redeemed_cnt") or 0)
                b["prior_buyer_cnt"] += _round_int(rec["prior_coupon_amount_wan"] * Decimal("1000000"))
                b["prior_contrib_yuan"] += rec["prior_driven_sales_wan"] * WAN_TO_YUAN

            orms: list[FactMemberSegmentORM] = []
            for (st, cat), v in sorted(agg.items()):
                if (
                    v["member_cnt"] == 0
                    and v["buyer_cnt"] == 0
                    and v["prior_member_cnt"] == 0
                    and v["prior_buyer_cnt"] == 0
                    and v["contrib_yuan"] == Decimal("0")
                    and v["prior_contrib_yuan"] == Decimal("0")
                ):
                    continue
                orms.append(
                    FactMemberSegmentORM(
                        version_id=version_id,
                        store_name=st,
                        segment_type="coupon_4411",
                        segment_key=cat,
                        member_cnt=int(v["member_cnt"]),
                        buyer_cnt=int(v["buyer_cnt"]),
                        contrib_yuan=_q2_str(v["contrib_yuan"]),
                        prior_member_cnt=int(v["prior_member_cnt"]),
                        prior_buyer_cnt=int(v["prior_buyer_cnt"]),
                        prior_contrib_yuan=_q2_str(v["prior_contrib_yuan"]),
                    )
                )
            with Session(self.engine) as session:
                session.execute(
                    delete(FactMemberSegmentORM).where(
                        FactMemberSegmentORM.version_id == version_id,
                        FactMemberSegmentORM.segment_type == "coupon_4411",
                    )
                )
                if orms:
                    session.add_all(orms)
                ver_upd = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
                if ver_upd is not None:
                    recon_upd = json.loads(ver_upd.reconciliation_json or "{}")
                    recon_upd["coupon_4411_checked"] = True
                    if orms:
                        recon_upd["materialized_at"] = format_cn_iso(now_cn())
                    ver_upd.reconciliation_json = json.dumps(recon_upd, ensure_ascii=False)
                session.commit()
            return len(orms)

    def ensure_coupon_4409_materialized(self, version_id: str) -> int:
        """按需补刷 bi_4409_current 券发放与核销切片（复用 version_id 主锁与 checked 标记防重复扫盘，零表结构变更）。"""
        with Session(self.engine) as session:
            ver_fast = session.execute(
                select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
            ).scalar_one_or_none()
            if ver_fast is None:
                return 0
            recon_fast = json.loads(ver_fast.reconciliation_json or "{}")
            if recon_fast.get("coupon_4409_checked") is True:
                return 0
            existing_cnt = int(
                session.execute(
                    select(func.count())
                    .select_from(FactMemberSegmentORM)
                    .where(
                        FactMemberSegmentORM.version_id == version_id,
                        FactMemberSegmentORM.segment_type == "coupon_4409",
                    )
                ).scalar_one()
                or 0
            )
            if existing_cnt > 0:
                return 0

        with self._acquire_version_lock(version_id):
            with Session(self.engine) as session:
                ver = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
                if ver is None:
                    return 0
                recon = json.loads(ver.reconciliation_json or "{}")
                if recon.get("coupon_4409_checked") is True:
                    return 0
                existing_cnt = int(
                    session.execute(
                        select(func.count())
                        .select_from(FactMemberSegmentORM)
                        .where(
                            FactMemberSegmentORM.version_id == version_id,
                            FactMemberSegmentORM.segment_type == "coupon_4409",
                        )
                    ).scalar_one()
                    or 0
                )
                if existing_cnt > 0:
                    recon["coupon_4409_checked"] = True
                    ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
                    session.commit()
                    return 0
                f_row = session.execute(
                    select(DatasetFileORM).where(
                        DatasetFileORM.version_id == version_id,
                        DatasetFileORM.report_key == "bi_4409_current",
                        DatasetFileORM.parse_status == "ok",
                    )
                ).scalar_one_or_none()
                if f_row is None:
                    recon["coupon_4409_checked"] = True
                    ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
                    session.commit()
                    return 0
                fpath = Path(ver.snapshot_dir) / f_row.filename
                if not fpath.is_file():
                    recon["coupon_4409_checked"] = True
                    ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
                    session.commit()
                    return 0
                dim_stores = set(
                    session.execute(
                        select(DimStoreORM.store_name).where(DimStoreORM.version_id == version_id)
                    ).scalars().all()
                )
                area_code = ver.area_code or self.settings.default_area_code

            parsed_4409 = parse_report_file(
                "bi_4409_current",
                fpath,
                pii_salt=self.settings.pii_hash_salt,
                target_region=self.settings.default_region_name,
                area_code=area_code,
            )
            agg_cnt: dict[tuple[str, str], dict[str, Any]] = {}
            agg_amt: dict[tuple[str, str], dict[str, Decimal]] = {}
            for rec in parsed_4409.records:
                st = (rec.get("store_name") or "").strip()
                if not st or (dim_stores and st not in dim_stores):
                    continue
                cat = (str(rec.get("coupon_category") or "").strip() or "未分类券")[:32]
                k = (st, cat)
                if k not in agg_cnt:
                    agg_cnt[k] = {
                        "member_cnt": 0,
                        "buyer_cnt": 0,
                        "contrib_yuan": Decimal("0"),
                        "prior_member_cnt": 0,
                        "prior_buyer_cnt": 0,
                        "prior_contrib_yuan": Decimal("0"),
                    }
                    agg_amt[k] = {
                        "coupon_yuan": Decimal("0"),
                        "issued_yuan": Decimal("0"),
                    }
                b = agg_cnt[k]
                b["member_cnt"] += int(rec.get("issued_cnt") or 0)
                b["buyer_cnt"] += int(rec.get("redeemed_cnt") or 0)
                b["contrib_yuan"] += rec["driven_sales_wan"] * WAN_TO_YUAN
                b["prior_member_cnt"] += int(rec.get("prior_issued_cnt") or 0)
                b["prior_buyer_cnt"] += int(rec.get("prior_redeemed_cnt") or 0)
                b["prior_contrib_yuan"] += rec["prior_driven_sales_wan"] * WAN_TO_YUAN
                agg_amt[k]["coupon_yuan"] += rec["coupon_amount_wan"] * WAN_TO_YUAN
                agg_amt[k]["issued_yuan"] += rec["issued_amount_wan"] * WAN_TO_YUAN

            orms: list[FactMemberSegmentORM] = []
            for (st, cat), v in sorted(agg_cnt.items()):
                a = agg_amt[(st, cat)]
                has_cnt = any(
                    (
                        v["member_cnt"],
                        v["buyer_cnt"],
                        v["prior_member_cnt"],
                        v["prior_buyer_cnt"],
                    )
                ) or v["contrib_yuan"] != Decimal("0") or v["prior_contrib_yuan"] != Decimal("0")
                if has_cnt:
                    orms.append(
                        FactMemberSegmentORM(
                            version_id=version_id,
                            store_name=st,
                            segment_type="coupon_4409",
                            segment_key=cat,
                            member_cnt=int(v["member_cnt"]),
                            buyer_cnt=int(v["buyer_cnt"]),
                            contrib_yuan=_q2_str(v["contrib_yuan"]),
                            prior_member_cnt=int(v["prior_member_cnt"]),
                            prior_buyer_cnt=int(v["prior_buyer_cnt"]),
                            prior_contrib_yuan=_q2_str(v["prior_contrib_yuan"]),
                        )
                    )
                if a["coupon_yuan"] != Decimal("0") or a["issued_yuan"] != Decimal("0"):
                    orms.append(
                        FactMemberSegmentORM(
                            version_id=version_id,
                            store_name=st,
                            segment_type="coupon_4409_amt",
                            segment_key=cat,
                            member_cnt=0,
                            buyer_cnt=0,
                            contrib_yuan=_q2_str(a["coupon_yuan"]),
                            prior_member_cnt=0,
                            prior_buyer_cnt=0,
                            prior_contrib_yuan=_q2_str(a["issued_yuan"]),
                        )
                    )

            with Session(self.engine) as session:
                session.execute(
                    delete(FactMemberSegmentORM).where(
                        FactMemberSegmentORM.version_id == version_id,
                        FactMemberSegmentORM.segment_type.in_(("coupon_4409", "coupon_4409_amt")),
                    )
                )
                if orms:
                    session.add_all(orms)
                ver_upd = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
                if ver_upd is not None:
                    recon_upd = json.loads(ver_upd.reconciliation_json or "{}")
                    recon_upd["coupon_4409_checked"] = True
                    if orms:
                        recon_upd["materialized_at"] = format_cn_iso(now_cn())
                    ver_upd.reconciliation_json = json.dumps(recon_upd, ensure_ascii=False)
                session.commit()
            return len(orms)

    def materialize_version(
        self,
        version_id: str,
        *,
        parsed_reports: Mapping[str, ParsedReportResult] | None = None,
        force: bool = False,
    ) -> MaterializeResult:
        # 锁前快速路径：常规读请求命中已物化版本直接返回，零锁竞争
        if not force:
            with Session(self.engine) as session:
                ver = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
                if ver is None:
                    raise EtlError(f"Dataset version not found: {version_id}")
                fast_res = self._get_existing_materialized_result(session, version_id)
                if fast_res is not None:
                    return fast_res

        with self._acquire_version_lock(version_id):
            with Session(self.engine) as session:
                ver = session.execute(
                    select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
                ).scalar_one_or_none()
                if ver is None:
                    raise EtlError(f"Dataset version not found: {version_id}")
                # Double-check：拿锁后再次核验是否已被并发请求/另一 Worker 完成物化
                if not force:
                    existing_res = self._get_existing_materialized_result(session, version_id)
                    if existing_res is not None:
                        return existing_res

                file_rows = session.execute(
                    select(DatasetFileORM).where(
                        DatasetFileORM.version_id == version_id,
                        DatasetFileORM.parse_status == "ok",
                    )
                ).scalars().all()
                snapshot_dir = Path(ver.snapshot_dir)
                area_code = ver.area_code or self.settings.default_area_code

            parsed_internally = parsed_reports is None
            parsed: dict[str, ParsedReportResult] = {}
            try:
                if parsed_reports is not None:
                    parsed = dict(parsed_reports)
                else:
                    for f_row in file_rows:
                        fpath = snapshot_dir / f_row.filename
                        if not fpath.is_file():
                            continue
                        parsed[f_row.report_key] = parse_report_file(
                            f_row.report_key,
                            fpath,
                            pii_salt=self.settings.pii_hash_salt,
                            target_region=self.settings.default_region_name,
                            area_code=area_code,
                        )

                if not parsed:
                    raise EtlError(f"No parsed reports available to materialize for version {version_id}")

                return self._write_facts(version_id=version_id, parsed=parsed, force=force)
            finally:
                if parsed_internally and parsed:
                    parsed.clear()
                    gc.collect()

    def _write_facts(
        self,
        *,
        version_id: str,
        parsed: Mapping[str, ParsedReportResult],
        force: bool = False,
    ) -> MaterializeResult:
        # 1. 收集全量门店索引与基础属性
        dim_meta: dict[str, dict[str, Any]] = {}

        def _ensure_store(name: str) -> dict[str, Any]:
            clean = (name or "").strip()
            if clean not in dim_meta:
                dim_meta[clean] = {
                    "store_name": clean,
                    "store_code": "",
                    "supervisor": "",
                    "line_name": "",
                    "raw_brand": "",
                    "combo_type": "",
                    "biz_type": "",
                    "store_level": "",
                    "is_closed": "撤" in clean,
                }
            return dim_meta[clean]

        # 月度事实累加桶（Decimal 元 / 整型，严禁浮点）
        m_dec: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: Decimal("0")))
        m_int: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

        # 每日销售桶 (period_type, sale_date, store_name, channel_group) -> [Decimal yuan, int qty]
        daily_agg: dict[tuple[str, str, str, str], list[Any]] = {}

        # 会员与细分切片桶 (store_name, segment_type, segment_key) -> dict
        seg_agg: dict[tuple[str, str, str], dict[str, Any]] = {}

        def _seg(store: str, seg_type: str, seg_key: str) -> dict[str, Any]:
            k = (store, seg_type, seg_key)
            if k not in seg_agg:
                seg_agg[k] = {
                    "member_cnt": 0,
                    "buyer_cnt": 0,
                    "contrib_yuan": Decimal("0"),
                    "prior_member_cnt": 0,
                    "prior_buyer_cnt": 0,
                    "prior_contrib_yuan": Decimal("0"),
                }
            return seg_agg[k]

        # --------------------------------------------------------------
        # A. 2101 店铺明细（主维度 + 目标 + 当期/同期 2101 销售）
        # --------------------------------------------------------------
        has_2101_store = "bi_2101_store_current" in parsed
        if has_2101_store:
            for rec in parsed["bi_2101_store_current"].records:
                st = rec["store_name"]
                d = _ensure_store(st)
                if rec.get("store_code"):
                    d["store_code"] = rec["store_code"]
                if rec.get("supervisor"):
                    d["supervisor"] = rec["supervisor"]
                if rec.get("team_name"):
                    d["line_name"] = _normalize_team_line(rec["team_name"])
                if rec.get("combo_type"):
                    d["combo_type"] = rec["combo_type"]
                if rec.get("biz_type"):
                    d["biz_type"] = _normalize_biz_type(rec["biz_type"])
                if rec.get("store_level"):
                    d["store_level"] = rec["store_level"]
                m_dec[st]["target_yuan"] += rec["target_yuan"]
                m_dec[st]["sales_yuan"] += rec["sales_yuan"]
                m_dec[st]["prior_2101_yuan"] += rec["prior_yuan"]

        # --------------------------------------------------------------
        # B. 2106 当期 / 同期（全渠道每日销售 + 双商城拆解 + 维度补全）
        # --------------------------------------------------------------
        if "bi_2106_current" in parsed:
            sales_2106_by_store: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
            for rec in parsed["bi_2106_current"].records:
                st = rec["store_name"]
                d = _ensure_store(st)
                if not d["supervisor"] and rec.get("supervisor"):
                    d["supervisor"] = rec["supervisor"]
                if not d["line_name"] and rec.get("team_name"):
                    d["line_name"] = _normalize_team_line(rec["team_name"])
                if not d["biz_type"] and rec.get("biz_type"):
                    d["biz_type"] = _normalize_biz_type(rec["biz_type"])
                if not d["raw_brand"] and rec.get("sub_brand_code"):
                    d["raw_brand"] = rec["sub_brand_code"]

                amt: Decimal = rec["sales_yuan"]
                qty: int = int(rec["sales_qty"])
                ch: str = rec["channel_group"]
                dt: str = rec["sale_date"]

                sales_2106_by_store[st] += amt
                if dt:
                    dk = ("current", dt, st, ch)
                    if dk not in daily_agg:
                        daily_agg[dk] = [Decimal("0"), 0]
                    daily_agg[dk][0] += amt
                    daily_agg[dk][1] += qty

                if ch == "eeka_mall":
                    m_dec[st]["eeka_mall_sales_yuan"] += amt
                    m_int[st]["eeka_mall_qty"] += qty
                elif ch == "brand_mall":
                    m_dec[st]["brand_mall_sales_yuan"] += amt
                    m_int[st]["brand_mall_qty"] += qty

            if not has_2101_store:
                for st, amt in sales_2106_by_store.items():
                    m_dec[st]["sales_yuan"] += amt

        if "bi_2106_prior" in parsed:
            for rec in parsed["bi_2106_prior"].records:
                st = rec["store_name"]
                _ensure_store(st)
                amt = rec["sales_yuan"]
                qty = int(rec["sales_qty"])
                ch = rec["channel_group"]
                dt = rec["sale_date"]
                if dt:
                    dk = ("prior", dt, st, ch)
                    if dk not in daily_agg:
                        daily_agg[dk] = [Decimal("0"), 0]
                    daily_agg[dk][0] += amt
                    daily_agg[dk][1] += qty
                if ch in ("eeka_mall", "brand_mall"):
                    m_dec[st]["prior_mall_sales_yuan"] += amt

        # --------------------------------------------------------------
        # C. 4204 门店行为（单数、件数、大单、一单四、新老客、4204 同期）
        # --------------------------------------------------------------
        if "bi_4204_current" in parsed:
            for rec in parsed["bi_4204_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                if not has_2101_store and m_dec[st]["target_yuan"] == Decimal("0"):
                    m_dec[st]["target_yuan"] += rec["target_yuan"]
                m_dec[st]["prior_4204_yuan"] += rec["prior_sales_yuan"]
                orders = int(rec["orders_cnt"])
                p_orders = int(rec["prior_orders_cnt"])
                m_int[st]["orders_cnt"] += orders
                m_int[st]["prior_orders_cnt"] += p_orders
                m_int[st]["units_cnt"] += int(rec["units_cnt"])
                m_int[st]["prior_units_cnt"] += int(rec["prior_units_cnt"])
                m_int[st]["big_order_cnt"] += int(rec["big_order_cnt"])
                m_int[st]["prior_big_order_cnt"] += int(rec["prior_big_order_cnt"])
                m_int[st]["four_plus_order_cnt"] += _round_int(
                    Decimal(orders) * _rate_to_fraction(rec.get("four_plus_rate"))
                )
                m_int[st]["prior_four_plus_order_cnt"] += _round_int(
                    Decimal(p_orders) * _rate_to_fraction(rec.get("prior_four_plus_rate"))
                )
                m_dec[st]["new_cust_sales_yuan"] += rec["new_cust_sales_yuan"]
                m_dec[st]["prior_new_cust_sales_yuan"] += rec["prior_new_cust_sales_yuan"]
                m_dec[st]["old_cust_sales_yuan"] += rec["old_cust_sales_yuan"]
                m_dec[st]["prior_old_cust_sales_yuan"] += rec["prior_old_cust_sales_yuan"]

        # --------------------------------------------------------------
        # D. 4105 企微拉新 + EC 朋友圈 / 群发 / 邀约任务（全量 13 类落切片）
        # --------------------------------------------------------------
        if "bi_4105_current" in parsed:
            for rec in parsed["bi_4105_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                m_int[st]["new_member_paid_cnt"] += int(rec["new_member_paid_cnt"])
                m_int[st]["wecom_added_cum_cnt"] += int(rec["wecom_added_cum_cnt"])
                m_int[st]["wecom_added_period_cnt"] += int(rec["wecom_added_period_cnt"])

        if "bi_4112_current" in parsed:
            for rec in parsed["bi_4112_current"].records:
                st = rec["store_name"]
                if st in dim_meta and not dim_meta[st]["supervisor"] and rec.get("supervisor"):
                    dim_meta[st]["supervisor"] = rec["supervisor"]

        if "ec_moment_current" in parsed:
            for rec in parsed["ec_moment_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                if rec["is_eligible"]:
                    m_int[st]["ec_moment_target_cnt"] += 1
                if rec["is_sent"]:
                    m_int[st]["ec_moment_done_cnt"] += 1

        if "ec_chat_current" in parsed:
            for rec in parsed["ec_chat_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                if rec["is_eligible"]:
                    m_int[st]["ec_chat_target_cnt"] += 1
                if rec["is_sent"]:
                    m_int[st]["ec_chat_done_cnt"] += 1

        ec_all_task_names: set[str] = set()
        if "ec_task_store_current" in parsed:
            for rec in parsed["ec_task_store_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                tname = str(rec["task_name"] or "").strip()
                if not tname:
                    continue
                tkey = tname[:32]
                ec_all_task_names.add(tkey)
                sb = _seg(st, "ec_invite_task", tkey)
                sb["member_cnt"] += int(rec["target_cnt"])
                sb["buyer_cnt"] += int(rec["maintained_cnt"])
                sb["contrib_yuan"] += rec["repurchase_amt_yuan"]
                if tname in CORE_INVITE_TASK_NAMES:
                    m_int[st]["ec_invite_target_cnt"] += int(rec["target_cnt"])
                    m_int[st]["ec_invite_done_cnt"] += int(rec["maintained_cnt"])

        # --------------------------------------------------------------
        # E. 4104 全量会员与生日 + 4113 当/同期卡级消费 + 4302 消费时长与回购
        # --------------------------------------------------------------
        if "bi_4104_current" in parsed:
            r4104 = parsed["bi_4104_current"]
            for rec in r4104.records:
                st = rec["store_name"]
                if not st:
                    continue
                d = _ensure_store(st)
                if not d["supervisor"] and rec.get("supervisor"):
                    d["supervisor"] = rec["supervisor"]
                tier = rec["card_tier"]
                if tier in CARD_TIERS:
                    _seg(st, "card_tier", tier)["member_cnt"] += int(rec["member_cnt"])
            for rec in r4104.extra_tables.get("birthday", ()):
                st = rec["store_name"]
                if not st or not rec.get("is_birthday_month"):
                    continue
                d = _ensure_store(st)
                if not d["supervisor"] and rec.get("supervisor"):
                    d["supervisor"] = rec["supervisor"]
                _seg(st, "birthday", "4104_all")["member_cnt"] += int(rec["member_cnt"])

        if "bi_4113_current" in parsed:
            for rec in parsed["bi_4113_current"].records:
                st = rec["store_name"]
                d = _ensure_store(st)
                if not d["supervisor"] and rec.get("supervisor"):
                    d["supervisor"] = rec["supervisor"]
                if not d["raw_brand"] and rec.get("brand_code"):
                    d["raw_brand"] = rec["brand_code"]
                tier = rec["card_tier"]
                if tier in CARD_TIERS:
                    sb = _seg(st, "card_tier", tier)
                    amt = rec["sales_yuan"]
                    sb["contrib_yuan"] += amt
                    if amt > Decimal("0"):
                        sb["buyer_cnt"] += 1

        if "bi_4113_prior" in parsed:
            for rec in parsed["bi_4113_prior"].records:
                st = rec["store_name"]
                _ensure_store(st)
                tier = rec["card_tier"]
                if tier in CARD_TIERS:
                    sb = _seg(st, "card_tier", tier)
                    amt = rec["sales_yuan"]
                    sb["prior_contrib_yuan"] += amt
                    if amt > Decimal("0"):
                        sb["prior_buyer_cnt"] += 1

        if "bi_4302_current" in parsed:
            for rec in parsed["bi_4302_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                gp = _seg(st, "gold_plus", "all")
                gp["member_cnt"] += int(rec["gold_plus_base"])
                gp["buyer_cnt"] += int(rec["gold_plus_buy"])
                gp["contrib_yuan"] += rec["gold_plus_amt_yuan"]

                bd = _seg(st, "birthday", "4302_active_dormant")
                bd["member_cnt"] += int(rec["birthday_base"])
                bd["buyer_cnt"] += int(rec["birthday_buy"])
                bd["contrib_yuan"] += rec["birthday_amt_yuan"]

                for dk in DURATION_KEYS:
                    db = _seg(st, "duration", dk)
                    db["member_cnt"] += int(rec[f"{dk}_base"])
                    db["buyer_cnt"] += int(rec[f"{dk}_buy"])
                    db["contrib_yuan"] += rec[f"{dk}_amt_yuan"]

        if "bi_4302_prior" in parsed:
            for rec in parsed["bi_4302_prior"].records:
                st = rec["store_name"]
                _ensure_store(st)
                gp = _seg(st, "gold_plus", "all")
                gp["prior_member_cnt"] += int(rec["gold_plus_base"])
                gp["prior_buyer_cnt"] += int(rec["gold_plus_buy"])
                gp["prior_contrib_yuan"] += rec["gold_plus_amt_yuan"]

                bd = _seg(st, "birthday", "4302_active_dormant")
                bd["prior_member_cnt"] += int(rec["birthday_base"])
                bd["prior_buyer_cnt"] += int(rec["birthday_buy"])
                bd["prior_contrib_yuan"] += rec["birthday_amt_yuan"]

                for dk in DURATION_KEYS:
                    db = _seg(st, "duration", dk)
                    db["prior_member_cnt"] += int(rec[f"{dk}_base"])
                    db["prior_buyer_cnt"] += int(rec[f"{dk}_buy"])
                    db["prior_contrib_yuan"] += rec[f"{dk}_amt_yuan"]

        # --------------------------------------------------------------
        # F. 4404 储值充值/余额/CS卡 + POS 提货 + 4115 积分 + 4406/4407 礼品核销
        # --------------------------------------------------------------
        if "bi_4404_current" in parsed:
            r4404 = parsed["bi_4404_current"]
            for rec in r4404.records:
                st = rec["store_name"]
                _ensure_store(st)
                m_dec[st]["recharge_principal_yuan"] += rec["discount_principal_yuan"] + rec["principal_yuan"]
                m_dec[st]["recharge_prior_yuan"] += rec["prior_principal_yuan"]
            for rec in r4404.extra_tables.get("balance_by_member", ()):
                if rec.get("is_void"):
                    continue
                st = rec["store_name"]
                _ensure_store(st)
                m_dec[st]["stored_balance_yuan"] += rec["principal_balance_yuan"]
            for rec in r4404.extra_tables.get("cs_consumption", ()):
                st = rec["store_name"]
                _ensure_store(st)
                m_dec[st]["pickup_cs_yuan"] += -rec["principal_change_yuan"]

        if "pos_recharge_current" in parsed:
            for rec in parsed["pos_recharge_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                m_dec[st]["pickup_pos_yuan"] += rec["pickup_yuan"]

        if "bi_4115_current" in parsed:
            r4115 = parsed["bi_4115_current"]
            for rec in r4115.records:
                st = rec["store_name"]
                if not st:
                    continue
                _ensure_store(st)
                m_int[st]["points_gain"] += int(rec["points"])
            for rec in r4115.extra_tables.get("points_deduct", ()):
                st = rec["store_name"]
                if not st:
                    continue
                _ensure_store(st)
                pts = int(rec["points"])
                m_int[st]["points_total_deduct"] += pts
                if rec.get("is_consumption_use"):
                    m_int[st]["points_used"] += pts

        if "bi_4406_current" in parsed:
            for rec in parsed["bi_4406_current"].records:
                st = rec["store_name"]
                d = _ensure_store(st)
                if not d["supervisor"] and rec.get("supervisor"):
                    d["supervisor"] = rec["supervisor"]
                if not d["store_level"] and rec.get("store_level"):
                    d["store_level"] = rec["store_level"]
                m_int[st]["gift_opening_stock"] += int(rec["opening_stock"])
                m_int[st]["gift_closing_stock"] += int(rec["closing_stock"])
                m_int[st]["gift_redeemed_cnt"] += int(rec["redeemed_cnt"])
                m_int[st]["gift_order_cnt"] += int(rec["gift_order_cnt"])
                m_dec[st]["gift_driven_sales_yuan"] += rec["driven_sales_yuan"]
                _seg(st, "gift_4407", "all")["prior_member_cnt"] += int(rec["store_net_order_cnt"])

        if "bi_4407_current" in parsed:
            for rec in parsed["bi_4407_current"].records:
                st = rec["store_name"]
                _ensure_store(st)
                if not rec.get("has_gift"):
                    continue
                ga = _seg(st, "gift_4407", "all")
                ga["member_cnt"] += 1
                if rec.get("has_purchase"):
                    ga["buyer_cnt"] += 1
                ga["contrib_yuan"] += rec["driven_sales_yuan"]
                if rec.get("is_gold_plus"):
                    gg = _seg(st, "gift_4407", "gold_plus")
                    gg["member_cnt"] += 1
                    if rec.get("has_purchase"):
                        gg["buyer_cnt"] += 1
                    gg["contrib_yuan"] += rec["driven_sales_yuan"]

        if "bi_4411_current" in parsed:
            for rec in parsed["bi_4411_current"].records:
                st = (rec.get("store_name") or "").strip()
                if not st:
                    continue
                _ensure_store(st)
                cat = (str(rec.get("coupon_category") or "").strip() or "未分类券")[:32]
                cb = _seg(st, "coupon_4411", cat)
                cb["member_cnt"] += int(rec.get("redeemed_cnt") or 0)
                cb["buyer_cnt"] += _round_int(rec["coupon_amount_wan"] * Decimal("1000000"))
                cb["contrib_yuan"] += rec["driven_sales_wan"] * WAN_TO_YUAN
                cb["prior_member_cnt"] += int(rec.get("prior_redeemed_cnt") or 0)
                cb["prior_buyer_cnt"] += _round_int(rec["prior_coupon_amount_wan"] * Decimal("1000000"))
                cb["prior_contrib_yuan"] += rec["prior_driven_sales_wan"] * WAN_TO_YUAN

        # R10.5: 4409 券发放与核销效率（可选扩展表，复用 FactMemberSegmentORM 零改表落库）
        if "bi_4409_current" in parsed:
            for rec in parsed["bi_4409_current"].records:
                st = (rec.get("store_name") or "").strip()
                if not st:
                    continue
                _ensure_store(st)
                cat = (str(rec.get("coupon_category") or "").strip() or "未分类券")[:32]
                c4409 = _seg(st, "coupon_4409", cat)
                c4409["member_cnt"] += int(rec.get("issued_cnt") or 0)
                c4409["buyer_cnt"] += int(rec.get("redeemed_cnt") or 0)
                c4409["contrib_yuan"] += rec["driven_sales_wan"] * WAN_TO_YUAN
                c4409["prior_member_cnt"] += int(rec.get("prior_issued_cnt") or 0)
                c4409["prior_buyer_cnt"] += int(rec.get("prior_redeemed_cnt") or 0)
                c4409["prior_contrib_yuan"] += rec["prior_driven_sales_wan"] * WAN_TO_YUAN

                c4409_amt = _seg(st, "coupon_4409_amt", cat)
                c4409_amt["contrib_yuan"] += rec["coupon_amount_wan"] * WAN_TO_YUAN
                c4409_amt["prior_contrib_yuan"] += rec["issued_amount_wan"] * WAN_TO_YUAN

        # --------------------------------------------------------------
        # G. 过滤全零无业务门店 + 整理区域基准元数据（4203 / 4404）
        # --------------------------------------------------------------
        stores_with_daily = {k[2] for k in daily_agg.keys()}
        stores_with_seg = {
            k[0]
            for k, v in seg_agg.items()
            if any(
                (
                    v["member_cnt"],
                    v["buyer_cnt"],
                    v["prior_member_cnt"],
                    v["prior_buyer_cnt"],
                )
            )
            or v["contrib_yuan"] != Decimal("0")
            or v["prior_contrib_yuan"] != Decimal("0")
        }

        active_store_names: list[str] = []
        for st in sorted(dim_meta.keys()):
            if not st:
                continue
            has_dec = any(v != Decimal("0") for v in m_dec[st].values())
            has_int = any(v != 0 for v in m_int[st].values())
            if has_dec or has_int or st in stores_with_daily or st in stores_with_seg:
                active_store_names.append(st)

        active_set = set(active_store_names)

        # 提取区域级权威基准（4203 + 4404 区域汇总）
        area_baselines = self._extract_area_baselines(parsed, sorted(ec_all_task_names))

        # --------------------------------------------------------------
        # H. 原子落库（先清旧版本物化记录再批量写入）
        # --------------------------------------------------------------
        dim_orms: list[DimStoreORM] = []
        monthly_orms: list[FactStoreMonthlyORM] = []

        for st in active_store_names:
            d = dim_meta[st]
            raw_brand = _extract_raw_brand(st, d["combo_type"], d["raw_brand"])
            dim_orms.append(
                DimStoreORM(
                    version_id=version_id,
                    store_name=st,
                    store_code=d["store_code"],
                    supervisor=d["supervisor"] or "未分配",
                    line_name=d["line_name"],
                    brand_code=raw_brand,
                    brand_name=raw_brand,
                    biz_type=d["biz_type"] or "其它",
                    store_level=d["store_level"],
                    combo_type=d["combo_type"],
                    is_closed=bool(d["is_closed"]),
                )
            )
            md = m_dec[st]
            mi = m_int[st]
            monthly_orms.append(
                FactStoreMonthlyORM(
                    version_id=version_id,
                    store_name=st,
                    target_yuan=_q2_str(md["target_yuan"]),
                    sales_yuan=_q2_str(md["sales_yuan"]),
                    prior_2101_yuan=_q2_str(md["prior_2101_yuan"]),
                    prior_4204_yuan=_q2_str(md["prior_4204_yuan"]),
                    orders_cnt=mi["orders_cnt"],
                    prior_orders_cnt=mi["prior_orders_cnt"],
                    units_cnt=mi["units_cnt"],
                    prior_units_cnt=mi["prior_units_cnt"],
                    big_order_cnt=mi["big_order_cnt"],
                    prior_big_order_cnt=mi["prior_big_order_cnt"],
                    four_plus_order_cnt=mi["four_plus_order_cnt"],
                    prior_four_plus_order_cnt=mi["prior_four_plus_order_cnt"],
                    new_cust_sales_yuan=_q2_str(md["new_cust_sales_yuan"]),
                    prior_new_cust_sales_yuan=_q2_str(md["prior_new_cust_sales_yuan"]),
                    old_cust_sales_yuan=_q2_str(md["old_cust_sales_yuan"]),
                    prior_old_cust_sales_yuan=_q2_str(md["prior_old_cust_sales_yuan"]),
                    eeka_mall_sales_yuan=_q2_str(md["eeka_mall_sales_yuan"]),
                    eeka_mall_qty=mi["eeka_mall_qty"],
                    brand_mall_sales_yuan=_q2_str(md["brand_mall_sales_yuan"]),
                    brand_mall_qty=mi["brand_mall_qty"],
                    prior_mall_sales_yuan=_q2_str(md["prior_mall_sales_yuan"]),
                    new_member_paid_cnt=mi["new_member_paid_cnt"],
                    wecom_added_cum_cnt=mi["wecom_added_cum_cnt"],
                    wecom_added_period_cnt=mi["wecom_added_period_cnt"],
                    ec_moment_target_cnt=mi["ec_moment_target_cnt"],
                    ec_moment_done_cnt=mi["ec_moment_done_cnt"],
                    ec_chat_target_cnt=mi["ec_chat_target_cnt"],
                    ec_chat_done_cnt=mi["ec_chat_done_cnt"],
                    ec_invite_target_cnt=mi["ec_invite_target_cnt"],
                    ec_invite_done_cnt=mi["ec_invite_done_cnt"],
                    recharge_principal_yuan=_q2_str(md["recharge_principal_yuan"]),
                    recharge_prior_yuan=_q2_str(md["recharge_prior_yuan"]),
                    pickup_pos_yuan=_q2_str(md["pickup_pos_yuan"]),
                    pickup_cs_yuan=_q2_str(md["pickup_cs_yuan"]),
                    stored_balance_yuan=_q2_str(md["stored_balance_yuan"]),
                    points_gain=mi["points_gain"],
                    points_used=mi["points_used"],
                    points_total_deduct=mi["points_total_deduct"],
                    gift_opening_stock=mi["gift_opening_stock"],
                    gift_closing_stock=mi["gift_closing_stock"],
                    gift_redeemed_cnt=mi["gift_redeemed_cnt"],
                    gift_order_cnt=mi["gift_order_cnt"],
                    gift_driven_sales_yuan=_q2_str(md["gift_driven_sales_yuan"]),
                )
            )

        daily_orms: list[FactStoreDailySalesORM] = []
        for (period_type, sale_date, st, ch), pair in sorted(daily_agg.items()):
            if st not in active_set:
                continue
            daily_orms.append(
                FactStoreDailySalesORM(
                    version_id=version_id,
                    period_type=period_type,
                    sale_date=sale_date,
                    store_name=st,
                    channel_group=ch,
                    sales_yuan=_q2_str(pair[0]),
                    sales_qty=int(pair[1]),
                )
            )

        seg_orms: list[FactMemberSegmentORM] = []
        for (st, seg_type, seg_key), vals in sorted(seg_agg.items()):
            if st not in active_set:
                continue
            if (
                vals["member_cnt"] == 0
                and vals["buyer_cnt"] == 0
                and vals["prior_member_cnt"] == 0
                and vals["prior_buyer_cnt"] == 0
                and vals["contrib_yuan"] == Decimal("0")
                and vals["prior_contrib_yuan"] == Decimal("0")
            ):
                continue
            seg_orms.append(
                FactMemberSegmentORM(
                    version_id=version_id,
                    store_name=st,
                    segment_type=seg_type,
                    segment_key=seg_key,
                    member_cnt=int(vals["member_cnt"]),
                    buyer_cnt=int(vals["buyer_cnt"]),
                    contrib_yuan=_q2_str(vals["contrib_yuan"]),
                    prior_member_cnt=int(vals["prior_member_cnt"]),
                    prior_buyer_cnt=int(vals["prior_buyer_cnt"]),
                    prior_contrib_yuan=_q2_str(vals["prior_contrib_yuan"]),
                )
            )

        with Session(self.engine) as session:
            session.execute(delete(DimStoreORM).where(DimStoreORM.version_id == version_id))
            session.execute(delete(FactStoreMonthlyORM).where(FactStoreMonthlyORM.version_id == version_id))
            session.execute(delete(FactStoreDailySalesORM).where(FactStoreDailySalesORM.version_id == version_id))
            session.execute(delete(FactMemberSegmentORM).where(FactMemberSegmentORM.version_id == version_id))
            session.add_all(dim_orms)
            session.add_all(monthly_orms)
            session.add_all(daily_orms)
            session.add_all(seg_orms)

            ver = session.execute(
                select(DatasetVersionORM).where(DatasetVersionORM.version_id == version_id)
            ).scalar_one()
            recon = json.loads(ver.reconciliation_json or "{}")
            recon["area_baselines"] = area_baselines
            if "bi_4411_current" in parsed:
                recon["coupon_4411_checked"] = True
            recon["coupon_4409_checked"] = True
            recon["materialized_at"] = format_cn_iso(now_cn())
            if (
                force
                or not recon.get("four_way_sales_wan")
                or "core_sales_exact_match" not in recon
                or "bi_4406_sales_reference_match" not in recon
            ):
                recon.update(verify_batch_reconciliation(parsed))
            ver.reconciliation_json = json.dumps(recon, ensure_ascii=False)
            session.commit()

        return MaterializeResult(
            version_id=version_id,
            store_count=len(dim_orms),
            daily_row_count=len(daily_orms),
            segment_row_count=len(seg_orms),
            parsed_report_count=len(parsed),
            already_materialized=False,
        )

    def _extract_area_baselines(
        self,
        parsed: Mapping[str, ParsedReportResult],
        ec_all_task_names: list[str],
    ) -> dict[str, Any]:
        target_region = self.settings.default_region_name
        out: dict[str, Any] = {
            "target_region": target_region,
            "ec_all_task_names": ec_all_task_names,
        }
        if "bi_4203_current" in parsed:
            row = next((r for r in parsed["bi_4203_current"].records if r["region"] == target_region), None)
            if row:
                out["area_4203"] = {
                    "sales_yuan": _q2_str(row["sales_yuan"]),
                    "atv_yuan": _q2_str(row["atv_yuan"]) if row.get("atv_yuan") is not None else None,
                    "prior_atv_yuan": _q2_str(row["prior_atv_yuan"]) if row.get("prior_atv_yuan") is not None else None,
                    "upt": _q2_str(row["upt"]) if row.get("upt") is not None else None,
                    "prior_upt": _q2_str(row["prior_upt"]) if row.get("prior_upt") is not None else None,
                    "four_plus_rate_pct": _q2_str(_rate_to_fraction(row.get("four_plus_rate")) * Decimal("100")),
                    "prior_four_plus_rate_pct": _q2_str(
                        _rate_to_fraction(row.get("prior_four_plus_rate")) * Decimal("100")
                    ),
                    "big_order_cnt": int(row["big_order_cnt"]),
                    "prior_big_order_cnt": int(row["prior_big_order_cnt"]),
                    "new_cust_sales_yuan": _q2_str(row["new_cust_sales_yuan"]),
                    "prior_new_cust_sales_yuan": _q2_str(row["prior_new_cust_sales_yuan"]),
                    "old_cust_sales_yuan": _q2_str(row["old_cust_sales_yuan"]),
                    "prior_old_cust_sales_yuan": _q2_str(row["prior_old_cust_sales_yuan"]),
                }
        if "bi_4404_current" in parsed:
            r4404 = parsed["bi_4404_current"]
            ar = next((r for r in r4404.extra_tables.get("area_recharge", ()) if r["region"] == target_region), None)
            if ar:
                out["area_recharge_yuan"] = _q2_str(ar["recharge_wan"] * WAN_TO_YUAN)
                out["area_recharge_prior_yuan"] = _q2_str(ar["prior_recharge_wan"] * WAN_TO_YUAN)
            bs = next(
                (r for r in r4404.extra_tables.get("balance_area_summary", ()) if r["region"] == target_region),
                None,
            )
            if bs:
                out["area_balance_principal_yuan"] = _q2_str(bs["principal_balance_wan"] * WAN_TO_YUAN)
                out["area_balance_total_yuan"] = _q2_str(bs["total_balance_wan"] * WAN_TO_YUAN)
        return out
