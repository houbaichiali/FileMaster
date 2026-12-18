"""Spreadsheet conversion entry point: read into the neutral model, write the target format."""
from __future__ import annotations

from pathlib import Path

from app.core.config import get_settings
from . import csvio, odsio, xlsio, xlsxio


def _read(src: Path, fmt: str, target: str):
    streaming = src.stat().st_size > get_settings().spreadsheet_stream_mb * 1024 * 1024
    max_rows, max_cols = (65_536, 256) if target == "xls" else (1_048_576, 16_384)
    if fmt in ("csv", "tsv"):
        return csvio.read(src, fmt, max_rows, max_cols)
    if fmt == "xlsx":
        return xlsxio.read(src, streaming, max_rows, max_cols)
    if fmt == "xls":
        return xlsio.read(src, max_rows, max_cols)
    return odsio.read(src, streaming, max_rows, max_cols)


def convert(src_fmt: str, target: str, src: Path, out: Path, on_progress=None) -> dict:
    wb = _read(src, src_fmt, target)
    try:
        if target in ("csv", "tsv"):
            details = csvio.write(wb, out, target)
        elif target == "xlsx":
            details = xlsxio.write(wb, out)
        elif target == "xls":
            details = xlsio.write(wb, out)
        else:
            details = odsio.write(wb, out)
        if src_fmt == "xls" and target in ("xlsx", "ods") and wb.stats.get("has_formulas") is not False:
            wb.warn("xls_formulas_values_only")
        details["mode"] = wb.mode
        details["warnings"] = list(wb.warnings)
        if wb.stats.get("encoding"):
            details["encoding"] = wb.stats["encoding"]
        if wb.stats.get("delimiter"):
            details["delimiter"] = {"\t": "TAB"}.get(wb.stats["delimiter"], wb.stats["delimiter"])
        return details
    finally:
        wb.close()


def validate(path: Path, fmt: str) -> dict:
    """Cheap structural check at upload time so corrupted files fail early with a clear message."""
    import zipfile

    from app.core.errors import AppError
    try:
        if fmt == "xlsx":
            import openpyxl
            book = openpyxl.load_workbook(path, read_only=True)
            info = {"sheets": len(book.sheetnames)}
            book.close()
            return info
        if fmt == "xls":
            import xlrd
            book = xlrd.open_workbook(str(path), on_demand=True)
            info = {"sheets": book.nsheets}
            book.release_resources()
            return info
        if fmt == "ods":
            with zipfile.ZipFile(path) as zf:
                if zf.read("mimetype").strip() != b"application/vnd.oasis.opendocument.spreadsheet" or "content.xml" not in zf.namelist():
                    raise ValueError
            return {}
    except Exception:
        raise AppError("invalid_spreadsheet", 422)
    return {}
