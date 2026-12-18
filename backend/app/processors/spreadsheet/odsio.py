"""OpenDocument Spreadsheet (.ods): streaming reader and writer implemented directly on the XML."""
from __future__ import annotations

import datetime as dt
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from app.core.errors import AppError
from .formula import excel_to_ods, ods_to_excel
from .model import PLAIN, Cell, Sheet, Style, Workbook, XlError, date_default_format, safe_sheet_name

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "number": "urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "calcext": "urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0",
    "of": "urn:oasis:names:tc:opendocument:xmlns:of:1.2",  # must be declared: formulas are written as of:=...
}
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def q(prefix: str, name: str) -> str:
    return f"{{{NS[prefix]}}}{name}"


def _length_to_inches(text: str | None) -> float | None:
    if not text:
        return None
    m = re.match(r"^\s*(-?[\d.]+)\s*(cm|mm|in|pt|pc|px)?\s*$", text)
    if not m:
        return None
    v, unit = float(m.group(1)), m.group(2) or "in"
    return v * {"cm": 1 / 2.54, "mm": 1 / 25.4, "in": 1.0, "pt": 1 / 72, "pc": 1 / 6, "px": 1 / 96}[unit]


# ---- number formats ------------------------------------------------------------------------------
def _numfmt_from_xml(el: ET.Element) -> str | None:
    tag = el.tag.split("}")[1]
    parts: list[str] = []
    if tag in ("date-style", "time-style"):
        for ch in el:
            t = ch.tag.split("}")[1]
            long = ch.get(q("number", "style")) == "long"
            textual = ch.get(q("number", "textual")) == "true"
            if t == "year": parts.append("yyyy" if long else "yy")
            elif t == "month": parts.append(("mmmm" if long else "mmm") if textual else ("mm" if long else "m"))
            elif t == "day": parts.append("dd" if long else "d")
            elif t == "day-of-week": parts.append("dddd" if long else "ddd")
            elif t == "hours": parts.append("hh" if long else "h")
            elif t == "minutes": parts.append("mm" if long else "m")
            elif t == "seconds": parts.append("ss" if long else "s")
            elif t == "am-pm": parts.append("AM/PM")
            elif t == "text": parts.append(re.sub(r'([A-Za-z])', r'\\\1', ch.text or ""))
        return "".join(parts) or None
    prefix, suffix, num, seen = "", "", "", False
    for ch in el:
        t = ch.tag.split("}")[1]
        if t == "number":
            dp = int(ch.get(q("number", "decimal-places"), "0") or 0)
            grouping = ch.get(q("number", "grouping")) == "true"
            mi = int(ch.get(q("number", "min-integer-digits"), "1") or 1)
            num = ("#,##" + "0" * max(mi, 1)) if grouping else "0" * max(mi, 1)
            num += ("." + "0" * dp) if dp else ""
            seen = True
        elif t == "scientific-number":
            dp = int(ch.get(q("number", "decimal-places"), "2") or 2)
            num = "0" + ("." + "0" * dp if dp else "") + "E+00"
            seen = True
        elif t in ("text", "currency-symbol"):
            lit = (ch.text or "").strip()
            if lit:
                lit = lit if lit == "%" else f'"{lit}"'
                if seen: suffix += lit
                else: prefix += lit
    if tag == "percentage-style" and "%" not in suffix:
        suffix += "%"
    return (prefix + num + suffix) or None


