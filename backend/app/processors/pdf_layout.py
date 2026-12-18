"""PDF layout analysis: turns a PDF page into paragraphs, images and *tables with real structure*.

The result is a neutral page model (see PageModel) consumed by the DOCX writer. Tables come from PyMuPDF's
table finder (ruled and text-aligned tables, merged cells as spans) and are enriched with widths, row heights,
borders, shading, alignment and run formatting taken from the page's vector drawings and text spans.
Scanned pages are OCR'd with Tesseract first (see ocr_page), then analysed by the same code.
"""
from __future__ import annotations

import bisect
import re
import shutil
import statistics
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from app.core.config import get_settings
from app.core.errors import AppError

_XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_BULLET = re.compile(r"^\s*([•▪◦●○■□‣·–—\-\*o])\s+(?=\S)")
_NUMBERED = re.compile(r"^\s*(\(?\d{1,3}[\.\)]|[a-zA-Z][\.\)])\s+(?=\S)")
_FONT_MAP = {"helvetica": "Arial", "arial": "Arial", "times": "Times New Roman", "timesnewroman": "Times New Roman",
             "courier": "Courier New", "couriernew": "Courier New", "symbol": "Symbol", "calibri": "Calibri",
             "cambria": "Cambria", "verdana": "Verdana", "tahoma": "Tahoma", "georgia": "Georgia", "nimbussans": "Arial",
             "nimbusroman": "Times New Roman", "liberationsans": "Arial", "liberationserif": "Times New Roman"}


# ---- model ---------------------------------------------------------------------------------------------
@dataclass
class Run:
    text: str
    font: str | None = None
    size: float | None = None
    bold: bool = False
    italic: bool = False
    color: str | None = None  # RRGGBB
    br_before: bool = False


@dataclass
class Para:
    runs: list[Run]
    bbox: tuple
    align: str = "left"
    left_indent: float = 0.0
    first_indent: float = 0.0
    space_before: float = 0.0
    heading: int = 0
    bullet: bool = False


@dataclass
class Picture:
    data: bytes
    bbox: tuple
    ext: str = "png"


@dataclass
class Border:
    width: float
    color: str
    dashed: bool = False


@dataclass
class TCell:
    r1: int
    c1: int
    r2: int
    c2: int
    paras: list[Para] = field(default_factory=list)
    fill: str | None = None
    top: Border | None = None
    bottom: Border | None = None
    left: Border | None = None
    right: Border | None = None
    valign: str = "top"
    text: str = ""


@dataclass
class TableModel:
    bbox: tuple
    xs: list[float]  # column boundaries
    ys: list[float]  # row boundaries
    cells: list[TCell]
    ruled: bool = True
    header_rows: int = 0
    cell_margin: float = 4.0

    @property
    def rows(self) -> int:
        return len(self.ys) - 1

    @property
    def cols(self) -> int:
        return len(self.xs) - 1


@dataclass
class PageModel:
    width: float
    height: float
    items: list = field(default_factory=list)  # Para | Picture | TableModel, in reading order
    margins: tuple = (54.0, 54.0, 54.0, 54.0)  # left, top, right, bottom
    ocr: bool = False
    warnings: list[str] = field(default_factory=list)


# ---- text helpers ----------------------------------------------------------------------------------------
def clean(text: str) -> str:
    out = []
    for ch in text:
        o = ord(ch)
        if 0xFB00 <= o <= 0xFB06 or 0xFB50 <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF:
            ch = unicodedata.normalize("NFKC", ch)
        out.append(ch)
    return _XML_BAD.sub("", "".join(out).replace("\xad", ""))


def font_info(name: str, flags: int) -> tuple[str | None, bool, bool]:
    base = re.sub(r"^[A-Z]{6}\+", "", name or "")
    low = base.lower()
    bold = bool(flags & 16) or any(k in low for k in ("bold", "black", "heavy", "semibold"))
    italic = bool(flags & 2) or any(k in low for k in ("italic", "oblique"))
    family = re.split(r"[-,]", base)[0]
    key = re.sub(r"[^a-z]", "", family.lower())
    if "glyphless" in key or not key:
        return None, bold, italic
    return _FONT_MAP.get(key, re.sub(r"(?<=[a-z])(?=[A-Z])", " ", family)), bold, italic


def hex_color(c: int | None) -> str | None:
    if c is None or c == 0:
        return None
    return "%06X" % (c & 0xFFFFFF)


def _spans_to_runs(line: dict) -> list[Run]:
    runs: list[Run] = []
    for sp in line.get("spans", []):
        text = clean(sp.get("text", ""))
        if not text:
            continue
        font, bold, italic = font_info(sp.get("font", ""), sp.get("flags", 0))
        run = Run(text, font, round(sp.get("size", 11), 1), bold, italic, hex_color(sp.get("color")))
        if runs and (runs[-1].font, runs[-1].size, runs[-1].bold, runs[-1].italic, runs[-1].color) == (run.font, run.size, run.bold, run.italic, run.color):
            runs[-1].text += text
        else:
            runs.append(run)
    return runs


def _inside(bbox, rect, pad=1.5) -> bool:
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return rect[0] - pad <= cx <= rect[2] + pad and rect[1] - pad <= cy <= rect[3] + pad



