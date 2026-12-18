"""PDF -> DOCX with real, editable Word tables.

Pipeline: per page (OCR first for scanned pages) -> layout model (pdf_layout) -> running header/footer removal
-> multi-page table stitching -> python-docx writer. Nothing is flattened into text blocks: tables become <w:tbl>
with grid spans / vertical merges, widths, row heights, borders and shading.
"""
from __future__ import annotations

import io
import math
import re
from pathlib import Path

import docx
import pymupdf
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from app.core.config import get_settings
from app.core.errors import AppError
from . import pdf_layout as L

_ALIGN = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}
_VALIGN = {"top": "top", "center": "center", "bottom": "bottom"}


# ---- page models -----------------------------------------------------------------------------------------------
def build_models(doc: pymupdf.Document, on_progress=None) -> tuple[list[L.PageModel], list[str]]:
    warnings: list[str] = []
    models: list[L.PageModel] = []
    langs = None
    ocr_pages = 0
    for i, page in enumerate(doc):
        if L.page_needs_ocr(page):
            if langs is None:
                langs = L.ocr_available()
            ocr_pages += 1
            if ocr_pages > get_settings().ocr_max_pages:
                raise AppError("ocr_page_limit", 422, max=get_settings().ocr_max_pages)
            if not langs:
                warnings.append("ocr_unavailable")
                models.append(L.analyze_page(page))
            else:
                odoc, lines = L.ocr_page(page, langs)
                try:
                    model = L.analyze_page(odoc[0], ocr=True, extra_lines=lines)
                finally:
                    odoc.close()
                has_text = any(isinstance(it, L.Para) and L.meaningful(_text_of(it)) for it in model.items) or any(
                    isinstance(it, L.TableModel) for it in model.items)
                if not has_text:
                    warnings.append("ocr_no_text")
                    models.append(_page_as_picture(page))
                else:
                    model.ocr = True
                    models.append(model)
        else:
            models.append(L.analyze_page(page))
        if on_progress:
            on_progress(0.9 * (i + 1) / len(doc))
    if ocr_pages:
        warnings.append("ocr_used")
    return models, warnings


def _page_as_picture(page: pymupdf.Page) -> L.PageModel:
    dpi = L.bounded_render_dpi(page.rect, 150)
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    m = L.PageModel(page.rect.width, page.rect.height, margins=(36, 36, 36, 36))
    w = page.rect.width - 72
    h = w * page.rect.height / page.rect.width
    m.items = [L.Picture(pix.tobytes("png"), (36, 36, 36 + w, 36 + h), "png")]
    return m


# ---- running headers / footers ------------------------------------------------------------------------------------
def _text_of(p: L.Para) -> str:
    return "".join(r.text for r in p.runs).strip()


def strip_running_headers_footers(models: list[L.PageModel]) -> tuple[L.Para | None, L.Para | None]:
    if len(models) < 2:
        return None, None
    found: dict[tuple, list[tuple[int, L.Para]]] = {}
    for i, m in enumerate(models):
        for it in m.items:
            if not isinstance(it, L.Para) or len(it.runs) == 0:
                continue
            t = _text_of(it)
            if not t or len(t) > 120:
                continue
            zone = "h" if it.bbox[3] < 0.085 * m.height else "f" if it.bbox[1] > 0.915 * m.height else None
            if zone:
                found.setdefault((zone, re.sub(r"\d+", "#", t.lower())), []).append((i, it))
    need = max(2, math.ceil(0.6 * len(models)))
    header = footer = None
    drop: set[int] = set()
    for (zone, _), hits in found.items():
        if len({i for i, _ in hits}) >= need:
            drop.update(id(p) for _, p in hits)
            if zone == "h" and header is None:
                header = hits[0][1]
            if zone == "f" and footer is None:
                footer = hits[0][1]
    if drop:
        for m in models:
            m.items = [it for it in m.items if id(it) not in drop]
    return header, footer