# ---- reader ---------------------------------------------------------------------------------------
class _Styles:
    def __init__(self) -> None:
        self.raw: dict[str, dict] = {}
        self.numfmt: dict[str, str] = {}
        self.cache: dict[str, Style] = {}
        self.default_font: str | None = None
        self.default_size: float | None = None

    def add(self, el: ET.Element) -> None:
        name = el.get(q("style", "name"))
        if not name:
            return
        p: dict = {"parent": el.get(q("style", "parent-style-name")), "data": el.get(q("style", "data-style-name")), "family": el.get(q("style", "family"))}
        for ch in el:
            t = ch.tag.split("}")[1]
            if t == "text-properties":
                p["bold"] = ch.get(q("fo", "font-weight")) in ("bold", "700", "800", "900") if ch.get(q("fo", "font-weight")) else None
                p["italic"] = ch.get(q("fo", "font-style")) == "italic" if ch.get(q("fo", "font-style")) else None
                u = ch.get(q("style", "text-underline-style"))
                p["underline"] = (u not in (None, "none")) if u else None
                c = ch.get(q("fo", "color"))
                p["color"] = c[1:].upper() if c and c.startswith("#") else None
                sz = ch.get(q("fo", "font-size"))
                p["size"] = (_length_to_inches(sz) or 0) * 72 or None if sz and not sz.endswith("%") else None
                p["font"] = ch.get(q("style", "font-name")) or ch.get(q("fo", "font-family"))
            elif t == "table-cell-properties":
                bg = ch.get(q("fo", "background-color"))
                if bg: p["fill"] = bg[1:].upper() if bg.startswith("#") else None
                allb = ch.get(q("fo", "border"))
                for side in ("left", "right", "top", "bottom"):
                    p[side] = _border(ch.get(q("fo", f"border-{side}")) or allb) if (ch.get(q("fo", f"border-{side}")) or allb) else p.get(side)
                va = ch.get(q("style", "vertical-align"))
                if va: p["valign"] = {"top": "top", "middle": "center", "bottom": None}.get(va)
                if ch.get(q("fo", "wrap-option")): p["wrap"] = ch.get(q("fo", "wrap-option")) == "wrap"
            elif t == "paragraph-properties":
                ta = ch.get(q("fo", "text-align"))
                if ta: p["halign"] = {"start": "left", "left": "left", "end": "right", "right": "right", "center": "center", "justify": "justify"}.get(ta)
            elif t == "table-column-properties":
                p["col_width"] = ch.get(q("style", "column-width"))
            elif t == "table-row-properties":
                p["row_height"] = ch.get(q("style", "row-height"))
                p["optimal"] = ch.get(q("style", "use-optimal-row-height"))
        self.raw[name] = p

    def resolved(self, name: str | None) -> dict:
        out: dict = {}
        chain, seen = [], set()
        while name and name in self.raw and name not in seen:
            seen.add(name)
            chain.append(self.raw[name])
            name = self.raw[name].get("parent")
        for p in reversed(chain):
            for k, v in p.items():
                if v is not None and k not in ("parent",):
                    out[k] = v
        return out

    def style(self, name: str | None) -> Style:
        if not name:
            return PLAIN
        if name in self.cache:
            return self.cache[name]
        r = self.resolved(name)
        base = self.resolved("Default")
        size, font, color = r.get("size"), r.get("font"), r.get("color")
        if font in (self.default_font, base.get("font")): font = None
        for ref in (self.default_size, base.get("size")):
            if size and ref and abs(size - ref) < 0.05: size = None
        if size: size = round(size, 2)
        if color is not None and color == base.get("color"): color = None
        if color == "000000" and "color" not in base: color = None
        st = Style(bold=bool(r.get("bold")), italic=bool(r.get("italic")), underline=bool(r.get("underline")), color=color,
                   size=size, font=font, fill=r.get("fill"), halign=r.get("halign"), valign=r.get("valign"), wrap=bool(r.get("wrap")),
                   left=r.get("left"), right=r.get("right"), top=r.get("top"), bottom=r.get("bottom"),
                   number_format=self.numfmt.get(r.get("data") or ""))
        self.cache[name] = st
        return st

    def width_chars(self, name: str | None) -> float | None:
        inch = _length_to_inches(self.resolved(name).get("col_width"))
        return max(0.0, (inch * 96 - 5) / 7) if inch else None

    def height_pts(self, name: str | None) -> float | None:
        r = self.resolved(name)
        if r.get("optimal") != "false":
            return None
        inch = _length_to_inches(r.get("row_height"))
        return inch * 72 if inch else None


def _border(text: str | None):
    if not text or text.strip() == "none":
        return None
    parts = text.split()
    width = _length_to_inches(parts[0]) if parts else None
    pts = (width or 0) * 72
    style = next((x for x in parts if x in ("solid", "dashed", "dotted", "double", "hidden", "none")), "solid")
    if style in ("none", "hidden"):
        return None
    color = next((x[1:].upper() for x in parts if x.startswith("#")), None)
    if style == "double": return ("double", color)
    if style in ("dashed", "dotted"): return (style, color)
    return ("hair" if pts < 0.3 else "thin" if pts <= 0.9 else "medium" if pts <= 1.8 else "thick", color)