# ---- lines made of atoms (characters or OCR words) so they can be split at cell boundaries -------------------------
def make_line(atoms: list, join: str, y0: float, y1: float) -> dict:
    """atoms: [(text, x0, x1, style)] with style = (font, flags, size, color)."""
    spans: list[dict] = []
    for text, x0, x1, st in atoms:
        if spans and spans[-1]["_st"] == st:
            spans[-1]["text"] += join + text
        else:
            spans.append({"text": text, "font": st[0], "flags": st[1], "size": st[2], "color": st[3], "_st": st})
    return {"bbox": (min(a[1] for a in atoms), y0, max(a[2] for a in atoms), y1), "spans": spans, "atoms": atoms, "join": join, "y": (y0, y1)}


def split_line(line: dict, cuts: list[float]) -> list[dict]:
    if not cuts or "atoms" not in line:
        return [line]
    groups: list[list] = []
    last = None
    for a in line["atoms"]:
        k = bisect.bisect(cuts, (a[1] + a[2]) / 2)
        if k != last:
            groups.append([])
            last = k
        groups[-1].append(a)
    if len(groups) == 1:
        return [line]
    return [make_line(g, line["join"], *line["y"]) for g in groups if line["join"].join(a[0] for a in g).strip()]


def lines_from_rawdict(data: dict) -> list[list[dict]]:
    blocks = []
    for b in data["blocks"]:
        if b["type"] != 0:
            continue
        lines = []
        for ln in b["lines"]:
            atoms = []
            for sp in ln["spans"]:
                st = (sp.get("font", ""), sp.get("flags", 0), round(sp.get("size", 11), 1), sp.get("color", 0))
                for ch in sp.get("chars", []):
                    atoms.append((ch["c"], ch["bbox"][0], ch["bbox"][2], st))
            if atoms and "".join(a[0] for a in atoms).strip():
                lines.append(make_line(atoms, "", ln["bbox"][1], ln["bbox"][3]))
        if lines:
            blocks.append(lines)
    return blocks


# ---- vector drawings: fills and strokes ----------------------------------------------------------------------
def _drawings(page: pymupdf.Page):
    fills, hsegs, vsegs, thin_h, thin_v = [], [], [], [], []
    for d in page.get_drawings():
        stroke, fill, width = d.get("color"), d.get("fill"), d.get("width") or 0.5
        dashed = bool(d.get("dashes")) and d.get("dashes") not in ("[] 0", "[ ] 0")
        for it in d["items"]:
            if it[0] == "re" or it[0] == "qu":
                r = it[1].rect if it[0] == "qu" else it[1]
                if fill is not None and d["type"] in ("f", "fs") and not _is_white(fill):
                    fills.append((tuple(r), "%02X%02X%02X" % tuple(round(v * 255) for v in fill[:3])))
                if stroke is not None and d["type"] in ("s", "fs"):
                    col = "%02X%02X%02X" % tuple(round(v * 255) for v in stroke[:3])
                    b = Border(width, col, dashed)
                    hsegs += [(r.y0, r.x0, r.x1, b), (r.y1, r.x0, r.x1, b)]
                    vsegs += [(r.x0, r.y0, r.y1, b), (r.x1, r.y0, r.y1, b)]
                elif fill is not None and d["type"] == "f" and (r.height < 1.6 or r.width < 1.6):
                    # thin filled rectangle = a rule drawn as a fill
                    col = "%02X%02X%02X" % tuple(round(v * 255) for v in fill[:3])
                    b = Border(max(r.height, r.width, 0.5), col)
                    if r.height < r.width:
                        seg = ((r.y0 + r.y1) / 2, r.x0, r.x1, b)
                        hsegs.append(seg)
                        thin_h.append(seg)
                    else:
                        seg = ((r.x0 + r.x1) / 2, r.y0, r.y1, b)
                        vsegs.append(seg)
                        thin_v.append(seg)
            elif it[0] == "l" and stroke is not None:
                p1, p2 = it[1], it[2]
                col = "%02X%02X%02X" % tuple(round(v * 255) for v in stroke[:3])
                b = Border(width, col, dashed)
                if abs(p1.y - p2.y) < 0.8:
                    hsegs.append(((p1.y + p2.y) / 2, min(p1.x, p2.x), max(p1.x, p2.x), b))
                elif abs(p1.x - p2.x) < 0.8:
                    vsegs.append(((p1.x + p2.x) / 2, min(p1.y, p2.y), max(p1.y, p2.y), b))
    return fills, hsegs, vsegs, thin_h, thin_v


def _is_white(c) -> bool:
    return all(v > 0.97 for v in c[:3])


def _edge(segs, pos, a0, a1, tol=1.6):
    """Border covering the cell edge at `pos` between a0..a1 (collinear segment covering >= 55%)."""
    best, need = None, 0.55 * (a1 - a0)
    for p, s0, s1, b in segs:
        if abs(p - pos) <= tol and min(s1, a1) - max(s0, a0) >= need:
            if best is None or b.width > best.width:
                best = b
    return best