# ---- multi-page tables ------------------------------------------------------------------------------------------------
def _row_text(t: L.TableModel, r: int) -> list[str]:
    return [c.text.strip() for c in sorted((c for c in t.cells if c.r1 == r), key=lambda c: c.c1)]


def stitch_tables(models: list[L.PageModel]) -> set[int]:
    """Merge a table that continues on the next page(s) into a single Word table.

    A continuation is a table that starts at the top of a page, has the same column boundaries as the table that
    ended near the bottom of the previous page, and (optionally) repeats its header row. Returns the indexes of the
    pages that begin with a continuation (they must not get a page break).
    """
    continues: set[int] = set()
    anchor: L.TableModel | None = None
    anchor_bottom = 0.0
    anchor_page_h = 0.0
    for i, m in enumerate(models):
        merged_here = False
        if anchor is not None and m.items and isinstance(m.items[0], L.TableModel):
            t2 = m.items[0]
            ok = (anchor.cols == t2.cols and all(abs(a - b) <= 3.0 for a, b in zip(anchor.xs, t2.xs))
                  and anchor_bottom >= 0.72 * anchor_page_h and t2.bbox[1] <= 0.30 * m.height)
            if ok:
                skip_first = (_row_text(anchor, 0) == _row_text(t2, 0) and any(_row_text(t2, 0))
                              and all(c.r2 == c.r1 for c in t2.cells if c.r1 == 0))
                if skip_first:
                    anchor.header_rows = max(1, anchor.header_rows)
                rows_before = anchor.rows
                ys2 = t2.ys[1:] if skip_first else t2.ys
                shift = anchor.ys[-1] - ys2[0]
                anchor.ys = anchor.ys + [y + shift for y in ys2[1:]]
                drop = 1 if skip_first else 0
                for c in t2.cells:
                    if skip_first and c.r1 == 0:
                        continue
                    c.r1 += rows_before - drop
                    c.r2 += rows_before - drop
                    anchor.cells.append(c)
                anchor.bbox = (anchor.bbox[0], anchor.bbox[1], anchor.bbox[2], anchor.bbox[3] + (t2.bbox[3] - t2.bbox[1]))
                m.items.pop(0)
                continues.add(i)
                merged_here = True
                anchor_bottom, anchor_page_h = t2.bbox[3], m.height
                if m.items:  # the continuation was followed by other content: the table ends here
                    anchor = None
        if not merged_here:
            anchor = None
        if anchor is None and m.items and isinstance(m.items[-1], L.TableModel):
            anchor = m.items[-1]
            anchor_bottom, anchor_page_h = anchor.bbox[3], m.height
        elif merged_here and not m.items:
            pass  # table still open: it may continue on the next page
    return continues


def unify_margins(models: list[L.PageModel]) -> None:
    """Pages of the same size share one set of margins (the smallest), so Word keeps a single section and
    tables can flow across pages. Paragraph indents are corrected for the margin change."""
    groups: dict[tuple, list[L.PageModel]] = {}
    for m in models:
        groups.setdefault((round(m.width), round(m.height)), []).append(m)
    for ms in groups.values():
        target = tuple(min(m.margins[i] for m in ms) for i in range(4))
        for m in ms:
            shift = m.margins[0] - target[0]
            if shift > 0.5:
                for it in m.items:
                    if isinstance(it, L.Para):
                        it.left_indent += shift
            m.margins = target


# ---- docx helpers ------------------------------------------------------------------------------------------------------
def _set_run(run, r: L.Run, body_color: bool = False) -> None:
    f = run.font
    if r.font:
        f.name = r.font
        rpr = run._r.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is not None:
            rfonts.set(qn("w:cs"), r.font)
            rfonts.set(qn("w:eastAsia"), r.font)
    if r.size:
        f.size = Pt(max(1.0, min(r.size, 400)))
    f.bold = True if r.bold else None
    f.italic = True if r.italic else None
    if r.color:
        f.color.rgb = RGBColor.from_string(r.color)
    elif body_color:
        f.color.rgb = RGBColor(0, 0, 0)


