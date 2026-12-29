# -*- coding: utf-8 -*-
"""R09 · 后台定时自动轮询拉取上游 WebOperon 最新批次调度器（复用 RuleProfileORM，依赖 R02 SHA-256 幂等去重）。"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import threading
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from core.db_models import AuditLogORM, RuleProfileORM
from core.etl_pipeline import RetailEtlPipeline
from core.llm_gateway import sanitize_text
from core.report_catalog import EXPECTED_REPORT_COUNT
from core.settings import AppSettings
from core.snapshot_service import SnapshotService
from core.time_utils import CN_TZ, format_cn_iso, now_cn

AUTO_SYNC_RULE_TYPE = "auto_sync_config"
AUTO_SYNC_RULE_NAME = "上游行者采集自动轮询调度"
# PostgreSQL 多 Worker 集群单活咨询锁固定整数键（严禁随机哈希）
AUTO_SYNC_DAEMON_PG_LOCK_KEY = 2026122801
AUTO_SYNC_RUN_PG_LOCK_KEY = 2026122802


class AutoSyncConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    interval_minutes: int = Field(default=30, ge=5, le=1440)
    area_code: str = Field(default="QY1201", min_length=1, max_length=32)
    connection_name: str | None = Field(default=None, max_length=64)
    schedule_window: Literal["all_day", "work_hours"] = "all_day"
    work_start_hour: int = Field(default=8, ge=0, le=23)
    work_end_hour: int = Field(default=22, ge=1, le=24)

    @model_validator(mode="after")
    def _validate_hours(self) -> "AutoSyncConfig":
        if self.work_end_hour <= self.work_start_hour:
            raise ValueError("工作时段结束小时必须大于开始小时。")
        self.area_code = self.area_code.strip() or "QY1201"
        if self.connection_name is not None:
            clean = self.connection_name.strip()
            self.connection_name = clean or None
        return self


def _default_state() -> dict[str, Any]:
    return {
        "last_run_at": "",
        "last_result": "idle",
        "last_summary": "尚未执行自动轮询检查。",
        "last_error": "",
        "last_job_id": "",
        "last_version_id": "",
        "total_runs": 0,
        "total_synced_new": 0,
    }


def _parse_iso_dt(raw: str) -> datetime | None:
    txt = (raw or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt)
        return dt.astimezone(CN_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=CN_TZ)
    except ValueError:
        return None


class AutoSyncScheduler:
    """轻量级后台定时轮询调度器：仅在上游产出新批次时下载入库物化，同批次零下载幂等跳过。"""

    def __init__(
        self,
        *,
        engine: Engine,
        settings: AppSettings,
        snapshot_service: SnapshotService,
        etl_pipeline: RetailEtlPipeline,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.snapshot_service = snapshot_service
        self.etl_pipeline = etl_pipeline
        self._run_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # 配置与状态持久化（复用 RuleProfileORM，零表结构变更）
    # ------------------------------------------------------------------
    def _load_bundle(self) -> tuple[AutoSyncConfig, dict[str, Any], str, str]:
        with Session(self.engine) as session:
            row = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == AUTO_SYNC_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            if row is None:
                cfg = AutoSyncConfig(area_code=self.settings.default_area_code)
                return cfg, _default_state(), "", ""
            raw = json.loads(row.config_json or "{}")
            cfg_raw = raw.get("config") if isinstance(raw, dict) else {}
            state_raw = raw.get("state") if isinstance(raw, dict) else {}
            try:
                cfg = AutoSyncConfig.model_validate(cfg_raw or {})
            except Exception:
                cfg = AutoSyncConfig(area_code=self.settings.default_area_code)
            state = _default_state()
            if isinstance(state_raw, dict):
                state.update({k: state_raw[k] for k in state.keys() if k in state_raw})
            return cfg, state, row.updated_by or "", format_cn_iso(row.updated_at)

    def _save_bundle(
        self,
        cfg: AutoSyncConfig,
        state: dict[str, Any],
        *,
        actor_username: str,
        actor_role: str,
        audit_action: str | None = None,
        audit_detail: dict[str, Any] | None = None,
    ) -> None:
        is_config_update = audit_action == "AUTO_SYNC_CONFIG_UPDATED"
        with Session(self.engine) as session:
            existing = session.execute(
                select(RuleProfileORM)
                .where(RuleProfileORM.rule_type == AUTO_SYNC_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                .order_by(RuleProfileORM.id.desc())
            ).scalars().first()
            # 仅更新运行 state 时，事务内重读数据库最新 config，防止覆盖管理员并发保存的配置修改
            effective_cfg_dict = cfg.model_dump(mode="json")
            if not is_config_update and existing is not None:
                try:
                    latest_raw = json.loads(existing.config_json or "{}")
                    if isinstance(latest_raw, dict) and isinstance(latest_raw.get("config"), dict):
                        effective_cfg_dict = AutoSyncConfig.model_validate(latest_raw["config"]).model_dump(mode="json")
                except Exception:
                    pass
            payload = {
                "config": effective_cfg_dict,
                "state": state,
            }
            if existing is None:
                session.add(
                    RuleProfileORM(
                        rule_type=AUTO_SYNC_RULE_TYPE,
                        name=AUTO_SYNC_RULE_NAME,
                        config_json=json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        is_active=True,
                        updated_by=actor_username,
                    )
                )
            else:
                if is_config_update:
                    session.execute(
                        update(RuleProfileORM)
                        .where(RuleProfileORM.rule_type == AUTO_SYNC_RULE_TYPE, RuleProfileORM.is_active.is_(True))
                        .values(is_active=False)
                    )
                    session.add(
                        RuleProfileORM(
                            rule_type=AUTO_SYNC_RULE_TYPE,
                            name=AUTO_SYNC_RULE_NAME,
                            config_json=json.dumps(payload, ensure_ascii=False, sort_keys=True),
                            is_active=True,
                            updated_by=actor_username,
                        )
                    )
                else:
                    existing.config_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            if audit_action:
                session.add(
                    AuditLogORM(
                        actor_username=actor_username,
                        actor_role=actor_role,
                        action=audit_action,
                        target_type="auto_sync",
                        target_id=str(effective_cfg_dict.get("area_code") or cfg.area_code),
                        detail_json=json.dumps(audit_detail or {}, ensure_ascii=False),
                    )
                )
            session.commit()

    def _is_pg_run_lock_held(self) -> bool:
        """在 PostgreSQL 下查询 pg_locks 确认多 Worker 间 AUTO_SYNC_RUN_PG_LOCK_KEY 咨询锁持有态。"""
        if self.engine.dialect.name != "postgresql":
            return False
        cls_id = (AUTO_SYNC_RUN_PG_LOCK_KEY >> 32) & 0xFFFFFFFF
        obj_id = AUTO_SYNC_RUN_PG_LOCK_KEY & 0xFFFFFFFF
        try:
            with self.engine.connect() as conn:
                held = conn.execute(
                    text(
                        "SELECT EXISTS("
                        "SELECT 1 FROM pg_locks "
                        "WHERE locktype = 'advisory' AND granted AND objsubid = 1 "
                        "AND classid = :cls_id AND objid = :obj_id"
                        ")"
                    ),
                    {"cls_id": cls_id, "obj_id": obj_id},
                ).scalar()
                return bool(held)
        except Exception:
            return False

    def _compute_next_run_iso(self, cfg: AutoSyncConfig, state: dict[str, Any]) -> str:
        if not cfg.enabled:
            return ""
        last_dt = _parse_iso_dt(str(state.get("last_run_at") or ""))
        base = last_dt if last_dt is not None else now_cn()
        nxt = base + timedelta(minutes=cfg.interval_minutes)
        now_t = now_cn()
        if nxt < now_t:
            nxt = now_t + timedelta(seconds=15)
        return format_cn_iso(nxt)

    def get_status(self, *, role: str = "VIEWER") -> dict[str, Any]:
        cfg, state, updated_by, updated_at = self._load_bundle()
        running = bool(self._thread is not None and self._thread.is_alive())
        is_running_now = self._run_lock.locked() or self._is_pg_run_lock_held()
        state_view = {
            **state,
            "next_run_at": self._compute_next_run_iso(cfg, state),
            "is_running_now": is_running_now,
        }
        return {
            "config": cfg.model_dump(mode="json"),
            "state": state_view,
            "scheduler_running": running,
            "background_enabled": bool(self.settings.auto_sync_background_enabled),
            "updated_by": updated_by,
            "updated_at": updated_at,
            "can_manage": role == "ADMIN",
            "can_trigger": role in ("ADMIN", "ANALYST"),
        }

    def update_config(
        self,
        new_cfg: AutoSyncConfig,
        *,
        actor_username: str,
        actor_role: str,
    ) -> dict[str, Any]:
        _old_cfg, state, _u, _t = self._load_bundle()
        self._save_bundle(
            new_cfg,
            state,
            actor_username=actor_username,
            actor_role=actor_role,
            audit_action="AUTO_SYNC_CONFIG_UPDATED",
            audit_detail=new_cfg.model_dump(mode="json"),
        )
        self._wake_event.set()
        return self.get_status(role=actor_role)

    def _try_acquire_pg_advisory_lock(self, lock_key: int) -> Connection | None:
        """在 PostgreSQL 下尝试获取非阻塞会话咨询锁；非 PG 返回 None 交由进程内锁兜底。"""
        if self.engine.dialect.name != "postgresql":
            return None
        conn = self.engine.connect()
        try:
            got = bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key}).scalar())
            conn.commit()
            if not got:
                conn.close()
                return None
            return conn
        except Exception:
            conn.close()
            raise

    @staticmethod
    def _release_pg_advisory_lock(conn: Connection | None, lock_key: int) -> None:
        if conn is None:
            return
        try:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key})
            conn.commit()
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 单次轮询检查执行（线程安全 + PG 跨进程咨询锁 + 幂等去重 + 自动物化）
    # ------------------------------------------------------------------
    def run_once(
        self,
        *,
        manual: bool = False,
        actor_username: str = "auto_sync",
        actor_role: str = "SYSTEM",
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        acquired = self._run_lock.acquire(blocking=manual)
        if not acquired:
            return {
                "result": "busy",
                "summary": "上一次同步检查仍在进行中，本次定时触发已跳过。",
                "idempotent_reused": False,
                "version_id": "",
                "job_id": "",
                "ran_at": format_cn_iso(now_dt or now_cn()),
            }
        pg_run_conn: Connection | None = None
        try:
            if self.engine.dialect.name == "postgresql":
                pg_run_conn = self._try_acquire_pg_advisory_lock(AUTO_SYNC_RUN_PG_LOCK_KEY)
                if pg_run_conn is None:
                    return {
                        "result": "busy",
                        "summary": "另一服务工作进程正在执行同步检查，本次触发已跳过。",
                        "idempotent_reused": False,
                        "version_id": "",
                        "job_id": "",
                        "ran_at": format_cn_iso(now_dt or now_cn()),
                    }
            cfg, state, _u, _t = self._load_bundle()
            cur_dt = (now_dt.astimezone(CN_TZ) if now_dt and now_dt.tzinfo else (now_dt.replace(tzinfo=CN_TZ) if now_dt else now_cn()))
            ran_iso = format_cn_iso(cur_dt)

            if not manual and cfg.schedule_window == "work_hours":
                if not (cfg.work_start_hour <= cur_dt.hour < cfg.work_end_hour):
                    state["last_run_at"] = ran_iso
                    state["last_result"] = "skipped_window"
                    state["last_error"] = ""
                    state["last_summary"] = (
                        f"当前北京时间 {cur_dt.strftime('%H:%M')} 不在设定工作时段"
                        f"（{cfg.work_start_hour:02d}:00–{cfg.work_end_hour:02d}:00），已跳过本次轮询。"
                    )
                    self._save_bundle(cfg, state, actor_username=actor_username, actor_role=actor_role)
                    return {
                        "result": "skipped_window",
                        "summary": state["last_summary"],
                        "idempotent_reused": False,
                        "version_id": "",
                        "job_id": "",
                        "ran_at": ran_iso,
                    }

            conns = [c for c in self.snapshot_service.list_upstream_connections() if c.get("is_enabled")]
            if cfg.connection_name:
                conns = [c for c in conns if c.get("name") == cfg.connection_name]
            if not conns:
                state["last_run_at"] = ran_iso
                state["last_result"] = "no_connection"
                state["last_error"] = ""
                state["last_summary"] = "尚未配置可用的上游行者采集连接，已跳过本次检查。"
                state["total_runs"] = int(state.get("total_runs") or 0) + 1
                self._save_bundle(cfg, state, actor_username=actor_username, actor_role=actor_role)
                return {
                    "result": "no_connection",
                    "summary": state["last_summary"],
                    "idempotent_reused": False,
                    "version_id": "",
                    "job_id": "",
                    "ran_at": ran_iso,
                }

            state["total_runs"] = int(state.get("total_runs") or 0) + 1
            state["last_run_at"] = ran_iso
            try:
                outcome = self.snapshot_service.sync_from_weboperon(
                    connection_name=cfg.connection_name,
                    target_month=None,
                    area_code=cfg.area_code,
                    activate=True,
                    force_resync=False,
                    allow_incomplete=False,
                    actor_username=actor_username,
                    actor_role=actor_role,
                )
                ver = outcome.version
                ver_id = str(ver.get("version_id") or "")
                job_id = str(ver.get("upstream_job_id") or "")
                parsed_ok_cnt = int(ver.get("parsed_ok_count") or 0)
                state["last_job_id"] = job_id
                state["last_version_id"] = ver_id
                state["last_error"] = ""

                # 若因旧版上游或兼容原因拉到缺表批次且被护栏拦截未激活，明确记为 partial_blocked
                if not bool(ver.get("is_active")) and parsed_ok_cnt < EXPECTED_REPORT_COUNT:
                    state["last_result"] = "partial_blocked"
                    state["last_summary"] = (
                        f"检测到上游缺表批次（{parsed_ok_cnt}/{EXPECTED_REPORT_COUNT}），"
                        "已保留当前完整激活版本，待上游补齐后自动同步。"
                    )
                    self._save_bundle(
                        cfg,
                        state,
                        actor_username=actor_username,
                        actor_role=actor_role,
                        audit_action=None if outcome.idempotent_reused else "AUTO_SYNC_PARTIAL_BLOCKED",
                        audit_detail={
                            "manual": manual,
                            "job_id": job_id,
                            "version_id": ver_id,
                            "parsed_ok_count": parsed_ok_cnt,
                            "expected_report_count": EXPECTED_REPORT_COUNT,
                        },
                    )
                    return {
                        "result": "partial_blocked",
                        "summary": state["last_summary"],
                        "idempotent_reused": outcome.idempotent_reused,
                        "version_id": ver_id,
                        "job_id": job_id,
                        "ran_at": ran_iso,
                    }

                if outcome.idempotent_reused:
                    state["last_result"] = "up_to_date"
                    state["last_summary"] = "上游最新批次已入库且校验一致，无需重复下载。"
                    self._save_bundle(cfg, state, actor_username=actor_username, actor_role=actor_role)
                    return {
                        "result": "up_to_date",
                        "summary": state["last_summary"],
                        "idempotent_reused": True,
                        "version_id": ver_id,
                        "job_id": job_id,
                        "ran_at": ran_iso,
                    }

                # 新批次自动物化至四页事实表（入库已物化时自动命中快速路径，零二次解析）
                mat = self.etl_pipeline.materialize_version(ver_id, force=False)
                state["last_result"] = "new_snapshot"
                state["total_synced_new"] = int(state.get("total_synced_new") or 0) + 1
                state["last_summary"] = (
                    f"发现上游新批次，已自动拉取入库并物化激活"
                    f"（{ver.get('parsed_ok_count', 0)}/24 表成功，{mat.store_count} 家门店）。"
                )
                self._save_bundle(
                    cfg,
                    state,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    audit_action="AUTO_SYNC_NEW_SNAPSHOT",
                    audit_detail={
                        "manual": manual,
                        "job_id": job_id,
                        "version_id": ver_id,
                        "parsed_ok_count": ver.get("parsed_ok_count", 0),
                        "store_count": mat.store_count,
                    },
                )
                return {
                    "result": "new_snapshot",
                    "summary": state["last_summary"],
                    "idempotent_reused": False,
                    "version_id": ver_id,
                    "job_id": job_id,
                    "ran_at": ran_iso,
                }
            except Exception as exc:
                safe_err = sanitize_text(str(exc))[:300]
                state["last_result"] = "error"
                state["last_error"] = safe_err
                state["last_summary"] = f"自动轮询检查失败：{safe_err}"
                self._save_bundle(cfg, state, actor_username=actor_username, actor_role=actor_role)
                return {
                    "result": "error",
                    "summary": state["last_summary"],
                    "error": safe_err,
                    "idempotent_reused": False,
                    "version_id": "",
                    "job_id": "",
                    "ran_at": ran_iso,
                }
        finally:
            self._release_pg_advisory_lock(pg_run_conn, AUTO_SYNC_RUN_PG_LOCK_KEY)
            self._run_lock.release()

    # ------------------------------------------------------------------
    # 守护线程生命周期（仅当 auto_sync_background_enabled=True 时启动）
    # ------------------------------------------------------------------
    def start(self) -> bool:
        if not self.settings.auto_sync_background_enabled:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._wake_event.clear()
        self._thread = threading.Thread(
            target=self._daemon_loop,
            name="retailinsight-auto-sync",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
        self._thread = None

    def _daemon_loop(self) -> None:
        # 启动后稍作等待，避免抢占应用初始化 I/O
        if self._stop_event.wait(timeout=3.0):
            return
        leader_conn: Connection | None = None
        is_pg = self.engine.dialect.name == "postgresql"
        try:
            while not self._stop_event.is_set():
                self._wake_event.clear()

                # 多 Worker 下通过 PostgreSQL 非阻塞咨询锁确保全集群仅有一个 Worker 执行定时轮询
                if is_pg:
                    if leader_conn is not None:
                        try:
                            leader_conn.execute(text("SELECT 1"))
                            leader_conn.commit()
                        except Exception:
                            self._release_pg_advisory_lock(leader_conn, AUTO_SYNC_DAEMON_PG_LOCK_KEY)
                            leader_conn = None
                    if leader_conn is None:
                        try:
                            leader_conn = self._try_acquire_pg_advisory_lock(AUTO_SYNC_DAEMON_PG_LOCK_KEY)
                        except Exception:
                            leader_conn = None
                        if leader_conn is None:
                            if self._stop_event.wait(timeout=30.0):
                                break
                            continue

                try:
                    cfg, state, _u, _t = self._load_bundle()
                except Exception:
                    if self._stop_event.wait(timeout=30.0):
                        break
                    continue

                if not cfg.enabled:
                    self._wake_event.wait(timeout=30.0)
                    continue

                interval_sec = float(cfg.interval_minutes * 60)
                last_dt = _parse_iso_dt(str(state.get("last_run_at") or ""))
                wait_sec = 0.0
                if last_dt is not None:
                    elapsed = (now_cn() - last_dt).total_seconds()
                    wait_sec = max(0.0, interval_sec - elapsed)

                if wait_sec > 0.0:
                    self._wake_event.wait(timeout=min(wait_sec, 60.0))
                    continue

                self.run_once(manual=False, actor_username="auto_sync", actor_role="SYSTEM")
                if self._stop_event.is_set():
                    break
                self._wake_event.wait(timeout=min(interval_sec, 60.0))
        finally:
            self._release_pg_advisory_lock(leader_conn, AUTO_SYNC_DAEMON_PG_LOCK_KEY)
