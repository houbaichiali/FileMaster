"""XLSX reading (full fidelity or streaming values-only) and writing (openpyxl)."""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import openpyxl
from openpyxl.cell.cell import Cell as XCell
from openpyxl.cell.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.utils import get_column_letter

from app.core.errors import AppError
from .model import PLAIN, Cell, Sheet, Style, Workbook, XlError, date_default_format, safe_sheet_name

MAX_ROWS, MAX_COLS = 1_048_576, 16_384
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


# ---- reading ---------------------------------------------------------------------------------
def _hex(color) -> str | None:
    if color is None:
        return None
    try:
        if color.type == "rgb" and isinstance(color.rgb, str) and len(color.rgb) in (6, 8):
            return color.rgb[-6:].upper()
        if color.type == "indexed" and isinstance(color.indexed, int) and color.indexed < len(COLOR_INDEX):
            return COLOR_INDEX[color.indexed][-6:].upper()
    except Exception:
        return None
    return None  # theme colours are not resolved


def _side(side) -> tuple[str, str | None] | None:
    if side is None or not side.style:
        return None
    return (side.style, _hex(side.color))


def _style_of(cell: XCell, default_font) -> Style:
    f, fill, al, b = cell.font, cell.fill, cell.alignment, cell.border
    solid = fill is not None and fill.fill_type == "solid"
    nf = cell.number_format
    same_font = default_font is not None and f.name == default_font.name and f.sz == default_font.sz
    return Style(
        bold=bool(f.b), italic=bool(f.i), underline=bool(f.u), color=_hex(f.color),
        size=None if same_font or f.sz is None else float(f.sz), font=None if same_font else f.name,
        fill=_hex(fill.fgColor) if solid else None,
        halign=al.horizontal if al.horizontal in ("left", "center", "right", "justify") else None,
        valign={"center": "center", "top": "top", "bottom": None}.get(al.vertical) if al.vertical else None,
        wrap=bool(al.wrap_text),
        left=_side(b.left), right=_side(b.right), top=_side(b.top), bottom=_side(b.bottom),
        number_format=None if nf in (None, "General") else nf,
    )


def _value(v):
    if isinstance(v, str) and v.startswith("#") and v.upper() in ("#DIV/0!", "#N/A", "#NAME?", "#NULL!", "#NUM!", "#REF!", "#VALUE!"):
        return XlError(v)
    return v


def read(path: Path, streaming: bool, max_rows: int = MAX_ROWS, max_cols: int = MAX_COLS) -> Workbook:
    try:
        if streaming:
            return _read_streaming(path, max_rows, max_cols)
        return _read_full(path, max_rows, max_cols)
    except AppError:
        raise
    except Exception:
        raise AppError("invalid_spreadsheet", 422)


def _read_streaming(path: Path, max_rows: int, max_cols: int) -> Workbook:
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheets = []
    for ws in book.worksheets:
        if ws.sheet_state != "visible" and False:
            continue

        def rows(ws=ws):
            ws.reset_dimensions()  # some writers emit a wrong <dimension>; trust the data instead
            for row_no, values in enumerate(ws.iter_rows(values_only=True), start=1):
                if row_no > max_rows:
                    raise AppError("too_many_rows", 422, max=max_rows)
                if len(values) > max_cols:
                    raise AppError("too_many_columns", 422, max=max_cols)
                row = [Cell(_value(v)) if v is not None else None for v in values]
                while row and row[-1] is None:
                    row.pop()
                yield row

        sheets.append(Sheet(ws.title, rows))
    wb = Workbook(sheets, rich=False, mode="streaming", closers=[book.close])
    wb.warn("streaming_no_formatting")
    return wb


def _read_full(path: Path, max_rows: int, max_cols: int) -> Workbook:
    wf = openpyxl.load_workbook(path, data_only=False)
    wv = openpyxl.load_workbook(path, data_only=True)
    default_font = wf._fonts[0] if getattr(wf, "_fonts", None) else None
    sheets, cache = [], {}
    for ws in wf.worksheets:
        if (ws.max_row or 0) > max_rows:
            wf.close(); wv.close()
            raise AppError("too_many_rows", 422, max=max_rows)
        if (ws.max_column or 0) > max_cols:
            wf.close(); wv.close()
            raise AppError("too_many_columns", 422, max=max_cols)
        vs = wv[ws.title]
        grid: list[list] = []
        for r_idx, row in enumerate(ws.iter_rows(), start=1):
            out: list = []
            for cell in row:
                if cell.__class__.__name__ == "MergedCell":
                    out.append(None)
                    continue
                v = cell.value
                formula = None
                if cell.data_type == "f":
                    formula = v if isinstance(v, str) else getattr(v, "text", None)
                    if formula and not formula.startswith("="):
                        formula = "=" + formula
                    v = vs.cell(row=cell.row, column=cell.column).value
                key = cell.style_id
                if key not in cache:
                    cache[key] = _style_of(cell, default_font)
                st = cache[key]
                if isinstance(v, dt.datetime) and v.time() == dt.time(0) and not re.search(r"[hHsS]", st.number_format or ""):
                    v = v.date()  # date-only cell: keep it a date
                if v is None and formula is None and st.is_plain():
                    out.append(None)
                else:
                    out.append(Cell(_value(v), formula, None if st.is_plain() else st))
            while out and out[-1] is None:
                out.pop()
            grid.append(out)
        while grid and not grid[-1]:
            grid.pop()
        merges = [(m.min_row, m.min_col, m.max_row, m.max_col) for m in ws.merged_cells.ranges]
        widths: dict[int, float] = {}
        for letter, dim in ws.column_dimensions.items():
            if dim.width and dim.min and dim.max and dim.width != 13 and not dim.hidden:
                for c in range(dim.min, min(dim.max, dim.min + 300) + 1):
                    widths[c] = float(dim.width)
        heights = {r: float(d.height) for r, d in ws.row_dimensions.items() if d.height}
        sheets.append(Sheet(ws.title, (lambda g=grid: iter(g)), merges, widths, heights))
    wf.close()
    wv.close()
    return Workbook(sheets, rich=True, mode="full")