def _mark_size(par, size: float | None) -> None:
    if not size:
        return
    ppr = par._p.get_or_add_pPr()
    rpr = ppr.find(qn("w:rPr"))
    if rpr is None:
        rpr = OxmlElement("w:rPr")
        ppr.append(rpr)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(round(size * 2))))
    rpr.append(sz)


def _fill_paragraph(par, p: L.Para, heading: bool = False) -> None:
    for r in p.runs:
        if r.br_before:
            par.add_run().add_break()
        if r.text:
            _set_run(par.add_run(r.text), r, body_color=heading)


def _table_cell_para(par, p: L.Para) -> None:
    pf = par.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.line_spacing = 1.0
    par.alignment = _ALIGN.get(p.align, WD_ALIGN_PARAGRAPH.LEFT)
    _fill_paragraph(par, p)
    sizes = [r.size for r in p.runs if r.size]
    _mark_size(par, sizes[-1] if sizes else None)


def _tc_at(tr, col: int):
    """The <w:tc> of a row that starts at grid column `col` (accounts for grid spans)."""
    pos = 0
    for tc in tr.tc_lst:
        if pos == col:
            return tc
        span = tc.grid_span if hasattr(tc, "grid_span") else 1
        pos += span
    return None


def _apply_tc_props(tc, fill, borders, valign) -> None:
    tcpr = tc.get_or_add_tcPr()
    for tag in ("w:tcBorders", "w:shd"):
        old = tcpr.find(qn(tag))
        if old is not None:
            tcpr.remove(old)
    if fill:
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), fill)
        tcpr.insert_element_before(shd, "w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark")
    if any(borders.values()):
        el = OxmlElement("w:tcBorders")
        for edge in ("top", "left", "bottom", "right"):
            b = borders.get(edge)
            if b is None:
                continue
            e = OxmlElement(f"w:{edge}")
            e.set(qn("w:val"), "dashed" if b.dashed else "single")
            e.set(qn("w:sz"), str(max(2, min(96, round(b.width * 8)))))
            e.set(qn("w:space"), "0")
            e.set(qn("w:color"), b.color)
            el.append(e)
        tcpr.insert_element_before(el, "w:shd", "w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark")
    if valign and valign != "top":
        va = tcpr.find(qn("w:vAlign"))
        if va is None:
            va = OxmlElement("w:vAlign")
            tcpr.append(va)
        va.set(qn("w:val"), valign)