def _text(el: ET.Element) -> str:
    out = [el.text or ""]
    for ch in el:
        t = ch.tag
        if t == q("text", "s"): out.append(" " * int(ch.get(q("text", "c"), "1")))
        elif t == q("text", "tab"): out.append("\t")
        elif t == q("text", "line-break"): out.append("\n")
        else: out.append(_text(ch))
        out.append(ch.tail or "")
    return "".join(out)


def _cell_text(cell: ET.Element) -> str:
    return "\n".join(_text(p) for p in cell if p.tag == q("text", "p"))


_DUR = re.compile(r"^P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$")


def _cell_value(cell: ET.Element):
    vt = cell.get(q("office", "value-type"))
    cx = cell.get(q("calcext", "value-type"))
    if cx == "error":
        return XlError(_cell_text(cell) or "#VALUE!")
    if vt in ("float", "percentage", "currency"):
        v = float(cell.get(q("office", "value"), "0"))
        return int(v) if v.is_integer() and abs(v) < 1e15 else v
    if vt == "date":
        raw = cell.get(q("office", "date-value"), "")
        d = dt.datetime.fromisoformat(raw)
        return d.date() if "T" not in raw else d
    if vt == "time":
        m = _DUR.match(cell.get(q("office", "time-value"), ""))
        if not m:
            return None
        days, h, mi, s = (float(g) if g else 0.0 for g in m.groups())
        total = ((days * 24 + h) * 60 + mi) * 60 + s
        if total < 86400:
            return (dt.datetime.min + dt.timedelta(seconds=total)).time()
        return dt.timedelta(seconds=total)
    if vt == "boolean":
        return cell.get(q("office", "boolean-value")) == "true"
    if vt == "string":
        sv = cell.get(q("office", "string-value"))
        return sv if sv is not None else _cell_text(cell)
    t = _cell_text(cell)
    return t if t else None


def _load_styles(path: Path, styles: _Styles) -> None:
    with zipfile.ZipFile(path) as zf:
        if "styles.xml" not in zf.namelist():
            return
        with zf.open("styles.xml") as fh:
            for _, el in ET.iterparse(fh, events=("end",)):
                if el.tag == q("style", "default-style") and el.get(q("style", "family")) == "table-cell":
                    for ch in el:
                        if ch.tag == q("style", "text-properties"):
                            styles.default_font = ch.get(q("style", "font-name")) or ch.get(q("fo", "font-family"))
                            sz = ch.get(q("fo", "font-size"))
                            styles.default_size = (_length_to_inches(sz) or 0) * 72 or None if sz else None
                elif el.tag == q("style", "style"):
                    styles.add(el)
                elif el.tag.startswith("{%s}" % NS["number"]) and el.tag.endswith("-style"):
                    n = el.get(q("style", "name"))
                    if n and (f := _numfmt_from_xml(el)):
                        styles.numfmt[n] = f


MAX_REPEAT = 16_384
MAX_EMPTY_REPEAT = 10_000
MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384