def _cluster(values: list[float], tol: float = 1.8) -> list[float]:
    out: list[float] = []
    for v in sorted(values):
        if out and abs(v - out[-1]) <= tol:
            out[-1] = (out[-1] + v) / 2
        else:
            out.append(v)
    return out


def _index(bounds: list[float], v: float, tol: float = 3.0) -> int:
    best = min(range(len(bounds)), key=lambda i: abs(bounds[i] - v))
    return best


# ---- tables --------------------------------------------------------------------------------------------------------
def _cell_paragraphs(all_lines: list[dict], bbox) -> tuple[list[Para], str, str]:
    """Paragraphs for the text inside a cell, plus its overall horizontal alignment and vertical position."""
    lines = [ln for ln in all_lines if _inside(ln["bbox"], bbox, pad=-0.2)]
    lines.sort(key=lambda l: (round(l["bbox"][1] / 3), l["bbox"][0]))
    if not lines:
        return [], "left", "top"
    x0 = min(l["bbox"][0] for l in lines)
    x1 = max(l["bbox"][2] for l in lines)
    y0 = min(l["bbox"][1] for l in lines)
    y1 = max(l["bbox"][3] for l in lines)
    left_gap, right_gap = x0 - bbox[0], bbox[2] - x1
    if abs(left_gap - right_gap) <= max(3.0, 0.06 * (bbox[2] - bbox[0])) and left_gap > 4:
        align = "center"
    elif right_gap + 2.5 < left_gap and left_gap > 6:
        align = "right"
    else:
        align = "left"
    top_gap, bot_gap = y0 - bbox[1], bbox[3] - y1
    valign = "center" if abs(top_gap - bot_gap) <= 3.2 else ("bottom" if bot_gap + 3.2 < top_gap else "top")
    # one paragraph per visual line group; cell text that wraps stays a single paragraph
    paras: list[Para] = []
    prev_bottom = None
    for ln in lines:
        runs = _spans_to_runs(ln)
        if not runs:
            continue
        gap = (ln["bbox"][1] - prev_bottom) if prev_bottom is not None else 0
        height = ln["bbox"][3] - ln["bbox"][1]
        if paras and gap < 0.45 * height:
            paras[-1].runs[-1].text = paras[-1].runs[-1].text.rstrip() + " "
            runs[0].text = runs[0].text.lstrip()
            paras[-1].runs.extend(runs)
        else:
            paras.append(Para(runs, tuple(ln["bbox"]), align))
        prev_bottom = ln["bbox"][3]
    text = "\n".join("".join(r.text for r in p.runs).strip() for p in paras)
    for p in paras:
        if p.runs:
            p.runs[-1].text = p.runs[-1].text.rstrip()
    return paras, align, valign if text else "top"


def _split_for_cells(lines: list[dict], area, boxes) -> list[dict]:
    """Cut text lines at the cell edges of the rows they cross (never inside a merged cell)."""
    out = []
    for ln in lines:
        if not _inside(ln["bbox"], area, pad=0.5):
            out.append(ln)
            continue
        cy = (ln["bbox"][1] + ln["bbox"][3]) / 2
        cuts = sorted({round(v, 1) for b in boxes if b[1] - 0.5 <= cy <= b[3] + 0.5 for v in (b[0], b[2])
                       if ln["bbox"][0] < v < ln["bbox"][2]})
        out.extend(split_line(ln, cuts))
    return out


def build_table(lines_all, tab, drawings) -> TableModel | None:
    cell_boxes = [tuple(c) for row in tab.rows for c in row.cells if c is not None]
    if not cell_boxes or tab.row_count < 1 or tab.col_count < 1:
        return None
    xs = _cluster([v for b in cell_boxes for v in (b[0], b[2])])
    ys = _cluster([v for b in cell_boxes for v in (b[1], b[3])])
    if len(xs) < 2 or len(ys) < 2:
        return None
    fills, hsegs, vsegs = drawings
    cells: list[TCell] = []
    margins: list[float] = []
    area = (xs[0], ys[0], xs[-1], ys[-1])
    unique_boxes = list(dict.fromkeys(cell_boxes))
    lines_all = _split_for_cells(lines_all, area, unique_boxes)
    for b in unique_boxes:
        c1, c2 = _index(xs, b[0]), _index(xs, b[2]) - 1
        r1, r2 = _index(ys, b[1]), _index(ys, b[3]) - 1
        if c2 < c1 or r2 < r1:
            continue
        cell = TCell(r1, c1, r2, c2)
        cell.paras, align, cell.valign = _cell_paragraphs(lines_all, b)
        cell.text = "\n".join("".join(r.text for r in p.runs) for p in cell.paras)
        if cell.paras and align == "left":
            margins.append(max(0.0, min(p.bbox[0] for p in cell.paras) - b[0]))
        area = (b[2] - b[0]) * (b[3] - b[1])
        covering = [(f, col) for f, col in fills if f[0] <= b[0] + 2 and f[1] <= b[1] + 2 and f[2] >= b[2] - 2 and f[3] >= b[3] - 2
                    and (f[2] - f[0]) * (f[3] - f[1]) <= 1.35 * area]
        if covering:
            cell.fill = min(covering, key=lambda fc: (fc[0][2] - fc[0][0]) * (fc[0][3] - fc[0][1]))[1]
        cell.top = _edge(hsegs, b[1], b[0], b[2])
        cell.bottom = _edge(hsegs, b[3], b[0], b[2])
        cell.left = _edge(vsegs, b[0], b[1], b[3])
        cell.right = _edge(vsegs, b[2], b[1], b[3])
        # alignment of the first paragraph decides the Word paragraph alignment inside the cell
        for p in cell.paras:
            p.align = align
        cells.append(cell)
    if not cells:
        return None
    ruled = any(c.top or c.left or c.bottom or c.right for c in cells)
    margin = statistics.median(margins) if margins else 4.0
    model = TableModel(tuple(tab.bbox), xs, ys, cells, ruled, 0, min(8.0, max(1.5, margin or 3.0)))
    hdr = getattr(tab, "header", None)
    if hdr is not None and getattr(hdr, "external", False) is False and getattr(hdr, "bbox", None):
        model.header_rows = 1 if abs(hdr.bbox[3] - ys[1]) < 3 else 0
    return model


