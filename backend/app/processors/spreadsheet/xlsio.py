"""Legacy XLS (BIFF8): reading with xlrd (formatting kept) and writing with xlwt."""
from __future__ import annotations

import datetime as dt
import struct
import sys
from pathlib import Path

import xlrd
import xlwt

from app.core.errors import AppError
from .model import PLAIN, Cell, Sheet, Style, Workbook, XlError, date_default_format, safe_sheet_name

MAX_ROWS, MAX_COLS = 65_536, 256
_LINE = {1: "thin", 2: "medium", 3: "dashed", 4: "dotted", 5: "thick", 6: "double", 7: "hair", 8: "medium", 9: "dashed", 10: "medium", 11: "dashed", 12: "medium", 13: "medium"}
_HALIGN = {1: "left", 2: "center", 3: "right", 5: "justify"}
_VALIGN = {0: "top", 1: "center"}


def has_formulas(path: Path) -> bool | None:
    """Scan the BIFF stream for FORMULA records (xlrd cannot expose formula text)."""
    try:
        if path.stat().st_size > 64 * 1024 * 1024:
            return None
        from xlrd.compdoc import CompDoc
        mem = path.read_bytes()
        doc = CompDoc(mem, sys.stdout, 0)
        stream = doc.get_named_stream("Workbook") or doc.get_named_stream("Book")
        pos, n = 0, len(stream)
        while pos + 4 <= n:
            code, length = struct.unpack_from("<HH", stream, pos)
            if code == 0x0006:
                return True
            pos += 4 + length
        return False
    except Exception:
        return None


def _rgb(book, idx) -> str | None:
    rgb = book.colour_map.get(idx) if idx is not None else None
    return "%02X%02X%02X" % rgb if rgb else None


def _style(book, xf_index: int, cache: dict, default_font) -> Style:
    if xf_index in cache:
        return cache[xf_index]
    xf = book.xf_list[xf_index]
    font = book.font_list[xf.font_index]
    same = default_font is not None and font.name == default_font.name and font.height == default_font.height
    fmt = book.format_map.get(xf.format_key)
    nf = fmt.format_str if fmt else None
    b, a, bg = xf.border, xf.alignment, xf.background

    def side(style_code, colour_idx):
        return (_LINE.get(style_code, "thin"), _rgb(book, colour_idx)) if style_code else None

    st = Style(
        bold=font.bold == 1 or font.weight >= 700, italic=bool(font.italic), underline=bool(font.underline_type),
        color=_rgb(book, font.colour_index) if font.colour_index not in (32767, 64) else None,
        size=None if same else font.height / 20.0, font=None if same else font.name,
        fill=_rgb(book, bg.pattern_colour_index) if bg.fill_pattern == 1 and bg.pattern_colour_index not in (64, 65) else None,
        halign=_HALIGN.get(a.hor_align), valign=_VALIGN.get(a.vert_align), wrap=bool(a.text_wrapped),
        left=side(b.left_line_style, b.left_colour_index), right=side(b.right_line_style, b.right_colour_index),
        top=side(b.top_line_style, b.top_colour_index), bottom=side(b.bottom_line_style, b.bottom_colour_index),
        number_format=None if nf in (None, "General") else nf,
    )
    cache[xf_index] = st
    return st


def read(path: Path, max_rows: int = MAX_ROWS, max_cols: int = MAX_COLS) -> Workbook:
    try:
        book = xlrd.open_workbook(str(path), formatting_info=True)
    except Exception:
        raise AppError("invalid_spreadsheet", 422)
    default_font = book.font_list[0] if book.font_list else None
    cache: dict = {}
    sheets = []
    try:
        for sh in book.sheets():
            if sh.nrows > max_rows:
                raise AppError("too_many_rows", 422, max=max_rows)
            if sh.ncols > max_cols:
                raise AppError("too_many_columns", 422, max=max_cols)
            grid: list[list] = []
            for r in range(sh.nrows):
                out: list = []
                for c in range(sh.ncols):
                    ty = sh.cell_type(r, c)
                    raw = sh.cell_value(r, c)
                    st = _style(book, sh.cell_xf_index(r, c), cache, default_font)
                    if ty in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        value = None
                    elif ty == xlrd.XL_CELL_DATE:
                        try:
                            d = xlrd.xldate.xldate_as_datetime(raw, book.datemode)
                            value = d.time() if raw < 1 else (d.date() if raw == int(raw) else d)
                        except Exception:
                            value = raw
                    elif ty == xlrd.XL_CELL_BOOLEAN:
                        value = bool(raw)
                    elif ty == xlrd.XL_CELL_ERROR:
                        value = XlError(xlrd.error_text_from_code.get(raw, "#VALUE!"))
                    elif ty == xlrd.XL_CELL_NUMBER:
                        value = int(raw) if raw == int(raw) and abs(raw) < 1e15 else raw
                    else:
                        value = raw
                    out.append(None if value is None and st.is_plain() else Cell(value, None, None if st.is_plain() else st))
                while out and out[-1] is None:
                    out.pop()
                grid.append(out)
            merges = [(rlo + 1, clo + 1, rhi, chi) for (rlo, rhi, clo, chi) in sh.merged_cells]
            widths = {c + 1: info.width / 256.0 for c, info in sh.colinfo_map.items() if info.width and not info.hidden and c < max(sh.ncols, 1)}
            heights = {r + 1: info.height / 20.0 for r, info in sh.rowinfo_map.items() if info.height_mismatch and info.height}
            sheets.append(Sheet(sh.name, (lambda g=grid: iter(g)), merges, widths, heights))
    except AppError:
        raise
    except Exception:
        raise AppError("invalid_spreadsheet", 422)
    finally:
        book.release_resources()
    wb = Workbook(sheets, rich=True, mode="full")
    wb.stats["has_formulas"] = has_formulas(path)
    return wb


