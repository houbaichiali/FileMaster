"""Document conversion (PDF / DOCX / TXT and the text formats) and PDF compression.

Limitations (also surfaced in the UI and README):
 * DOCX -> PDF is a text-and-structure rendering (headings, bold/italic/underline, tables, alignment);
   images, headers/footers and custom fonts are not reproduced.
 * PDF -> DOCX / TXT extracts text only; scanned (image-only) PDFs contain no text and are rejected.
 * MD / HTML / RTF / ODT / DOC convert through the text element stream; DOC/RTF/ODT keep their
   images via LibreOffice when installed, otherwise a documented basic rendering is used.
"""
import html
import difflib
import re
import shutil
from pathlib import Path

import docx
import pymupdf
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.core.config import get_settings
from app.core.errors import AppError

_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _clean(text: str) -> str:
    return _XML_ILLEGAL.sub("", text)


def _open_pdf(path: Path) -> pymupdf.Document:
    try:
        doc = pymupdf.open(path)
    except Exception:
        raise AppError("invalid_document", 422)
    if doc.needs_pass:
        doc.close()
        raise AppError("pdf_encrypted", 422)
    return doc


def _open_docx(path: Path) -> "docx.document.Document":
    try:
        return docx.Document(str(path))
    except Exception:
        raise AppError("invalid_document", 422)


# ---- extraction -------------------------------------------------------------------------------
def pdf_to_txt(src: Path, out: Path, on_progress=None) -> dict:
    from . import pdf_layout
    doc = _open_pdf(src)
    pages, warnings, langs, ocr_pages = [], [], None, 0
    try:
        for i, page in enumerate(doc):
            text = page.get_text("text").strip()
            if pdf_layout.page_needs_ocr(page):  # scanned or mixed page: read it with OCR
                langs = pdf_layout.ocr_available() if langs is None else langs
                ocr_pages += 1
                if ocr_pages > get_settings().ocr_max_pages:
                    raise AppError("ocr_page_limit", 422, max=get_settings().ocr_max_pages)
                if langs:
                    odoc, _ = pdf_layout.ocr_page(page, langs)
                    recognized = odoc[0].get_text("text").strip()
                    if pdf_layout.meaningful(recognized):
                        native_lines = [line.strip() for line in text.splitlines() if line.strip()]
                        native_norm = [" ".join(line.casefold().split()) for line in native_lines]
                        unique = []
                        for line in recognized.splitlines():
                            line = line.strip()
                            if not line:
                                continue
                            key = " ".join(line.casefold().split())
                            if any(difflib.SequenceMatcher(None, key, old).ratio() >= 0.86 for old in native_norm):
                                continue
                            unique.append(line)
                        text = "\n".join(native_lines + unique)
                    odoc.close()
                else:
                    warnings.append("ocr_unavailable")
            pages.append(text)
            if on_progress:
                on_progress((i + 1) / len(doc))
        n = len(pages)
    finally:
        doc.close()
    if not any(pages):
        raise AppError("no_text_in_pdf", 422)
    if ocr_pages and langs:
        warnings.append("ocr_used")
    out.write_text("\n\n".join(pages) + "\n", encoding="utf-8")
    return {"pages": n, "ocr_pages": ocr_pages if langs else 0, "warnings": list(dict.fromkeys(warnings))}


def pdf_to_docx(src: Path, out: Path, on_progress=None) -> dict:
    from . import pdf_docx
    return pdf_docx.convert(src, out, on_progress)


def docx_to_txt(src: Path, out: Path) -> dict:
    d = _open_docx(src)
    lines: list[str] = []
    for child in d.element.body.iterchildren():
        if child.tag.endswith("}p"):
            lines.append(Paragraph(child, d).text)
        elif child.tag.endswith("}tbl"):
            for row in Table(child, d).rows:
                lines.append("\t".join(c.text.strip() for c in row.cells))
    out.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return {}


def txt_to_docx(src: Path, out: Path) -> dict:
    d = docx.Document()
    for line in read_text_file(src).splitlines():
        d.add_paragraph(_clean(line))
    d.save(str(out))
    return {}


# ---- PDF rendering (HTML -> PDF through PyMuPDF Story) ------------------------------------------
_CSS = "body{font-family:sans-serif;font-size:11pt;line-height:1.35} h1{font-size:20pt} h2{font-size:16pt} " \
       "h3{font-size:13pt} td{padding:3pt;border:0.5pt solid #444} table{border-collapse:collapse}"


def _html_to_pdf(body: str, out: Path) -> int:
    story = pymupdf.Story(html=f"<html><body>{body}</body></html>", user_css=_CSS)
    media = pymupdf.paper_rect("a4")
    where = media + (54, 54, -54, -54)
    writer = pymupdf.DocumentWriter(str(out))
    pages, more = 0, 1
    max_pages = get_settings().max_pdf_pages
    try:
        while more:
            if pages >= max_pages:
                raise AppError("too_many_pages", 422, max=max_pages)
            dev = writer.begin_page(media)
            more, _ = story.place(where)
            story.draw(dev)
            writer.end_page()
            pages += 1
    finally:
        writer.close()
    return pages


def txt_to_pdf(src: Path, out: Path) -> dict:
    lines = read_text_file(src).splitlines() or [""]
    body = "".join(f"<p style='margin:0'>{html.escape(l) or '&nbsp;'}</p>" for l in lines)
    return {"pages": _html_to_pdf(body, out)}