def _walk(path: Path, rich: bool, max_rows: int = MAX_ROWS, max_cols: int = MAX_COLUMNS):
    """Yield ('sheet', name) | ('col', width, repeat, default_style) | ('row', cells, repeat, height) | ('merge', r1,c1,r2,c2)."""
    styles = _Styles()
    if rich:
        _load_styles(path, styles)
    zf = zipfile.ZipFile(path)
    try:
        fh = zf.open("content.xml")
        stack: list[ET.Element] = []
        row_no = 0
        col_defaults: list[str | None] = []
        in_auto = False
        for ev, el in ET.iterparse(fh, events=("start", "end")):
            tag = el.tag
            if ev == "start":
                stack.append(el)
                if tag == q("office", "automatic-styles"): in_auto = True
                elif tag == q("table", "table"):
                    row_no, col_defaults = 0, []
                    yield ("sheet", el.get(q("table", "name"), "Sheet"))
                continue
            stack.pop()
            if tag == q("office", "automatic-styles"):
                in_auto = False
            elif in_auto and rich:
                if tag == q("style", "style"):
                    styles.add(el)
                elif tag.startswith("{%s}" % NS["number"]) and tag.endswith("-style"):
                    n = el.get(q("style", "name"))
                    if n and (f := _numfmt_from_xml(el)): styles.numfmt[n] = f
            elif tag == q("table", "table-column") and rich:
                rep = min(int(el.get(q("table", "number-columns-repeated"), "1")), MAX_REPEAT)
                w = styles.width_chars(el.get(q("table", "style-name")))
                default = el.get(q("table", "default-cell-style-name"))
                col_defaults.extend([default] * rep)
                yield ("col", w, rep, default)
            elif tag == q("table", "table-row"):
                rrep = int(el.get(q("table", "number-rows-repeated"), "1"))
                if rrep < 1 or rrep > max_rows - row_no:
                    raise AppError("too_many_rows", 422, max=max_rows)
                height = styles.height_pts(el.get(q("table", "style-name"))) if rich else None
                cells: list = []
                col_no = 0
                for cell in el:
                    if cell.tag not in (q("table", "table-cell"), q("table", "covered-table-cell")):
                        continue
                    crep = int(cell.get(q("table", "number-columns-repeated"), "1"))
                    if crep < 1 or crep > MAX_REPEAT or col_no + crep > max_cols:
                        raise AppError("too_many_columns", 422, max=max_cols)
                    covered = cell.tag == q("table", "covered-table-cell")
                    value = None if covered else _cell_value(cell)
                    formula = None
                    if not covered and (f := cell.get(q("table", "formula"))):
                        formula = ods_to_excel(f)
                    sname = cell.get(q("table", "style-name"))
                    if rich and not sname and col_no < len(col_defaults):
                        sname = col_defaults[col_no]
                    st = styles.style(sname) if rich else None
                    visible = st is not None and (bool(st.fill) or any(st.borders))
                    empty = value is None and formula is None and (not visible or crep > 256)
                    if not empty or covered:
                        obj = None if (covered or empty) else Cell(value, formula, None if (st is None or st.is_plain()) else st)
                        if obj is not None or True:
                            while len(cells) < col_no:
                                cells.append(None)
                            for _ in range(crep if not empty else 0):
                                cells.append(obj)
                    cs, rs = int(cell.get(q("table", "number-columns-spanned"), "1")), int(cell.get(q("table", "number-rows-spanned"), "1"))
                    if rich and not covered and (cs > 1 or rs > 1):
                        yield ("merge", row_no + 1, col_no + 1, row_no + rs, col_no + cs)
                    col_no += crep
                while cells and cells[-1] is None:
                    cells.pop()
                if not cells and rrep > MAX_EMPTY_REPEAT:
                    raise AppError("too_many_rows", 422, max=MAX_EMPTY_REPEAT)
                yield ("row", cells, rrep, height)
                row_no += rrep
                if stack:
                    stack[-1].remove(el)
                el.clear()
    except zipfile.BadZipFile:
        raise AppError("invalid_spreadsheet", 422)
    except ET.ParseError:
        raise AppError("invalid_spreadsheet", 422)
    finally:
        zf.close()


def _emit_rows(events):
    """Turn row events into rows, dropping trailing empty rows and compressing huge empty repeats."""
    pending = 0
    for ev in events:
        if ev[0] != "row":
            continue
        _, cells, rep, _ = ev
        if not cells:
            pending += rep
            continue
        for _ in range(pending):
            yield []
        pending = 0
        for _ in range(min(rep, MAX_REPEAT)):
            yield list(cells)


def read(path: Path, streaming: bool, max_rows: int = MAX_ROWS, max_cols: int = MAX_COLUMNS) -> Workbook:
    try:
        with zipfile.ZipFile(path) as zf:
            if zf.read("mimetype").strip() != b"application/vnd.oasis.opendocument.spreadsheet":
                raise AppError("invalid_spreadsheet", 422)
    except AppError:
        raise
    except Exception:
        raise AppError("invalid_spreadsheet", 422)
    if streaming:
        names = [ev[1] for ev in _walk(path, False, max_rows, max_cols) if ev[0] == "sheet"]

        def make(idx: int):
            def rows():
                current = -1
                def sheet_events():
                    nonlocal current
                    for ev in _walk(path, False, max_rows, max_cols):
                        if ev[0] == "sheet":
                            current += 1
                            continue
                        if current == idx:
                            yield ev
                        elif current > idx:
                            return
                yield from _emit_rows(sheet_events())
            return rows

        wb = Workbook([Sheet(n, make(i)) for i, n in enumerate(names)], rich=False, mode="streaming")
        wb.warn("streaming_no_formatting")
        return wb
    sheets_data: list[dict] = []
    for ev in _walk(path, True, max_rows, max_cols):
        if ev[0] == "sheet":
            sheets_data.append({"name": ev[1], "events": [], "merges": [], "widths": {}, "heights": {}, "cols": 0})
        elif ev[0] == "col":
            d = sheets_data[-1]
            for i in range(ev[2]):
                d["cols"] += 1
                if ev[1] and ev[1] > 0:
                    d["widths"][d["cols"]] = ev[1]
        elif ev[0] == "merge":
            sheets_data[-1]["merges"].append(ev[1:])
        else:
            sheets_data[-1]["events"].append(ev)
    sheets = []
    for d in sheets_data:
        r_no, heights = 0, {}
        for ev in d["events"]:
            if ev[3] and ev[1]:
                for k in range(min(ev[2], 50)):
                    heights[r_no + k + 1] = ev[3]
            r_no += ev[2]
        grid = list(_emit_rows(d["events"]))
        widths = {c: w for c, w in d["widths"].items() if abs(w - 8.43) > 0.8 or True}
        sheets.append(Sheet(d["name"], (lambda g=grid: iter(g)), [tuple(m) for m in d["merges"]], widths, heights))
    return Workbook(sheets, rich=True, mode="full")