# ---- writing --------------------------------------------------------------------------------------
class _Palette:
    """xlwt only supports custom colours through 56 editable palette slots (indexes 8..63)."""

    def __init__(self, book: xlwt.Workbook):
        self.book, self.slots, self.next = book, {}, 8

    def index(self, hex_color: str | None, default: int) -> int:
        if not hex_color:
            return default
        if hex_color in self.slots:
            return self.slots[hex_color]
        r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
        if self.next <= 63:
            idx = self.next
            self.next += 1
            self.book.set_colour_RGB(idx, r, g, b)
            self.slots[hex_color] = idx
            return idx
        def dist(h):
            return sum((int(h[i:i + 2], 16) - v) ** 2 for i, v in zip((0, 2, 4), (r, g, b)))
        nearest = min(self.slots, key=dist)
        return self.slots[nearest]


_XL_LINE = {"thin": 1, "medium": 2, "dashed": 3, "dotted": 4, "thick": 5, "double": 6, "hair": 7}
_XL_H = {"left": 1, "center": 2, "right": 3, "justify": 5}
_XL_V = {"top": 0, "center": 1, "bottom": 2}


def _xf(st: Style, pal: _Palette, value) -> xlwt.XFStyle:
    xf = xlwt.XFStyle()
    f = xlwt.Font()
    f.bold, f.italic = st.bold, st.italic
    if st.underline:
        f.underline = xlwt.Font.UNDERLINE_SINGLE
    if st.color:
        f.colour_index = pal.index(st.color, 32767)
    if st.size:
        f.height = int(st.size * 20)
    if st.font:
        f.name = st.font
    xf.font = f
    if st.fill:
        p = xlwt.Pattern()
        p.pattern = xlwt.Pattern.SOLID_PATTERN
        p.pattern_fore_colour = pal.index(st.fill, 1)
        xf.pattern = p
    if st.halign or st.valign or st.wrap:
        a = xlwt.Alignment()
        if st.halign:
            a.horz = _XL_H[st.halign]
        if st.valign:
            a.vert = _XL_V[st.valign]
        a.wrap = 1 if st.wrap else 0
        xf.alignment = a
    if any(st.borders):
        b = xlwt.Borders()
        for name in ("left", "right", "top", "bottom"):
            side = getattr(st, name)
            if side:
                setattr(b, name, _XL_LINE.get(side[0], 1))
                setattr(b, f"{name}_colour", pal.index(side[1], 0))
        xf.borders = b
    nf = st.number_format or date_default_format(value)
    if nf:
        xf.num_format_str = nf
    return xf


def write(wb: Workbook, out: Path) -> dict:
    book = xlwt.Workbook(encoding="utf-8", style_compression=2)
    pal = _Palette(book)
    cache: dict = {}
    used: set[str] = set()
    rows_total = 0
    for sh in wb.sheets:
        ws = book.add_sheet(safe_sheet_name(sh.name, used), cell_overwrite_ok=True)
        merged_cover = set()
        anchors = {}
        for (r1, c1, r2, c2) in sh.merges:
            anchors[(r1, c1)] = (r2, c2)
            merged_cover.update((r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1))
        for r, row in enumerate(sh.rows(), start=1):
            rows_total += 1
            if r > MAX_ROWS:
                raise AppError("too_many_rows", 422, max=MAX_ROWS)
            if len(row) > MAX_COLS:
                raise AppError("too_many_columns", 422, max=MAX_COLS)
            for c, cell in enumerate(row, start=1):
                if cell is None:
                    continue
                v = cell.value
                if isinstance(v, str) and len(v) > 32767:
                    v = v[:32767]
                    wb.warn("text_truncated")
                st = cell.style or PLAIN
                if isinstance(v, dt.timedelta):
                    v = v.total_seconds() / 86400.0
                    st = Style(**{**st.__dict__, "number_format": st.number_format or "[h]:mm:ss"})
                key = (st, type(v) if isinstance(v, (dt.datetime, dt.date, dt.time)) else None)
                if key not in cache:
                    cache[key] = _xf(st, pal, v)
                xf = cache[key]
                if isinstance(v, XlError):
                    v = str(v)
                target = v
                if cell.formula:
                    try:
                        target = xlwt.Formula(cell.formula.lstrip("="))
                    except Exception:
                        wb.warn("formulas_dropped")
                if (r, c) in anchors:
                    r2, c2 = anchors[(r, c)]
                    try:
                        ws.write_merge(r - 1, r2 - 1, c - 1, c2 - 1, target, xf)
                    except Exception:
                        wb.warn("formulas_dropped")
                        ws.write_merge(r - 1, r2 - 1, c - 1, c2 - 1, v, xf)
                elif (r, c) in merged_cover:
                    ws.write(r - 1, c - 1, None, xf)
                else:
                    try:
                        ws.write(r - 1, c - 1, target, xf)
                    except Exception:
                        wb.warn("formulas_dropped")
                        ws.write(r - 1, c - 1, v, xf)
        for (r1, c1, r2, c2) in sh.merges:
            if (r1, c1) not in anchors:
                continue
        for c, w in sh.col_widths.items():
            if c <= MAX_COLS:
                ws.col(c - 1).width = int(min(w, 255) * 256)
        for r, h in sh.row_heights.items():
            if r <= MAX_ROWS:
                ws.row(r - 1).height_mismatch = True
                ws.row(r - 1).height = int(h * 20)
    book.save(str(out))
    return {"rows": rows_total, "sheets": len(wb.sheets)}