def write_table(doc: docx.document.Document, t: L.TableModel, margin_left: float, text_width: float) -> int:
    R, C = t.rows, t.cols
    table = doc.add_table(rows=R, cols=C)
    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    tblPr = table._tbl.tblPr
    widths = [t.xs[i + 1] - t.xs[i] for i in range(C)]
    total = sum(widths)
    scale = min(1.0, (text_width + 2 * t.cell_margin) / total) if total else 1.0
    widths = [w * scale for w in widths]
    for tag, attrs in (("w:tblW", {"w:w": str(int(sum(widths) * 20)), "w:type": "dxa"}), ("w:tblLayout", {"w:type": "fixed"}),
                       ("w:tblInd", {"w:w": str(int(max(0.0, (t.xs[0] - margin_left)) * 20 + t.cell_margin * 20)), "w:type": "dxa"})):
        old = tblPr.find(qn(tag))
        if old is not None:
            tblPr.remove(old)
        el = OxmlElement(tag)
        for k, v in attrs.items():
            el.set(qn(k), v)
        tblPr.append(el)
    mar = OxmlElement("w:tblCellMar")
    for side in ("left", "right"):
        e = OxmlElement(f"w:{side}")
        e.set(qn("w:w"), str(int(t.cell_margin * 20)))
        e.set(qn("w:type"), "dxa")
        mar.append(e)
    tblPr.append(mar)
    grid = table._tbl.tblGrid
    for gc, w in zip(grid.findall(qn("w:gridCol")), widths):
        gc.set(qn("w:w"), str(int(w * 20)))
    for r in range(R):
        row = table.rows[r]
        row.height = Pt(max(1.0, (t.ys[r + 1] - t.ys[r]) * scale if False else (t.ys[r + 1] - t.ys[r])))
        row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
        trpr = row._tr.get_or_add_trPr()
        cs = OxmlElement("w:cantSplit")
        trpr.append(cs)
        if r < t.header_rows:
            trpr.append(OxmlElement("w:tblHeader"))
        for c in range(C):
            table.cell(r, c).width = Pt(widths[c])
    cells = sorted(t.cells, key=lambda c: (c.r1, c.c1))
    merged = 0
    for c in cells:
        if (c.r1, c.c1) != (c.r2, c.c2):
            table.cell(c.r1, c.c1).merge(table.cell(c.r2, c.c2))
            merged += 1
    for c in cells:
        wc = table.cell(c.r1, c.c1)
        first = True
        for p in c.paras:
            par = wc.paragraphs[0] if first else wc.add_paragraph()
            first = False
            _table_cell_para(par, p)
        if not c.paras:
            _mark_size(wc.paragraphs[0], 6)
            wc.paragraphs[0].paragraph_format.space_after = Pt(0)
        wc.paragraphs[0].paragraph_format.space_before = Pt(0)
        borders = {"top": c.top, "left": c.left, "bottom": c.bottom, "right": c.right}
        _apply_tc_props(wc._tc, c.fill, borders, _VALIGN.get(c.valign))
        # vertically merged region: continuation cells need their own side/bottom borders and shading
        for rr in range(c.r1 + 1, c.r2 + 1):
            tc = _tc_at(table.rows[rr]._tr, c.c1)
            if tc is not None:
                _apply_tc_props(tc, c.fill, {"left": c.left, "right": c.right, "bottom": c.bottom if rr == c.r2 else None}, None)
    # make sure empty merged continuation paragraphs do not inflate row heights
    for row in table.rows:
        for tc in row._tr.tc_lst:
            for p in tc.findall(qn("w:p")):
                if p.find(qn("w:pPr")) is None or p.find(qn("w:pPr")).find(qn("w:rPr")) is None:
                    ppr = p.find(qn("w:pPr"))
                    if ppr is None:
                        ppr = OxmlElement("w:pPr")
                        p.insert(0, ppr)
                    rpr = OxmlElement("w:rPr")
                    sz = OxmlElement("w:sz")
                    sz.set(qn("w:val"), "12")
                    rpr.append(sz)
                    ppr.append(rpr)
    return merged


def _add_field(par, instr: str) -> None:
    run = par.add_run()
    for kind, text in (("begin", None), (None, instr), ("end", None)):
        if kind:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
        else:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = text
        run._r.append(el)


def _write_running(container, p: L.Para) -> None:
    par = container.paragraphs[0]
    par.alignment = _ALIGN.get(p.align, WD_ALIGN_PARAGRAPH.LEFT)
    text = _text_of(p)
    base = p.runs[0]
    parts = re.split(r"(\d+)", text)
    seen = 0
    for part in parts:
        if not part:
            continue
        if part.isdigit() and seen < 2:
            _add_field(par, "PAGE" if seen == 0 else "NUMPAGES")
            seen += 1
        else:
            _set_run(par.add_run(part), base)