def meaningful(text: str, minimum: int = 3) -> bool:
    """OCR run on a photo or texture returns stray symbols; real text has letters/digits."""
    return sum(ch.isalnum() for ch in text) >= minimum


def _plausible(tab, model: TableModel, text_only: bool) -> bool:
    """Reject text-strategy false positives (ordinary paragraphs) and empty line grids (photos, textures)."""
    if model.rows < 2 or model.cols < 2:
        return False
    filled_cells = sum(1 for c in model.cells if meaningful(c.text, 1))
    if filled_cells < 2 or filled_cells < 0.2 * len(model.cells):
        return False
    if not text_only:
        return True
    filled = sum(1 for c in model.cells if c.text.strip())
    # a text-aligned table: several rows, >=2 columns, mostly filled, short cells
    avg_len = sum(len(c.text) for c in model.cells) / max(1, len(model.cells))
    return model.rows >= 3 and filled >= 0.7 * len(model.cells) and avg_len <= 40


class _Row:
    def __init__(self, cells, bbox):
        self.cells, self.bbox = cells, bbox


class _Tab:
    """Minimal stand-in for a PyMuPDF Table, built from ruling-line segments."""
    header = None

    def __init__(self, rows, bbox, ncols):
        self.rows, self.bbox, self.row_count, self.col_count = rows, bbox, len(rows), ncols


def _covered(segs, pos, a0, a1, tol=2.8, frac=0.6) -> bool:
    need = frac * (a1 - a0)
    return any(abs(p - pos) <= tol and min(s1, a1) - max(s0, a0) >= need for p, s0, s1, _ in segs)