# ---- writing -----------------------------------------------------------------------------------
def _clean(v, wb: Workbook):
    if isinstance(v, str):
        v = _ILLEGAL.sub("", v)
        if len(v) > 32767:
            wb.warn("text_truncated")
            v = v[:32767]
    return v


def _check_limits(wb: Workbook) -> None:
    for sh in wb.sheets:
        rows = 0
        for r in sh.rows():
            rows += 1
            if rows > MAX_ROWS:
                raise AppError("too_many_rows", 422, max=MAX_ROWS)
            if len(r) > MAX_COLS:
                raise AppError("too_many_columns", 422, max=MAX_COLS)


def write(wb: Workbook, out: Path) -> dict:
    _check_limits(wb)
    return _write_rich(wb, out) if wb.rich else _write_streaming(wb, out)


def _write_streaming(wb: Workbook, out: Path) -> dict:
    book = openpyxl.Workbook(write_only=True)
    used: set[str] = set()
    rows_total = 0
    for sh in wb.sheets:
        ws = book.create_sheet(safe_sheet_name(sh.name, used))
        for c, w in sh.col_widths.items():
            if c <= MAX_COLS:
                ws.column_dimensions[get_column_letter(c)].width = min(w, 255)
        for row in sh.rows():
            vals = []
            for cell in row:
                if cell is None:
                    vals.append(None)
                    continue
                v = _clean(cell.value, wb)
                if isinstance(v, str) and v[:1] == "=":
                    wc = WriteOnlyCell(ws, value=v)
                    wc.data_type = "s"
                    v = wc
                elif isinstance(v, XlError):
                    wc = WriteOnlyCell(ws, value=str(v))
                    wc.data_type = "e"
                    v = wc
                elif isinstance(v, (dt.date, dt.time, dt.timedelta)):
                    wc = WriteOnlyCell(ws, value=v)
                    wc.number_format = date_default_format(v) or "General"
                    v = wc
                vals.append(v)
            ws.append(vals)
            rows_total += 1
    book.save(out)
    return {"rows": rows_total, "sheets": len(wb.sheets)}


def _border(side) -> Side:
    return Side(style=side[0], color=side[1]) if side else Side()


def _apply(cell: XCell, st: Style, value) -> None:
    f = {}
    if st.bold: f["bold"] = True
    if st.italic: f["italic"] = True
    if st.underline: f["underline"] = "single"
    if st.color: f["color"] = st.color
    if st.size: f["sz"] = st.size
    if st.font: f["name"] = st.font
    if f:
        cell.font = Font(**f)
    if st.fill:
        cell.fill = PatternFill("solid", fgColor=st.fill, bgColor=st.fill)
    if st.halign or st.valign or st.wrap:
        cell.alignment = Alignment(horizontal=st.halign, vertical=st.valign, wrap_text=st.wrap or None)
    if any(st.borders):
        cell.border = Border(left=_border(st.left), right=_border(st.right), top=_border(st.top), bottom=_border(st.bottom))
    nf = st.number_format or date_default_format(value)
    if nf:
        cell.number_format = nf


def _write_rich(wb: Workbook, out: Path) -> dict:
    book = openpyxl.Workbook()
    book.remove(book.active)
    used: set[str] = set()
    rows_total = 0
    for sh in wb.sheets:
        ws = book.create_sheet(safe_sheet_name(sh.name, used))
        for r, row in enumerate(sh.rows(), start=1):
            rows_total += 1
            for c, cell in enumerate(row, start=1):
                if cell is None:
                    continue
                v = _clean(cell.value, wb)
                xc = ws.cell(row=r, column=c)
                if cell.formula:
                    xc.value = cell.formula if cell.formula.startswith("=") else "=" + cell.formula
                elif isinstance(v, XlError):
                    xc.value = str(v)
                    xc.data_type = "e"
                elif v is not None:
                    xc.value = v
                    if isinstance(v, str):
                        xc.data_type = "s"  # never let text such as "=1+1" turn into a live formula
                _apply(xc, cell.style or PLAIN, v)
        for c, w in sh.col_widths.items():
            if c <= MAX_COLS:
                ws.column_dimensions[get_column_letter(c)].width = min(w, 255)
        for r, h in sh.row_heights.items():
            ws.row_dimensions[r].height = h
        for (r1, c1, r2, c2) in sh.merges:
            ws.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)
    book.save(out)
    return {"rows": rows_total, "sheets": len(wb.sheets)}
