# -*- coding: utf-8 -*-
"""R01 · 安全 Excel 读取内核（强制 reset_dimensions + Zip Bomb 防护 + .xls 支持 + 严格 Decimal）。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import math
from pathlib import Path
import re
from typing import Any, Sequence
import warnings
import zipfile

import openpyxl
import xlrd


class ExcelParseError(ValueError):
    """Excel 结构或内容解析失败。"""


class ExcelSecurityError(ValueError):
    """Excel 压缩包或体积安全校验未通过（如 Zip Bomb）。"""


@dataclass(frozen=True)
class SheetTable:
    name: str
    rows: tuple[tuple[Any, ...], ...]
    raw_row_count: int


_SUMMARY_EXACT = frozenset(
    {
        "合计",
        "总计",
        "小计",
        "汇总",
        "整体-汇总",
        "整体 - 汇总",
        "grand total",
        "total",
        "subtotal",
    }
)
_SUMMARY_PREFIXES = ("合计", "总计", "小计", "整体 - 汇总", "整体-汇总", "grand total")
_DATE_RE = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")


def clean_text(val: Any) -> str:
    if val is None:
        return ""
    return str(val).replace("\r", " ").replace("\n", " ").strip()


def is_empty_row(row: Sequence[Any]) -> bool:
    for cell in row:
        if cell is not None and str(cell).strip() != "":
            return False
    return True


def is_summary_label(val: Any) -> bool:
    txt = clean_text(val)
    if not txt:
        return False
    low = txt.lower()
    if low in _SUMMARY_EXACT:
        return True
    compact = re.sub(r"\s+", "", low)
    if compact in ("合计", "总计", "小计", "汇总", "整体-汇总", "grandtotal"):
        return True
    return any(low.startswith(p) for p in _SUMMARY_PREFIXES)


def parse_decimal(val: Any, *, default: Decimal | None = None) -> Decimal | None:
    if val is None:
        return default
    if isinstance(val, bool):
        raise ExcelParseError(f"Unexpected boolean value in numeric cell: {val!r}")
    if isinstance(val, Decimal):
        return val if val.is_finite() else default
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return default
        return Decimal(str(val))
    raw = str(val).strip()
    if not raw or raw in ("-", "—", "--", "N/A", "null", "None", "#DIV/0!", "#N/A", "#VALUE!"):
        return default
    cleaned = raw.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").replace(" ", "")
    if cleaned.endswith("%"):
        try:
            dec = Decimal(cleaned[:-1]) / Decimal("100")
            return dec if dec.is_finite() else default
        except InvalidOperation as exc:
            raise ExcelParseError(f"Invalid percentage decimal: {val!r}") from exc
    try:
        dec = Decimal(cleaned)
        return dec if dec.is_finite() else default
    except InvalidOperation as exc:
        raise ExcelParseError(f"Invalid decimal value: {val!r}") from exc


def parse_int(val: Any, *, default: int = 0) -> int:
    dec = parse_decimal(val, default=None)
    if dec is None:
        return default
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_date_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    txt = clean_text(val)
    if not txt:
        return ""
    m = _DATE_RE.match(txt)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return txt[:10] if len(txt) >= 10 else txt


def compute_file_sha256(path: Path | str) -> str:
    p = Path(path)
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def validate_xlsx_zip_safety(path: Path, *, max_uncompressed_bytes: int) -> None:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            total_uncompressed = 0
            for info in zf.infolist():
                if ".." in info.filename or info.filename.startswith(("/", "\\")):
                    raise ExcelSecurityError(f"Suspicious zip entry path: {info.filename!r}")
                total_uncompressed += int(info.file_size or 0)
                if total_uncompressed > max_uncompressed_bytes:
                    raise ExcelSecurityError(
                        f"XLSX uncompressed size exceeds limit ({total_uncompressed} > {max_uncompressed_bytes})"
                    )
    except zipfile.BadZipFile as exc:
        raise ExcelParseError(f"Corrupted XLSX zip archive: {path.name}") from exc


def _trim_trailing_none(row: Sequence[Any]) -> tuple[Any, ...]:
    vals = list(row)
    while vals and (vals[-1] is None or vals[-1] == ""):
        vals.pop()
    return tuple(vals)


def read_workbook_sheets(
    path: Path | str,
    *,
    sheet_names: Sequence[str] | None = None,
    max_file_mb: int = 100,
    max_uncompressed_mb: int = 256,
) -> dict[str, SheetTable]:
    """读取 .xlsx（强制 reset_dimensions）或 .xls 工作表，剔除末尾纯空行。"""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Excel file not found: {p}")
    size_bytes = p.stat().st_size
    if size_bytes > max_file_mb * 1024 * 1024:
        raise ExcelSecurityError(f"Excel file exceeds {max_file_mb} MB limit: {p.name}")

    suffix = p.suffix.lower()
    if suffix == ".xls":
        return _read_xls_sheets(p, sheet_names=sheet_names)
    if suffix in (".xlsx", ".xlsm"):
        validate_xlsx_zip_safety(p, max_uncompressed_bytes=max_uncompressed_mb * 1024 * 1024)
        return _read_xlsx_sheets(p, sheet_names=sheet_names)
    raise ExcelParseError(f"Unsupported Excel extension: {suffix!r}")


def _read_xlsx_sheets(path: Path, *, sheet_names: Sequence[str] | None) -> dict[str, SheetTable]:
    result: dict[str, SheetTable] = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        targets = list(sheet_names) if sheet_names is not None else list(wb.sheetnames)
        for name in targets:
            if name not in wb.sheetnames:
                continue
            ws = wb[name]
            # 强制重置维度，规避 FineBI/FineReport 导出 <dimension ref="A1"/> 截断缺陷
            ws.reset_dimensions()
            rows: list[tuple[Any, ...]] = []
            raw_cnt = 0
            for raw_row in ws.iter_rows(values_only=True):
                raw_cnt += 1
                if is_empty_row(raw_row):
                    continue
                rows.append(_trim_trailing_none(raw_row))
            result[name] = SheetTable(name=name, rows=tuple(rows), raw_row_count=raw_cnt)
    finally:
        wb.close()
    return result


def _read_xls_sheets(path: Path, *, sheet_names: Sequence[str] | None) -> dict[str, SheetTable]:
    result: dict[str, SheetTable] = {}
    wb = xlrd.open_workbook(str(path))
    available = wb.sheet_names()
    targets = list(sheet_names) if sheet_names is not None else available
    for name in targets:
        if name not in available:
            continue
        ws = wb.sheet_by_name(name)
        rows: list[tuple[Any, ...]] = []
        for r_idx in range(ws.nrows):
            raw_vals: list[Any] = []
            for c_idx in range(ws.ncols):
                cell = ws.cell(r_idx, c_idx)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    dt_tuple = xlrd.xldate_as_tuple(cell.value, wb.datemode)
                    raw_vals.append(f"{dt_tuple[0]:04d}-{dt_tuple[1]:02d}-{dt_tuple[2]:02d}")
                else:
                    raw_vals.append(cell.value)
            if is_empty_row(raw_vals):
                continue
            rows.append(_trim_trailing_none(raw_vals))
        result[name] = SheetTable(name=name, rows=tuple(rows), raw_row_count=ws.nrows)
    return result
