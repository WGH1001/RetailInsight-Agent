# -*- coding: utf-8 -*-
"""R01 · 统一 SQLAlchemy 2.0 双驱动引擎工厂（SQLite WAL 开发 / PostgreSQL 16 生产）。"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import Numeric, String, create_engine, event, text
from sqlalchemy.engine import Dialect, Engine, make_url
from sqlalchemy.types import TypeDecorator, TypeEngine

if TYPE_CHECKING:
    from core.settings import AppSettings

PG_SCHEMAS: tuple[str, ...] = ("retail",)
SQLITE_SCHEMA_TRANSLATE_MAP: dict[str, str | None] = {schema: None for schema in PG_SCHEMAS}

_SCHEMA_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_DSN_PASS_RE = re.compile(r"://([^:/?#]+):([^@/?#]+)@")


def is_postgres_url(url: str | None) -> bool:
    clean = (url or "").strip().lower()
    return clean.startswith(("postgresql+psycopg://", "postgresql://", "postgres://", "postgresql+psycopg2://"))


def normalize_database_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        return ""
    scheme = clean.split("://", 1)[0].lower() if "://" in clean else clean.lower()
    if "psycopg2" in scheme:
        raise ValueError("Forbidden PostgreSQL driver psycopg2; must use postgresql+psycopg:// (psycopg 3)")
    if clean.startswith("postgres://"):
        return "postgresql+psycopg://" + clean[len("postgres://") :]
    if clean.startswith("postgresql://"):
        return "postgresql+psycopg://" + clean[len("postgresql://") :]
    if clean.startswith("postgresql+psycopg://") or clean.startswith("sqlite"):
        return clean
    raise ValueError(f"Unsupported database_url scheme: {scheme!r}")


def mask_database_url(url: str | None) -> str:
    clean = (url or "").strip()
    if not clean:
        return ""
    try:
        return make_url(clean).render_as_string(hide_password=True)
    except Exception:
        return _DSN_PASS_RE.sub(r"://\1:***@", clean)


def is_postgres_engine(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


def ensure_schema_exists(engine: Engine, schema_name: str) -> None:
    if not _SCHEMA_NAME_RE.match(schema_name):
        raise ValueError(f"Invalid schema name: {schema_name!r}")
    if is_postgres_engine(engine):
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema_name}"))


def create_db_engine(
    *,
    database_url: str | None = None,
    sqlite_path: Path | str | None = None,
    settings: AppSettings | None = None,
    enable_sqlite_wal: bool = True,
) -> Engine:
    eff_url = ""
    if database_url is not None:
        eff_url = database_url.strip()
    elif settings is not None:
        eff_url = settings.database_url.strip()

    if eff_url and is_postgres_url(eff_url):
        norm_url = normalize_database_url(eff_url)
        pool_size = settings.db_pool_size if settings is not None else 5
        max_overflow = settings.db_max_overflow if settings is not None else 10
        return create_engine(
            norm_url,
            future=True,
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
        )

    if eff_url and eff_url.lower().startswith("sqlite"):
        norm_sqlite = normalize_database_url(eff_url)
        engine = create_engine(
            norm_sqlite,
            future=True,
            connect_args={"check_same_thread": False},
            execution_options={"schema_translate_map": SQLITE_SCHEMA_TRANSLATE_MAP},
        )
    else:
        if eff_url:
            normalize_database_url(eff_url)
        default_path = settings.sqlite_db_path if settings is not None else "data/retailinsight.db"
        path = Path(sqlite_path or default_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            f"sqlite:///{path.as_posix()}",
            future=True,
            connect_args={"check_same_thread": False},
            execution_options={"schema_translate_map": SQLITE_SCHEMA_TRANSLATE_MAP},
        )

    if enable_sqlite_wal:
        @event.listens_for(engine, "connect")
        def _configure_sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.close()

    return engine


class PgNumericDecimalStr(TypeDecorator[str]):
    """PG16 落原生 NUMERIC(18, scale)，SQLite 落 String(32)，对上层保持精确 Decimal 字符串。"""

    impl = String(32)
    cache_ok = True

    def __init__(self, scale: int = 2) -> None:
        super().__init__()
        self.scale = scale
        self._quant = Decimal("1").scaleb(-scale)

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Numeric(18, self.scale))
        return dialect.type_descriptor(String(32))

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if value is None:
            return None
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
        quantized = dec.quantize(self._quant, rounding=ROUND_HALF_UP)
        if dialect.name == "postgresql":
            return quantized
        return f"{quantized:.{self.scale}f}"

    def process_result_value(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
        quantized = dec.quantize(self._quant, rounding=ROUND_HALF_UP)
        return f"{quantized:.{self.scale}f}"