def tables_from_segments(hsegs, vsegs, tol: float = 3.0) -> list[_Tab]:
    """Rebuild tables from ruling lines: connected line groups -> grid -> cells; merged cells = missing borders."""
    items = [("h", y, x0, x1) for y, x0, x1, _ in hsegs] + [("v", x, y0, y1) for x, y0, y1, _ in vsegs]
    if not hsegs or not vsegs or len(items) > 4000:
        return []
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    hs = [i for i, it in enumerate(items) if it[0] == "h"]
    vs = [i for i, it in enumerate(items) if it[0] == "v"]
    for i in hs:
        _, y, x0, x1 = items[i]
        for j in vs:
            _, x, y0, y1 = items[j]
            if x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol:
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(items)):
        groups.setdefault(find(i), []).append(i)
    tabs: list[_Tab] = []
    for members in groups.values():
        gh = [hsegs[hs.index(i)] for i in members if items[i][0] == "h"]
        gv = [vsegs[vs.index(i)] for i in members if items[i][0] == "v"]
        if len(gh) < 2 or len(gv) < 2:
            continue
        xs = _cluster([v[0] for v in gv], 2.5)
        ys = _cluster([h[0] for h in gh], 2.5)
        nr, nc = len(ys) - 1, len(xs) - 1
        if nr < 1 or nc < 1 or nr * nc < 2:
            continue
        cid = list(range(nr * nc))

        def f2(i):
            while cid[i] != i:
                cid[i] = cid[cid[i]]
                i = cid[i]
            return i

        for r in range(nr):
            for c in range(nc):
                if c + 1 < nc and not _covered(gv, xs[c + 1], ys[r], ys[r + 1]):
                    cid[f2(r * nc + c)] = f2(r * nc + c + 1)
                if r + 1 < nr and not _covered(gh, ys[r + 1], xs[c], xs[c + 1]):
                    cid[f2(r * nc + c)] = f2((r + 1) * nc + c)
        for _ in range(4):  # every merged region must be a rectangle: absorb anything inside its bounding box
            comps: dict[int, list[int]] = {}
            for i in range(nr * nc):
                comps.setdefault(f2(i), []).append(i)
            changed = False
            for cells in comps.values():
                rs, cs = [i // nc for i in cells], [i % nc for i in cells]
                for r in range(min(rs), max(rs) + 1):
                    for c in range(min(cs), max(cs) + 1):
                        if f2(r * nc + c) != f2(cells[0]):
                            cid[f2(r * nc + c)] = f2(cells[0])
                            changed = True
            if not changed:
                break
        comps = {}
        for i in range(nr * nc):
            comps.setdefault(f2(i), []).append(i)
        rows = [[None] * nc for _ in range(nr)]
        for cells in comps.values():
            rs, cs = [i // nc for i in cells], [i % nc for i in cells]
            r1, r2, c1, c2 = min(rs), max(rs), min(cs), max(cs)
            rows[r1][c1] = (xs[c1], ys[r1], xs[c2 + 1], ys[r2 + 1])
        tabs.append(_Tab([_Row(rw, (xs[0], ys[i], xs[-1], ys[i + 1])) for i, rw in enumerate(rows)], (xs[0], ys[0], xs[-1], ys[-1]), nc))
    return tabs


def _overlaps(a, b) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > 2 and min(a[3], b[3]) - max(a[1], b[1]) > 2


def _aligned_text_table(lines_all: list[dict]) -> list[TableModel]:
    """Recover short, borderless tables when the installed PyMuPDF finder misses them.

    This deliberately requires three or more rows with the same number of cells and
    stable left edges; a single two-column paragraph can never qualify.
    """
    lines = [line for line in lines_all if "bbox" in line and line.get("spans")]
    lines.sort(key=lambda line: ((line["bbox"][1] + line["bbox"][3]) / 2, line["bbox"][0]))
    rows: list[list[dict]] = []
    for line in lines:
        cy = (line["bbox"][1] + line["bbox"][3]) / 2
        if not rows or abs(cy - sum((item["bbox"][1] + item["bbox"][3]) / 2 for item in rows[-1]) / len(rows[-1])) > 3.0:
            rows.append([line])
        else:
            rows[-1].append(line)
    rows = [sorted(row, key=lambda item: item["bbox"][0]) for row in rows]
    candidates: list[TableModel] = []
    for start, first in enumerate(rows):
        columns = len(first)
        if not 2 <= columns <= 12:
            continue
        chain = [first]
        anchors = [line["bbox"][0] for line in first]
        for row in rows[start + 1:]:
            current = [line["bbox"][0] for line in row]
            if len(row) != columns or any(abs(a - b) > 12 for a, b in zip(anchors, current)):
                break
            chain.append(row)
        if len(chain) < 3:
            continue
        cell_lines = [line for row in chain for line in row]
        if any(len("".join(span.get("text", "") for span in line["spans"]).strip()) > 80 for line in cell_lines):
            continue
        x0 = min(line["bbox"][0] for line in cell_lines)
        x1 = max(line["bbox"][2] for line in cell_lines)
        xs = [x0]
        for col in range(columns - 1):
            left_edge = max(row[col]["bbox"][2] for row in chain)
            right_edge = min(row[col + 1]["bbox"][0] for row in chain)
            if right_edge - left_edge < 4:
                break
            xs.append((left_edge + right_edge) / 2)
        if len(xs) != columns:
            continue
        xs.append(x1)
        ys = [min(line["bbox"][1] for line in chain[0])]
        for previous, following in zip(chain, chain[1:]):
            ys.append((max(line["bbox"][3] for line in previous) + min(line["bbox"][1] for line in following)) / 2)
        ys.append(max(line["bbox"][3] for line in chain[-1]))
        cells: list[TCell] = []
        for r, row in enumerate(chain):
            for c, line in enumerate(row):
                para = _make_para([line], xs[c], 0, x1, 11.0, None)
                if para is None:
                    continue
                text = "".join(run.text for run in para.runs).strip()
                cells.append(TCell(r, c, r, c, paras=[para], text=text))
        if len(cells) < len(chain) * columns * 0.8:
            continue
        model = TableModel((x0, ys[0], x1, ys[-1]), xs, ys, cells, ruled=False)
        first_bold = any(span.get("flags", 0) & 16 for line in chain[0] for span in line["spans"])
        if first_bold:
            model.header_rows = 1
        candidates.append(model)
    return candidates


def find_tables(page, lines_all, drawings, extra_lines=None, rule_segments=None, has_vector=None) -> list[TableModel]:
    """Priority: tables with real vector rulings > tables rebuilt from ruling segments (scans, filled-rect borders)
    > text-aligned (borderless) tables."""
    full = drawings[:3]
    try:
        found = page.find_tables()
    except Exception:
        found = None
    if has_vector is None:
        has_vector = bool(full[1] or full[2])
    ruled_py: list[TableModel] = []
    text_py: list[TableModel] = []
    if found is not None:
        for tab in found.tables:
            m = build_table(lines_all, tab, full)
            if not m:
                continue
            if has_vector and m.ruled and _plausible(tab, m, text_only=False):
                ruled_py.append(m)
            elif _plausible(tab, m, text_only=True):
                text_py.append(m)
    models = list(ruled_py)
    h, v = (rule_segments or ([], []))
    for tab in tables_from_segments(h, v):
        if any(_overlaps(tab.bbox, m.bbox) for m in models):
            continue
        m = build_table(lines_all, tab, full)
        if m and _plausible(tab, m, text_only=False):
            models.append(m)
    for m in text_py:
        if not any(_overlaps(m.bbox, o.bbox) for o in models):
            models.append(m)
    for m in _aligned_text_table(lines_all):
        if not any(_overlaps(m.bbox, o.bbox) for o in models):
            models.append(m)
    return models


# ---- paragraphs, images ----------------------------------------------------------------------------------------------
def _split_block(lines: list[dict]) -> list[list[dict]]:
    """Split a text block into paragraphs on bullets, large gaps and indentation changes."""
    groups: list[list[dict]] = []
    prev = None
    for ln in lines:
        text = "".join(s["text"] for s in ln["spans"]).strip()
        height = max(1.0, ln["bbox"][3] - ln["bbox"][1])
        new = prev is None
        if prev is not None:
            gap = ln["bbox"][1] - prev["bbox"][3]
            if gap > 0.55 * height or _BULLET.match(text) or _NUMBERED.match(text):
                new = True
        if new:
            groups.append([ln])
        else:
            groups[-1].append(ln)
        prev = ln
    return groups


def _make_para(lines: list[dict], margin_l: float, margin_r: float, page_w: float, body_size: float, prev_bottom: float | None) -> Para | None:
    runs_per_line = [_spans_to_runs(l) for l in lines]
    if not any(runs_per_line):
        return None
    x0 = min(l["bbox"][0] for l in lines)
    x1 = max(l["bbox"][2] for l in lines)
    y0, y1 = lines[0]["bbox"][1], lines[-1]["bbox"][3]
    right_edge = x1
    text_w = max(1.0, page_w - margin_l - margin_r)
    runs: list[Run] = []
    for i, rl in enumerate(runs_per_line):
        if not rl:
            continue
        if runs:
            prev_line = lines[i - 1]
            ended_early = prev_line["bbox"][2] < right_edge - 0.12 * max(1.0, x1 - x0) and len(lines) > 1
            if ended_early:
                rl[0].br_before = True
            else:
                runs[-1].text = runs[-1].text.rstrip() + " "
                rl[0].text = rl[0].text.lstrip()
        runs.extend(rl)
    first_text = "".join(r.text for r in runs).strip()
    para = Para(runs, (x0, y0, x1, y1))
    m = _BULLET.match(first_text)
    if m and m.group(1) not in ("-", "–", "—", "o") or (m and len(lines) >= 1 and m.group(1) in ("-", "–", "—") and len(first_text) < 400):
        para.bullet = True
        stripped = _BULLET.sub("", runs[0].text, count=1)
        runs[0].text = stripped if stripped != runs[0].text else runs[0].text.lstrip("•▪◦●○■□‣·–—-* \t")
    sizes = [r.size or body_size for r in runs if r.text.strip()]
    para.left_indent = max(0.0, x0 - margin_l)
    if len(lines) > 1:
        para.first_indent = lines[0]["bbox"][0] - min(l["bbox"][0] for l in lines[1:])
        para.left_indent = max(0.0, min(l["bbox"][0] for l in lines[1:]) - margin_l)
        if abs(para.first_indent) < 3:
            para.first_indent = 0.0
    width = x1 - x0
    left_gap, right_gap = x0 - margin_l, (page_w - margin_r) - x1
    if len(lines) >= 3 and width > 0.7 * text_w and all(abs(l["bbox"][2] - x1) < 3 for l in lines[:-1]) and left_gap < 4:
        para.align = "justify"
    elif width < 0.85 * text_w and abs(left_gap - right_gap) < max(8.0, 0.04 * text_w):
        para.align = "center"
    elif right_gap < 6 and left_gap > 0.25 * text_w and len(lines) == 1:
        para.align = "right"
    if prev_bottom is not None:
        para.space_before = max(0.0, y0 - prev_bottom - 1.0)
    if sizes and max(sizes) >= 1.28 * body_size and len(first_text) <= 140 and len(lines) <= 3:
        para.heading = 1 if max(sizes) >= 1.7 * body_size else 2 if max(sizes) >= 1.4 * body_size else 3
    return para


def _page_images(page, data: dict, ocr: bool) -> list[Picture]:
    pics = []
    area = page.rect.width * page.rect.height
    for b in data["blocks"]:
        if b["type"] != 1:
            continue
        bb = b["bbox"]
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        if w < 8 or h < 8 or ocr:
            continue
        if w * h > 0.8 * area and page.get_text("text").strip():
            continue  # full-page background behind real text
        ext = (b.get("ext") or "png").lower()
        img = b.get("image")
        if not img:
            continue
        if ext not in ("png", "jpeg", "jpg", "gif", "bmp", "tiff"):
            try:
                pix = pymupdf.Pixmap(img)
                if pix.n - pix.alpha >= 4:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                img, ext = pix.tobytes("png"), "png"
            except Exception:
                continue
        pics.append(Picture(img, tuple(bb), "jpeg" if ext == "jpg" else ext))
    return pics


# ---- scanned pages / OCR ---------------------------------------------------------------------------------------------
def ocr_available() -> list[str]:
    if not shutil.which("tesseract"):
        return []
    try:
        tess = Path(pymupdf.get_tessdata())
    except Exception:
        return []
    have = {p.stem for p in tess.glob("*.traineddata")}
    want = [l for l in get_settings().ocr_langs.split("+") if l in have]
    return want or (["eng"] if "eng" in have else [])


def page_needs_ocr(page) -> bool:
    text_chars = len(page.get_text("text").strip())
    images = page.get_images(full=True)
    if text_chars < 25:
        return bool(images) or bool(page.get_drawings())
    if not images:
        return False
    page_area = max(1.0, page.rect.width * page.rect.height)
    image_area = 0.0
    seen = set()
    for image in images:
        xref = image[0]
        if xref in seen:
            continue
        seen.add(xref)
        for rect in page.get_image_rects(xref):
            clipped = rect & page.rect
            image_area += max(0.0, clipped.width) * max(0.0, clipped.height)
    # A modest amount of selectable header/footer text must not hide a scanned body.
    return text_chars < 180 and image_area / page_area >= 0.12


def _prepare_scan(pix: pymupdf.Pixmap, dpi: int) -> tuple[pymupdf.Pixmap, list[tuple]]:
    """Find long ruling lines in the scan (returned in page points) and erase them so Tesseract reads clean text."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return pix, []
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    k = max(40, pix.width // 28)
    scale = 72.0 / dpi
    lines: list[tuple] = []
    erase = np.zeros_like(bw)
    for kernel, horizontal in ((cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1)), True), (cv2.getStructuringElement(cv2.MORPH_RECT, (1, k)), False)):
        mask = cv2.morphologyEx(bw, cv2.MORPH_OPEN, kernel)
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, n):
            x, y, w, h, _a = stats[i]
            if horizontal and w >= k and h <= 12:
                yy = (y + h / 2) * scale
                lines.append((pymupdf.Point(x * scale, yy), pymupdf.Point((x + w) * scale, yy)))
            elif not horizontal and h >= k and w <= 12:
                xx = (x + w / 2) * scale
                lines.append((pymupdf.Point(xx, y * scale), pymupdf.Point(xx, (y + h) * scale)))
            else:
                continue
            erase[mask == 0] = erase[mask == 0]  # no-op: kept explicit for readability
        erase = cv2.bitwise_or(erase, cv2.dilate(mask, np.ones((3, 3), np.uint8)))
    img[erase > 0] = 255
    # normalise the background (shaded cells, uneven lighting -> white paper) then binarise with Otsu
    g2 = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    g2[erase > 0] = 255
    bg = cv2.morphologyEx(g2, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31)))
    norm = cv2.divide(g2, bg, scale=255)
    _, g2 = cv2.threshold(norm, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    img = cv2.cvtColor(g2, cv2.COLOR_GRAY2RGB)
    clean = pymupdf.Pixmap(pymupdf.csRGB, pix.width, pix.height, img.tobytes(), False)
    clean.set_dpi(dpi, dpi)  # keeps the OCR page the same size (in points) as the original page
    return clean, lines


def ocr_page(page: pymupdf.Page, langs: list[str]) -> tuple[pymupdf.Document, list]:
    """Return a one-page searchable PDF (real text layer from Tesseract) and the ruling lines seen in the scan."""
    dpi = bounded_render_dpi(page.rect, get_settings().ocr_dpi)
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    clean_pix, lines = _prepare_scan(pix, dpi)
    data = clean_pix.pdfocr_tobytes(language="+".join(langs))
    odoc = pymupdf.open("pdf", data)
    if abs(odoc[0].rect.width - page.rect.width) > 1.5:  # safety net: force identical geometry
        odoc[0].set_mediabox(pymupdf.Rect(0, 0, page.rect.width, page.rect.height))
    return odoc, lines


def bounded_render_dpi(rect: pymupdf.Rect, requested_dpi: int) -> int:
    """Reduce raster resolution as needed so a single PDF page stays within the pixel budget."""
    width, height = abs(rect.width), abs(rect.height)
    if width <= 0 or height <= 0:
        raise AppError("invalid_document", 422)
    max_pixels = get_settings().max_pdf_image_pixels
    safe_dpi = int((max_pixels * 72 * 72 / (width * height)) ** 0.5)
    dpi = min(requested_dpi, safe_dpi)
    if dpi < 36:
        raise AppError("pdf_page_too_large", 422)
    while width * height * (dpi / 72) ** 2 > max_pixels:
        dpi -= 1
    return dpi


def words_to_blocks(words: list) -> list[list[dict]]:
    """OCR words -> blocks of lines. Lines are split at wide gaps; finer cuts at ruling lines happen later."""
    groups: dict[tuple, list] = {}
    for w in words:
        groups.setdefault((w[5], w[6]), []).append(w)
    blocks: dict[int, list[dict]] = {}
    for (blk, _), ws in groups.items():
        ws.sort(key=lambda w: w[0])
        hmed = statistics.median([w[3] - w[1] for w in ws]) or 10.0
        pieces: list[list] = [[]]
        for w in ws:
            if pieces[-1] and w[0] - pieces[-1][-1][2] > 1.6 * hmed:
                pieces.append([])
            pieces[-1].append(w)
        for piece in pieces:
            if not piece:
                continue
            size = round(max(6.0, statistics.median([w[3] - w[1] for w in piece]) * 0.82), 1)
            st = ("", 0, size, 0)
            atoms = [(w[4], w[0], w[2], st) for w in piece]
            blocks.setdefault(blk, []).append(make_line(atoms, " ", min(w[1] for w in piece), max(w[3] for w in piece)))
        blocks[blk].sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))
    return [v for _, v in sorted(blocks.items())]


# ---- page analysis ---------------------------------------------------------------------------------------------------
def analyze_page(page: pymupdf.Page, ocr: bool = False, extra_lines=None) -> PageModel:
    W, H = page.rect.width, page.rect.height
    model = PageModel(W, H, ocr=ocr)
    fills, hsegs, vsegs, thin_h, thin_v = _drawings(page)
    page_has_vector = bool(hsegs or vsegs) and not (thin_h or thin_v) or bool(hsegs and len(hsegs) > len(thin_h))
    vlines: list[float] = []
    if extra_lines:  # ruling lines recovered from a scan behave like vector borders
        rule = Border(0.75, "000000")
        for p1, p2 in extra_lines:
            if abs(p1.y - p2.y) < 1:
                seg = ((p1.y + p2.y) / 2, min(p1.x, p2.x), max(p1.x, p2.x), rule)
                hsegs.append(seg)
                thin_h.append(seg)
            else:
                seg = ((p1.x + p2.x) / 2, min(p1.y, p2.y), max(p1.y, p2.y), rule)
                vsegs.append(seg)
                thin_v.append(seg)
                vlines.append(seg[0])
    drawings = (fills, hsegs, vsegs)
    data = page.get_text("rawdict", sort=True, flags=pymupdf.TEXTFLAGS_RAWDICT | pymupdf.TEXT_PRESERVE_IMAGES)
    blocks = words_to_blocks(page.get_text("words")) if ocr else lines_from_rawdict(data)
    text_blocks = []
    for blk in blocks:  # first-stage cuts: vertical rules crossing a line separate neighbouring cells
        cut_blk = []
        for ln in blk:
            cy = (ln["bbox"][1] + ln["bbox"][3]) / 2
            cuts = sorted({round(x, 1) for x, y0, y1, _ in vsegs if y0 - 1 <= cy <= y1 + 1 and ln["bbox"][0] < x < ln["bbox"][2]})
            cut_blk.extend(split_line(ln, cuts))
        if cut_blk:
            text_blocks.append(cut_blk)
    lines_all = [ln for blk in text_blocks for ln in blk]
    tables = find_tables(page, lines_all, drawings, extra_lines, (thin_h, thin_v), has_vector=page_has_vector)

    lines_by_block: list[list[dict]] = []
    all_sizes = [s["size"] for ln in lines_all for s in ln["spans"] for _ in range(max(1, len(s["text"].strip())))]
    for blk in text_blocks:
        keep = [ln for ln in blk if not any(_inside(ln["bbox"], t.bbox) for t in tables)]
        if keep:
            lines_by_block.append(keep)
    body = statistics.median(all_sizes) if all_sizes else 11.0
    if ocr:  # OCR font sizes are line-height estimates; keep them readable
        body = max(8.0, min(14.0, body))

    # content bounds -> page margins
    xs0 = [ln["bbox"][0] for blk in lines_by_block for ln in blk] + [t.bbox[0] for t in tables]
    xs1 = [ln["bbox"][2] for blk in lines_by_block for ln in blk] + [t.bbox[2] for t in tables]
    ys0 = [ln["bbox"][1] for blk in lines_by_block for ln in blk] + [t.bbox[1] for t in tables]
    ys1 = [ln["bbox"][3] for blk in lines_by_block for ln in blk] + [t.bbox[3] for t in tables]
    ml = min(max(18.0, min(xs0, default=54.0)), 144.0)
    mr = min(max(18.0, W - max(xs1, default=W - 54.0)), 144.0)
    mt = min(max(18.0, min(ys0, default=54.0)), 144.0)
    mb = min(max(18.0, H - max(ys1, default=H - 54.0)), 144.0)
    model.margins = (ml, mt, mr, mb)

    paras: list[Para] = []
    for blk in lines_by_block:
        for grp in _split_block(blk):
            p = _make_para(grp, ml, mr, W, body, None)
            if p and (not ocr or meaningful("".join(r.text for r in p.runs), 2)):
                paras.append(p)
    pics = _page_images(page, data, ocr)

    items: list = [*tables, *paras, *pics]
    bbox_of = lambda it: it.bbox
    mid = W / 2
    left = [p for p in paras if p.bbox[2] <= mid + 6]
    right = [p for p in paras if p.bbox[0] >= mid - 6]
    two_columns = len(left) >= 2 and len(right) >= 2 and len(left) + len(right) == len(paras) and not tables
    if two_columns:
        items = sorted(left, key=lambda p: p.bbox[1]) + sorted(right, key=lambda p: p.bbox[1]) + pics
    else:
        items.sort(key=lambda it: (round(bbox_of(it)[1] / 2), bbox_of(it)[0]))
    # paragraph spacing relative to the previous item
    prev_bottom = None
    for it in items:
        if isinstance(it, Para):
            it.space_before = max(0.0, it.bbox[1] - prev_bottom - 1.0) if prev_bottom is not None else max(0.0, it.bbox[1] - mt)
        prev_bottom = bbox_of(it)[3] if not two_columns else None
    model.items = items
    return model
