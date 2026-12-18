"""CSV / TSV reading (encoding + delimiter detection, careful type inference) and writing."""
from __future__ import annotations

import codecs
import csv
import datetime as dt
import math
import re
import zipfile
from pathlib import Path

from app.core.errors import AppError
from .model import Cell, Sheet, Workbook, XlError, is_blank, safe_sheet_name

csv.field_size_limit(2**24)

_INT = re.compile(r"^-?(0|[1-9]\d*)$")
_FLOAT = re.compile(r"^-?(0|[1-9]\d*)\.\d+([eE][+-]?\d+)?$|^-?(0|[1-9]\d*)[eE][+-]?\d+$")
_COMMA_FLOAT = re.compile(r"^-?(0|[1-9]\d*),\d+$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?$")
_CANDIDATES = [",", ";", "\t", "|"]
MAX_ROWS, MAX_COLS = 1_048_576, 16_384


def detect_encoding(path: Path) -> str:
    """BOM first, then strict UTF-8 over the whole file, then Windows-1252 (superset-safe), else Latin-1."""
    with open(path, "rb") as fh:
        head = fh.read(4)
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    for enc in ("utf-8", "cp1252"):
        dec = codecs.getincrementaldecoder(enc)(errors="strict")
        try:
            with open(path, "rb") as fh:
                while chunk := fh.read(1 << 20):
                    dec.decode(chunk)
                dec.decode(b"", final=True)
            return enc
        except UnicodeDecodeError:
            continue
    return "latin-1"


def detect_delimiter(path: Path, encoding: str, fmt: str) -> str:
    if fmt == "tsv":
        return "\t"
    with open(path, "r", encoding=encoding, errors="replace", newline="") as fh:
        sample = fh.read(65536)
    try:
        return csv.Sniffer().sniff(sample, delimiters="".join(_CANDIDATES)).delimiter
    except csv.Error:
        first = sample.splitlines()[0] if sample.splitlines() else ""
        counts = {d: first.count(d) for d in _CANDIDATES}
        best = max(counts, key=counts.get)
        return best if counts[best] else ","


def infer(text: str, delimiter: str):
    """Typed value for a CSV field. Anything ambiguous stays text (IDs, leading zeros, phone numbers…)."""
    if text == "":
        return None
    if text != text.strip():
        return text
    if text in ("TRUE", "True", "true"):
        return True
    if text in ("FALSE", "False", "false"):
        return False
    if _INT.match(text):
        digits = len(text.lstrip("-"))
        return int(text) if digits <= 15 else text
    if _FLOAT.match(text):
        return float(text)
    if delimiter != "," and _COMMA_FLOAT.match(text):
        return float(text.replace(",", "."))
    if _DATE.match(text):
        try:
            return dt.date.fromisoformat(text)
        except ValueError:
            return text
    if _DATETIME.match(text):
        try:
            return dt.datetime.fromisoformat(text.replace("T", " "))
        except ValueError:
            return text
    return text


def read(path: Path, fmt: str, max_rows: int = 1_048_576, max_cols: int = 16_384) -> Workbook:
    encoding = detect_encoding(path)
    delimiter = detect_delimiter(path, encoding, fmt)
    stem = "Sheet1"

    def rows():
        with open(path, "r", encoding=encoding, errors="replace", newline="") as fh:
            try:
                for row_no, rec in enumerate(csv.reader(fh, delimiter=delimiter), start=1):
                    if row_no > max_rows:
                        raise AppError("too_many_rows", 422, max=max_rows)
                    if len(rec) > max_cols:
                        raise AppError("too_many_columns", 422, max=max_cols)
                    out = [Cell(infer(v, delimiter)) if v != "" else None for v in rec]
                    while out and out[-1] is None:
                        out.pop()
                    yield out
            except csv.Error:
                raise AppError("invalid_spreadsheet", 422)

    widths: dict[int, float] = {}
    for i, row in enumerate(rows()):
        if i >= 200:
            break
        for c, cell in enumerate(row, start=1):
            if cell is not None:
                widths[c] = max(widths.get(c, 8.0), min(60.0, len(str(cell.value)) + 2.0))
    wb = Workbook([Sheet(stem, rows, col_widths=widths)], rich=False, mode="streaming")
    wb.stats["encoding"] = encoding
    wb.stats["delimiter"] = delimiter
    if encoding in ("cp1252", "latin-1"):
        wb.warn("csv_legacy_encoding")
    return wb


def text_of(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ", timespec="microseconds" if value.microsecond else "seconds")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, dt.time):
        return value.isoformat(timespec="seconds")
    if isinstance(value, dt.timedelta):
        total = int(value.total_seconds())
        sign = "-" if total < 0 else ""
        total = abs(total)
        return f"{sign}{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"
    return str(value)


def _dump(sheet: Sheet, fh, delimiter: str, wb: Workbook) -> int:
    writer = csv.writer(fh, delimiter=delimiter, lineterminator="\r\n")
    n = 0
    for row in sheet.rows():
        if n >= MAX_ROWS:
            raise AppError("too_many_rows", 422, max=MAX_ROWS)
        if len(row) > MAX_COLS:
            raise AppError("too_many_columns", 422, max=MAX_COLS)
        vals = []
        for cell in row:
            if cell is None:
                vals.append("")
                continue
            if cell.formula is not None and cell.value is None:
                wb.warn("cached_values_missing")
            vals.append(text_of(cell.value))
        writer.writerow(vals)
        n += 1
    return n


def _has_data(sheet: Sheet) -> bool:
    return any(not is_blank(r) for r in sheet.rows())


def write(wb: Workbook, out: Path, fmt: str) -> dict:
    delimiter = "," if fmt == "csv" else "\t"
    encoding = "utf-8-sig" if fmt == "csv" else "utf-8"  # BOM keeps accents intact when CSV is opened in Excel
    sheets = [s for s in wb.sheets if _has_data(s)] or wb.sheets[:1]
    if len(sheets) == 1:
        with open(out, "w", encoding=encoding, newline="") as fh:
            rows = _dump(sheets[0], fh, delimiter, wb)
        return {"rows": rows, "sheets": 1}
    # CSV/TSV hold a single table: keep every sheet by packing one file per sheet in a ZIP.
    zpath = out.with_suffix(".zip")
    used: set[str] = set()
    rows = 0
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for sheet in sheets:
            name = safe_sheet_name(sheet.name, used, limit=100)
            tmp = out.with_name(f"_part_{len(used)}.{fmt}")
            with open(tmp, "w", encoding=encoding, newline="") as fh:
                rows += _dump(sheet, fh, delimiter, wb)
            zf.write(tmp, f"{name}.{fmt}")
            tmp.unlink()
    wb.warn("multi_sheet_zip")
    return {"rows": rows, "sheets": len(sheets), "_output": zpath, "_format": "zip"}