# ---- entry point ---------------------------------------------------------------------------------------------------------
def convert(src: Path, out: Path, on_progress=None) -> dict:
    try:
        pdf = pymupdf.open(src)
    except Exception:
        raise AppError("invalid_document", 422)
    if pdf.needs_pass:
        pdf.close()
        raise AppError("pdf_encrypted", 422)
    try:
        models, warnings = build_models(pdf, on_progress)
        n_pages = len(pdf)
    finally:
        pdf.close()
    if not any(isinstance(it, (L.Para, L.TableModel, L.Picture)) for m in models for it in m.items):
        raise AppError("no_text_in_pdf", 422)
    header, footer = strip_running_headers_footers(models)
    continues = stitch_tables(models)
    unify_margins(models)

    d = docx.Document()
    sec = d.sections[0]
    first = models[0]
    cur_dims = None
    tables = merged = pictures = 0
    for i, m in enumerate(models):
        ml, mt, mr, mb = m.margins
        dims = (round(m.width), round(m.height), round(ml), round(mt), round(mr), round(mb))
        new_section = False
        if i == 0:
            target = sec
        elif dims != cur_dims:
            target = d.add_section(WD_SECTION.NEW_PAGE)
            new_section = True
        else:
            target = None
        if target is not None:
            target.page_width, target.page_height = Pt(m.width), Pt(m.height)
            target.left_margin, target.right_margin = Pt(ml), Pt(mr)
            target.top_margin, target.bottom_margin = Pt(mt), Pt(mb)
            target.header_distance = target.footer_distance = Pt(min(18, mt / 2))
        cur_dims = dims
        pending_break = i > 0 and not new_section and i not in continues
        text_width = m.width - ml - mr
        prev_bottom = None
        for it in m.items:
            if isinstance(it, L.Para):
                style = "List Bullet" if it.bullet else (f"Heading {it.heading}" if it.heading else None)
                par = d.add_paragraph(style=style)
                pf = par.paragraph_format
                pf.space_before = Pt(min(200.0, it.space_before))
                pf.space_after = Pt(0)
                pf.line_spacing = 1.0
                if it.bullet:
                    pf.left_indent = Pt(max(it.left_indent, 18.0))
                    pf.first_line_indent = Pt(-14)
                else:
                    pf.left_indent = Pt(it.left_indent) if it.left_indent > 0.5 else None
                    pf.first_line_indent = Pt(it.first_indent) if abs(it.first_indent) > 0.5 else None
                par.alignment = _ALIGN.get(it.align, WD_ALIGN_PARAGRAPH.LEFT)
                if pending_break:
                    pf.page_break_before = True
                    pending_break = False
                _fill_paragraph(par, it, heading=bool(it.heading))
            elif isinstance(it, L.Picture):
                par = d.add_paragraph()
                par.paragraph_format.space_after = Pt(0)
                par.paragraph_format.space_before = Pt(0)
                if pending_break:
                    par.paragraph_format.page_break_before = True
                    pending_break = False
                w, h = it.bbox[2] - it.bbox[0], it.bbox[3] - it.bbox[1]
                if w > text_width:
                    h, w = h * text_width / w, text_width
                cx = (it.bbox[0] + it.bbox[2]) / 2
                par.alignment = WD_ALIGN_PARAGRAPH.CENTER if abs(cx - m.width / 2) < 0.06 * m.width else (WD_ALIGN_PARAGRAPH.RIGHT if it.bbox[0] > m.width * 0.55 else WD_ALIGN_PARAGRAPH.LEFT)
                try:
                    par.add_run().add_picture(io.BytesIO(it.data), width=Pt(w), height=Pt(h))
                    pictures += 1
                except Exception:
                    warnings.append("image_skipped")
            else:
                if pending_break:
                    hp = d.add_paragraph()
                    hp.paragraph_format.page_break_before = True
                    hp.paragraph_format.space_after = Pt(0)
                    hp.paragraph_format.line_spacing = Pt(1)
                    _mark_size(hp, 1)
                    pending_break = False
                merged += write_table(d, it, ml, text_width)
                tables += 1
                spacer = d.add_paragraph()  # Word requires a paragraph between/after tables
                spacer.paragraph_format.space_after = Pt(0)
                spacer.paragraph_format.line_spacing = Pt(1)
                _mark_size(spacer, 1)
    if header is not None:
        _write_running(d.sections[0].header, header)
    if footer is not None:
        _write_running(d.sections[0].footer, footer)
    d.save(str(out))
    return {"pages": n_pages, "tables": tables, "merged_cells": merged, "images": pictures,
            "ocr_pages": sum(1 for m in models if m.ocr), "warnings": list(dict.fromkeys(warnings))}