# ---- writer ---------------------------------------------------------------------------------------
_BORDER_W = {"hair": "0.25pt", "thin": "0.5pt", "medium": "1.5pt", "thick": "2.25pt", "dashed": "0.5pt", "dotted": "0.5pt", "double": "1.5pt"}
_TOK = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|yyyy|yy|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|AM/PM|A/P|.', re.I)


def _attr(v: str) -> str:
    return quoteattr(v)


def _excel_to_data_style(fmt: str, name: str) -> str | None:
    """Build an ODF number/date/time style for an Excel format string (common formats only)."""
    base = fmt.split(";")[0]
    stripped = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", base)
    if re.search(r"[ydhs]|am/pm", stripped, re.I) and not re.search(r"E[+-]", stripped, re.I):
        toks = _TOK.findall(base)
        out, has_date, has_time, prev_time = [], False, False, False
        for i, t in enumerate(toks):
            low = t.lower()
            nxt = next((x.lower() for x in toks[i + 1:] if x.lower() not in (":", " ")), "")
            if low in ("yyyy", "yy"): out.append(f'<number:year{" number:style=\"long\"" if low == "yyyy" else ""}/>'); has_date = True
            elif low in ("mmmm", "mmm"): out.append(f'<number:month number:textual="true"{" number:style=\"long\"" if low == "mmmm" else ""}/>'); has_date = True
            elif low in ("mm", "m"):
                if prev_time or nxt.startswith("s"):
                    out.append(f'<number:minutes{" number:style=\"long\"" if low == "mm" else ""}/>'); has_time = True
                else:
                    out.append(f'<number:month{" number:style=\"long\"" if low == "mm" else ""}/>'); has_date = True
            elif low in ("dd", "d"): out.append(f'<number:day{" number:style=\"long\"" if low == "dd" else ""}/>'); has_date = True
            elif low in ("dddd", "ddd"): out.append(f'<number:day-of-week{" number:style=\"long\"" if low == "dddd" else ""}/>'); has_date = True
            elif low in ("hh", "h"): out.append(f'<number:hours{" number:style=\"long\"" if low == "hh" else ""}/>'); has_time = True
            elif low in ("ss", "s"): out.append(f'<number:seconds{" number:style=\"long\"" if low == "ss" else ""}/>'); has_time = True
            elif low in ("am/pm", "a/p"): out.append("<number:am-pm/>")
            elif t.startswith("["): has_time = has_time or bool(re.match(r"\[[hms]+\]", low)); out.append("<number:hours/>" if low == "[h]" else "")
            else:
                lit = t[1:] if t.startswith("\\") else t.strip('"')
                if lit: out.append(f"<number:text>{escape(lit)}</number:text>")
            prev_time = low in ("hh", "h", "[h]") or (prev_time and low in (":", " "))
        kind = "time-style" if has_time and not has_date else "date-style"
        trunc = ' number:truncate-on-overflow="false"' if "[h]" in base.lower() else ""
        return f'<number:{kind} style:name="{name}"{trunc}>{"".join(out)}</number:{kind}>'
    if re.search(r"[0#]", stripped):
        percent = "%" in stripped
        sci = re.search(r"E[+-]0+", stripped, re.I)
        frac = re.search(r"\.([0#?]+)", stripped)
        dp = len(frac.group(1)) if frac else 0
        intpart = re.split(r"[.E]", stripped, maxsplit=1, flags=re.I)[0]
        grouping = "," in intpart
        mi = max(1, intpart.count("0"))
        pre_m = re.match(r'^(.*?)[0#]', base)
        prefix = re.sub(r'[\\"]|\[\$([^\]\-]*)[^\]]*\]', lambda m: m.group(1) or "", pre_m.group(1)) if pre_m else ""
        suf_m = re.search(r'[0#?%]([^0#?%]*)$', base)
        suffix = re.sub(r'[\\"]|\[\$([^\]\-]*)[^\]]*\]', lambda m: m.group(1) or "", suf_m.group(1)) if suf_m else ""
        num = (f'<number:scientific-number number:decimal-places="{dp}" number:min-integer-digits="{mi}" number:min-exponent-digits="2"/>' if sci
               else f'<number:number number:decimal-places="{dp}" number:min-decimal-places="{dp}" number:min-integer-digits="{mi}"{" number:grouping=\"true\"" if grouping else ""}/>')
        pre = f"<number:text>{escape(prefix)}</number:text>" if prefix.strip() else ""
        suf = f"<number:text>{escape(suffix)}</number:text>" if suffix.strip() else ""
        if percent:
            return f'<number:percentage-style style:name="{name}">{pre}{num}<number:text>%</number:text></number:percentage-style>'
        return f'<number:number-style style:name="{name}">{pre}{num}{suf}</number:number-style>'
    return None