def _para_html(p: Paragraph) -> str:
    style = (p.style.name or "") if p.style is not None else ""
    runs = []
    for r in p.runs:
        text = html.escape(r.text).replace("\n", "<br/>").replace("\t", "&nbsp;&nbsp;&nbsp;&nbsp;")
        if not text:
            continue
        if r.bold:
            text = f"<b>{text}</b>"
        if r.italic:
            text = f"<i>{text}</i>"
        if r.underline:
            text = f"<u>{text}</u>"
        runs.append(text)
    inner = "".join(runs)
    align = {1: "center", 2: "right", 3: "justify"}.get(int(p.alignment) if p.alignment is not None else -1, "left")
    if style == "Title":
        return f"<h1 style='text-align:{align}'>{inner or '&nbsp;'}</h1>"
    m = re.match(r"Heading (\d)", style)
    if m:
        return f"<h{min(int(m.group(1)), 3)} style='text-align:{align}'>{inner or '&nbsp;'}</h{min(int(m.group(1)), 3)}>"
    if style.startswith("List") and inner:
        inner = "&bull;&nbsp;" + inner
    return f"<p style='margin:0 0 4pt 0;text-align:{align}'>{inner or '&nbsp;'}</p>"


def docx_to_pdf(src: Path, out: Path) -> dict:
    d = _open_docx(src)
    parts = []
    for child in d.element.body.iterchildren():
        if child.tag.endswith("}p"):
            parts.append(_para_html(Paragraph(child, d)))
        elif child.tag.endswith("}tbl"):
            rows = []
            for row in Table(child, d).rows:
                rows.append("<tr>" + "".join(f"<td>{html.escape(c.text.strip()) or '&nbsp;'}</td>" for c in row.cells) + "</tr>")
            parts.append("<table>" + "".join(rows) + "</table><p>&nbsp;</p>")
    return {"pages": _html_to_pdf("".join(parts) or "<p>&nbsp;</p>", out)}


def convert(src_fmt: str, target: str, src: Path, out: Path, on_progress=None) -> dict:
    fn = {("pdf", "txt"): pdf_to_txt, ("pdf", "docx"): pdf_to_docx, ("docx", "txt"): docx_to_txt,
          ("docx", "pdf"): docx_to_pdf, ("txt", "docx"): txt_to_docx, ("txt", "pdf"): txt_to_pdf}.get((src_fmt, target))
    if fn is None:
        if src_fmt in ("md", "html", "rtf", "odt", "doc", "xml", "json"):
            return _convert_via_textdoc(src_fmt, target, src, out)
        raise AppError("unsupported_conversion", 400)
    return fn(src, out, on_progress) if fn in (pdf_to_txt, pdf_to_docx) else fn(src, out)


def _convert_via_textdoc(src_fmt: str, target: str, src: Path, out: Path) -> dict:
    """Conversions for Markdown / HTML / RTF / ODT / DOC / XML / JSON, built on the text
    element stream used by file merging. DOC/RTF/ODT prefer LibreOffice when installed."""
    import shutil
    import tempfile

    from . import soffice, textdoc
    warns: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        tmpdir = Path(td)
        if target == "txt":
            elements = textdoc.read_elements(src, src_fmt, warns, tmpdir)
            out.write_text(textdoc.elements_to_text(elements) + "\n", encoding="utf-8")
            return {"warnings": list(dict.fromkeys(warns))}
        if target == "docx":
            import docx
            elements = textdoc.read_elements(src, src_fmt, warns, tmpdir)
            d = docx.Document()
            textdoc._add_elems_to_docx(d, elements)
            d.save(str(out))
            return {"warnings": list(dict.fromkeys(warns))}
        # pdf
        if src_fmt in textdoc._OFFICE and soffice.available():
            try:
                rendered = soffice.to_pdf(src, tmpdir / "lo")
                shutil.copyfile(rendered, out)
                return {"converter": "libreoffice"}
            except AppError as exc:
                if exc.code != "conversion_failed":
                    raise
            warns.append("basic_conversion")
        elif src_fmt in textdoc._OFFICE:
            warns.append("basic_conversion")
        elements = textdoc.read_elements(src, src_fmt, warns, tmpdir)
        if any(e.kind == "image" for e in elements):
            warns.append("rendered_without_images")
        pages = textdoc._render_elements_pdf(elements, out)
        return {"pages": pages, "warnings": list(dict.fromkeys(warns))}


# ---- PDF compression ----------------------------------------------------------------------------
# level -> (dpi threshold, dpi target, JPEG quality); None = structural optimisation only
PDF_LEVELS = {"low": None, "medium": (200, 150, 80), "high": (150, 110, 65), "maximum": (110, 72, 45)}
_ORDER = ["low", "medium", "high", "maximum"]


def _compress_once(src: Path, out: Path, level: str) -> None:
    doc = _open_pdf(src)
    try:
        params = PDF_LEVELS[level]
        if params:
            thr, tgt, q = params
            doc.rewrite_images(dpi_threshold=thr, dpi_target=tgt, quality=q)
        doc.save(str(out), garbage=4, deflate=True, clean=True)
    except AppError:
        raise
    except Exception:
        raise AppError("processing_failed", 422)
    finally:
        doc.close()


def compress_pdf(src: Path, out: Path, level: str, target_bytes: int | None = None) -> dict:
    if target_bytes:
        used = "low"
        for lvl in _ORDER:
            used = lvl
            _compress_once(src, out, lvl)
            if out.stat().st_size <= target_bytes:
                return {"level": lvl, "target_reached": True}
        return {"level": used, "target_reached": False}
    _compress_once(src, out, level)
    return {"level": level}