class _Registry:
    def __init__(self) -> None:
        self.cells: dict[Style, str] = {}
        self.data: dict[str, str] = {}
        self.data_xml: list[str] = []
        self.cols: dict[float, str] = {}
        self.rows: dict[float, str] = {}

    def data_style(self, fmt: str) -> str | None:
        if fmt not in self.data:
            name = f"N{len(self.data) + 1}"
            xml = _excel_to_data_style(fmt, name)
            if xml is None:
                self.data[fmt] = ""
                return None
            self.data[fmt] = name
            self.data_xml.append(xml)
        return self.data[fmt] or None

    def cell(self, st: Style) -> str | None:
        if st.is_plain():
            return None
        if st not in self.cells:
            self.cells[st] = f"ce{len(self.cells) + 1}"
        return self.cells[st]

    def col(self, chars: float) -> str:
        w = round(chars, 2)
        return self.cols.setdefault(w, f"co{len(self.cols) + 1}")

    def row(self, pts: float) -> str:
        h = round(pts, 2)
        return self.rows.setdefault(h, f"ro{len(self.rows) + 1}")

    def xml(self) -> str:
        datas = {st: (self.data_style(st.number_format) if st.number_format else None) for st in self.cells}
        out = list(self.data_xml)
        for st, name in self.cells.items():
            data = datas[st]
            cp = []
            if st.fill: cp.append(f'fo:background-color="#{st.fill}"')
            for side in ("left", "right", "top", "bottom"):
                b = getattr(st, side)
                if b:
                    kind = b[0] if b[0] in ("dashed", "dotted", "double") else "solid"
                    cp.append(f'fo:border-{side}="{_BORDER_W[b[0]]} {kind} #{b[1] or "000000"}"')
            if st.valign: cp.append(f'style:vertical-align="{ {"top": "top", "center": "middle", "bottom": "bottom"}[st.valign] }"')
            if st.wrap: cp.append('fo:wrap-option="wrap"')
            tp = []
            if st.bold: tp.append('fo:font-weight="bold"')
            if st.italic: tp.append('fo:font-style="italic"')
            if st.underline: tp.append('style:text-underline-style="solid" style:text-underline-width="auto" style:text-underline-color="font-color"')
            if st.color: tp.append(f'fo:color="#{st.color}"')
            if st.size: tp.append(f'fo:font-size="{st.size:g}pt"')
            if st.font: tp.append(f"fo:font-family={_attr(st.font)}")
            body = ""
            if cp: body += f'<style:table-cell-properties {" ".join(cp)}/>'
            if st.halign: body += f'<style:paragraph-properties fo:text-align="{ {"left": "left", "right": "right", "center": "center", "justify": "justify"}[st.halign] }"/>'
            if tp: body += f'<style:text-properties {" ".join(tp)}/>'
            ds = f' style:data-style-name="{data}"' if data else ""
            out.append(f'<style:style style:name="{name}" style:family="table-cell" style:parent-style-name="Default"{ds}>{body}</style:style>')
        for w, name in self.cols.items():
            out.append(f'<style:style style:name="{name}" style:family="table-column"><style:table-column-properties style:column-width="{(w * 7 + 5) / 96:.4f}in"/></style:style>')
        for h, name in self.rows.items():
            out.append(f'<style:style style:name="{name}" style:family="table-row"><style:table-row-properties style:row-height="{h / 72:.4f}in" style:use-optimal-row-height="false"/></style:style>')
        return "".join(out)


def _p(text: str) -> str:
    """Paragraphs for a cell text, keeping runs of spaces and tabs."""
    text = _ILLEGAL.sub("", text)
    paras = []
    for line in text.split("\n"):
        line = escape(line).replace("\t", "<text:tab/>")
        line = re.sub(r"(?<= ) | (?= )|^ | $", lambda m: "<text:s/>", line) if "  " in line or line.startswith(" ") or line.endswith(" ") else line
        paras.append(f"<text:p>{line}</text:p>")
    return "".join(paras)


def _cell_xml(cell: Cell, reg: _Registry, wb: Workbook, extra: str = "") -> str:
    from .csvio import text_of
    v = cell.value
    st = cell.style or PLAIN
    nf = st.number_format or date_default_format(v)
    if nf != st.number_format:
        st = Style(**{**st.__dict__, "number_format": nf})
    attrs = extra
    name = reg.cell(st)
    if name:
        attrs += f' table:style-name="{name}"'
    if cell.formula:
        attrs += f" table:formula={_attr(excel_to_ods(cell.formula))}"
    if v is None:
        return f"<table:table-cell{attrs}/>"
    if isinstance(v, XlError):
        return f'<table:table-cell{attrs} office:value-type="string" office:string-value={_attr(str(v))} calcext:value-type="error"><text:p>{escape(str(v))}</text:p></table:table-cell>'
    if isinstance(v, bool):
        return f'<table:table-cell{attrs} office:value-type="boolean" office:boolean-value="{"true" if v else "false"}" calcext:value-type="boolean"><text:p>{"TRUE" if v else "FALSE"}</text:p></table:table-cell>'
    if isinstance(v, (int, float)):
        if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
            return f"<table:table-cell{attrs}/>"
        pct = bool(nf and "%" in nf and not re.search(r'"[^"]*%[^"]*"', nf))
        vt = "percentage" if pct else "float"
        return f'<table:table-cell{attrs} office:value-type="{vt}" office:value="{v!r}" calcext:value-type="{vt}"><text:p>{escape(text_of(v))}</text:p></table:table-cell>'
    if isinstance(v, dt.datetime):
        return f'<table:table-cell{attrs} office:value-type="date" office:date-value="{v.isoformat(timespec="seconds")}" calcext:value-type="date"><text:p>{v.isoformat(sep=" ", timespec="seconds")}</text:p></table:table-cell>'
    if isinstance(v, dt.date):
        return f'<table:table-cell{attrs} office:value-type="date" office:date-value="{v.isoformat()}" calcext:value-type="date"><text:p>{v.isoformat()}</text:p></table:table-cell>'
    if isinstance(v, (dt.time, dt.timedelta)):
        secs = (v.hour * 3600 + v.minute * 60 + v.second + v.microsecond / 1e6) if isinstance(v, dt.time) else v.total_seconds()
        h, rem = divmod(secs, 3600)
        m, s = divmod(rem, 60)
        return f'<table:table-cell{attrs} office:value-type="time" office:time-value="PT{int(h):02d}H{int(m):02d}M{s:06.3f}S" calcext:value-type="time"><text:p>{text_of(v)}</text:p></table:table-cell>'
    text = str(v)
    if len(text) > 1_000_000:
        wb.warn("text_truncated")
        text = text[:1_000_000]
    return f'<table:table-cell{attrs} office:value-type="string" calcext:value-type="string">{_p(text)}</table:table-cell>'


_NSDECL = " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items())
_MANIFEST = ('<?xml version="1.0" encoding="UTF-8"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
             '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
             '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
             '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
             '<manifest:file-entry manifest:full-path="meta.xml" manifest:media-type="text/xml"/></manifest:manifest>')
_STYLES = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {_NSDECL} office:version="1.2"><office:styles>'
           '<style:default-style style:family="table-cell"><style:text-properties fo:font-family="Calibri" fo:font-size="11pt"/></style:default-style>'
           '<style:style style:name="Default" style:family="table-cell"/></office:styles></office:document-styles>')
_META = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-meta {_NSDECL} office:version="1.2"><office:meta>'
         '<meta:generator xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0">FileMaster</meta:generator></office:meta></office:document-meta>')


def write(wb: Workbook, out: Path) -> dict:
    reg = _Registry()
    work = Path(tempfile.mkdtemp(prefix="ods_", dir=out.parent))
    used: set[str] = set()
    tables: list[tuple[str, Path, int, Sheet]] = []
    rows_total = 0
    try:
        for i, sh in enumerate(wb.sheets):
            anchors = {(r1, c1): (r2 - r1 + 1, c2 - c1 + 1) for (r1, c1, r2, c2) in sh.merges}
            covered = {(r, c) for (r1, c1, r2, c2) in sh.merges for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)} - set(anchors)
            tmp = work / f"sheet{i}.xml"
            ncols, empty_run = 0, 0
            with open(tmp, "w", encoding="utf-8") as fh:
                for r, row in enumerate(sh.rows(), start=1):
                    if r > MAX_ROWS:
                        raise AppError("too_many_rows", 422, max=MAX_ROWS)
                    if len(row) > MAX_COLUMNS:
                        raise AppError("too_many_columns", 422, max=MAX_COLUMNS)
                    rows_total += 1
                    ncols = max(ncols, len(row))
                    height = sh.row_heights.get(r)
                    has_merge_cover = any((r, c) in covered for c in range(1, len(row) + 1)) or any(k[0] == r for k in anchors)
                    if not row and height is None and not has_merge_cover:
                        empty_run += 1
                        continue
                    if empty_run:
                        fh.write(f'<table:table-row table:number-rows-repeated="{empty_run}"><table:table-cell/></table:table-row>')
                        empty_run = 0
                    rattr = f' table:style-name="{reg.row(height)}"' if height else ""
                    fh.write(f"<table:table-row{rattr}>")
                    gap = 0
                    last = max(len(row), max((c for (rr, c) in list(covered) + list(anchors) if rr == r), default=0))
                    for c in range(1, last + 1):
                        cell = row[c - 1] if c <= len(row) else None
                        if (r, c) in covered:
                            if gap:
                                fh.write(f'<table:table-cell table:number-columns-repeated="{gap}"/>' if gap > 1 else "<table:table-cell/>")
                                gap = 0
                            fh.write("<table:covered-table-cell/>")
                            continue
                        if cell is None and (r, c) not in anchors:
                            gap += 1
                            continue
                        if gap:
                            fh.write(f'<table:table-cell table:number-columns-repeated="{gap}"/>' if gap > 1 else "<table:table-cell/>")
                            gap = 0
                        extra = ""
                        if (r, c) in anchors:
                            rs, cs = anchors[(r, c)]
                            extra = f' table:number-columns-spanned="{cs}" table:number-rows-spanned="{rs}"'
                        fh.write(_cell_xml(cell or Cell(), reg, wb, extra))
                    fh.write("</table:table-row>")
            for w in sh.col_widths.values():
                reg.col(w)
            tables.append((safe_sheet_name(sh.name, used), tmp, max(ncols, max(sh.col_widths, default=0)), sh))
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.spreadsheet", compress_type=zipfile.ZIP_STORED)
            zf.writestr("META-INF/manifest.xml", _MANIFEST)
            zf.writestr("styles.xml", _STYLES)
            zf.writestr("meta.xml", _META)
            with zf.open("content.xml", "w", force_zip64=True) as cz:
                cz.write((f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_NSDECL} office:version="1.2">'
                          f"<office:automatic-styles>{reg.xml()}</office:automatic-styles><office:body><office:spreadsheet>").encode())
                for name, tmp, ncols, sh in tables:
                    cz.write(f"<table:table table:name={_attr(name)}>".encode())
                    for c in range(1, ncols + 1):
                        w = sh.col_widths.get(c)
                        cz.write((f'<table:table-column table:style-name="{reg.col(w)}"/>' if w else "<table:table-column/>").encode())
                    with open(tmp, "rb") as fh:
                        shutil.copyfileobj(fh, cz, 1 << 20)
                    cz.write(b"</table:table>")
                cz.write(b"</office:spreadsheet></office:body></office:document-content>")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"rows": rows_total, "sheets": len(wb.sheets)}
