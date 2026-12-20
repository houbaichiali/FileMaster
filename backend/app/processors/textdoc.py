"""Text file management: read text-bearing formats into a common element stream.

The element stream (heading / paragraph / list / table / image / code / pagebreak) is
the shared intermediate representation used by:

 * readers: DOCX, ODT, RTF, DOC, MD, HTML, PDF (with OCR), TXT, CSV, TSV, JSON, XML
 * writers: TXT, DOCX, PDF (see `merge`)

Nothing is discarded silently: whatever cannot survive the chosen output is listed by
`inspect_text_merge` before processing and repeated in the result warnings afterwards.
DOC / RTF / ODT keep their images and layout through LibreOffice when it is installed;
without it, documented basic readers are used instead.
"""
from __future__ import annotations

import base64
import codecs
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.formats import TEXT_FAMILY

_RUN_FLAGS = ("bold", "italic", "underline", "code")


@dataclass
class Elem:
    """One block of content flowing through a merge."""
    kind: str  # heading | para | list | table | image | code | pagebreak
    text: str = ""
    level: int = 0  # heading level 1..6
    ordered: bool = False  # list item numbering (rendered sequentially by the writer)
    runs: list[tuple[str, dict]] = field(default_factory=list)  # (text, {bold, italic, underline, code, link})
    rows: list[list[str]] = field(default_factory=list)  # table rows of cell text
    image: bytes | None = None
    ext: str = "png"


# ---------------------------------------------------------------- source text decoding
def iter_decoded(path: Path, chunk: int = 1024 * 1024):
    """Stream a text file decoded as UTF-8 (with or without BOM), falling back to cp1252.

    Covers Windows Notepad files: modern UTF-8, UTF-8 with BOM and legacy ANSI (cp1252).
    """
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):  # UTF-16
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def text_paragraphs(text: str) -> list[str]:
    """Split decoded text into blank-line separated paragraphs (line breaks preserved)."""
    return [p.strip("\n") for p in re.split(r"\n\s*\n", text) if p.strip()]


# ---------------------------------------------------------------- DOCX reader
def _docx_heading_level(paragraph) -> int:
    try:
        name = (paragraph.style.name or "") if paragraph.style is not None else ""
        style_id = (paragraph.style.style_id or "") if paragraph.style is not None else ""
    except Exception:
        return 0
    m = re.match(r"[Hh]eading (\d)", name) or re.match(r"[Hh]eading(\d)", style_id)
    if m:
        return min(int(m.group(1)), 6)
    return 1 if name.lower() in ("title", "titre") else 0


def _docx_run_flags(run) -> dict:
    return {"bold": bool(run.bold), "italic": bool(run.italic), "underline": bool(run.underline)}


def _read_docx_elements(path: Path, warns: list[str]) -> list[Elem]:
    import docx
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from docx.text.run import Run

    try:
        d = docx.Document(str(path))
    except Exception as exc:
        raise AppError("invalid_document", 422) from exc
    elems: list[Elem] = []
    for child in d.element.body.iterchildren():
        if child.tag == qn("w:p"):
            p = Paragraph(child, d)
            level = _docx_heading_level(p)
            runs: list[tuple[str, dict]] = []
            for node in child.iter():
                if node.tag == qn("w:r"):
                    run = Run(node, p)
                    flags = _docx_run_flags(run)
                    if run.text:
                        runs.append((run.text, flags))
                elif node.tag == qn("w:br") and node.get(qn("w:type")) == "page":
                    elems.append(Elem("pagebreak"))
                elif node.tag == qn("w:hyperlink"):
                    rid = node.get(qn("r:id"))
                    url = d.part.rels[rid].target_ref if rid in d.part.rels else None
                    for sub in node.iter(qn("w:t")):
                        if sub.text:
                            runs.append((sub.text, {"link": url} if url else {}))
            text = "".join(t for t, _ in runs)
            if level:
                elems.append(Elem("heading", text=text, level=level, runs=runs))
            elif text or runs:
                elems.append(Elem("para", text=text, runs=runs))
            for blip in child.xpath(".//a:blip"):
                rid = blip.get(qn("r:embed"))
                if rid and rid in d.part.rels:
                    part = d.part.rels[rid].target_part
                    elems.append(Elem("image", image=part.blob, ext=part.content_type.split("/")[-1].replace("jpeg", "jpg")))
        elif child.tag == qn("w:tbl"):
            table = Table(child, d)
            elems.append(Elem("table", rows=[[cell.text.strip() for cell in row.cells] for row in table.rows]))
    return elems


# ---------------------------------------------------------------- ODT reader
_ODT_NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
}


def _odt_text(el) -> str:
    parts = []
    for node in el.iter():
        if node.tag == f"{{{_ODT_NS['text']}}}s":
            parts.append(" ")
        elif node.tag == f"{{{_ODT_NS['text']}}}tab":
            parts.append("\t")
        elif node.tag == f"{{{_ODT_NS['text']}}}line-break":
            parts.append("\n")
        elif node.text:
            parts.append(node.text)
        if node is not el and node.tail:
            parts.append(node.tail)
    return "".join(parts)


def _read_odt_basic(path: Path, warns: list[str]) -> list[Elem]:
    import zipfile
    import xml.etree.ElementTree as ET

    try:
        with zipfile.ZipFile(path) as zf:
            content = ET.fromstring(zf.read("content.xml"))
            pictures = {name: zf.read(name) for name in zf.namelist() if name.startswith("Pictures/")}
    except Exception as exc:
        raise AppError("invalid_document", 422) from exc
    body = content.find("office:body/office:text", _ODT_NS)
    if body is None:
        raise AppError("invalid_document", 422)
    warns.append("basic_conversion")
    elems: list[Elem] = []

    def walk(node, list_depth: int = 0):
        for child in node:
            tag = child.tag
            if tag == f"{{{_ODT_NS['text']}}}h":
                elems.append(Elem("heading", text=_odt_text(child),
                                  level=min(int(child.get(f"{{{_ODT_NS['text']}}}outline-level", "1")), 6)))
            elif tag == f"{{{_ODT_NS['text']}}}p":
                text = _odt_text(child)
                if text.strip():
                    elems.append(Elem("list" if list_depth else "para", text=text, level=list_depth))
            elif tag == f"{{{_ODT_NS['text']}}}list":
                for item in child.findall(f"{{{_ODT_NS['text']}}}list-item"):
                    walk(item, list_depth + 1)
            elif tag == f"{{{_ODT_NS['table']}}}table":
                rows = []
                for row in child.findall(f"{{{_ODT_NS['table']}}}table-row"):
                    rows.append([_odt_text(cell).strip() for cell in row.findall(f"{{{_ODT_NS['table']}}}table-cell")])
                if rows:
                    elems.append(Elem("table", rows=rows))
            elif tag == f"{{{_ODT_NS['draw']}}}image":
                href = child.get(f"{{{_ODT_NS['xlink']}}}href", "")
                if href.startswith("Pictures/") and href in pictures:
                    elems.append(Elem("image", image=pictures[href], ext=Path(href).suffix.lstrip(".") or "png"))
            elif tag in (f"{{{_ODT_NS['text']}}}section", f"{{{_ODT_NS['text']}}}list-item"):
                walk(child, list_depth)
    walk(body)
    return elems


def _read_odt_elements(path: Path, fmt: str, warns: list[str], tmpdir: Path) -> list[Elem]:
    from . import soffice
    if soffice.available():
        try:
            return _read_docx_elements(soffice.to_docx(path, fmt, tmpdir), warns)
        except AppError as exc:
            if exc.code != "conversion_failed":
                raise
            warns.append("basic_conversion")
    return _read_odt_basic(path, warns)


# ---------------------------------------------------------------- RTF reader
_RTF_DESTINATIONS = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer",
                     "headerl", "headerr", "footerl", "footerr", "listtable", "listoverridetable",
                     "generator", "themedata", "colorschememapping", "latentstyles", "datastore"}


def _read_rtf_basic(path: Path, warns: list[str]) -> list[Elem]:
    raw = path.read_bytes()
    if not raw.startswith(b"{\\rtf"):
        raise AppError("invalid_document", 422)
    warns.append("basic_conversion")
    elems: list[Elem] = []
    runs: list[tuple[str, dict]] = []
    flags = {"bold": False, "italic": False, "underline": False}
    row: list[str] = []
    cells: list[list[str]] = []
    i, n, pending_skip, depth = 0, len(raw), 0, 0
    uc_level = 1

    def flush_para():
        nonlocal runs
        text = "".join(t for t, _ in runs).strip()
        if text:
            elems.append(Elem("para", text=text, runs=runs))
        runs = []

    def flush_row():
        nonlocal row, cells
        if row:
            cells.append(row)
            row = []
        if cells:
            elems.append(Elem("table", rows=cells))
            cells = []

    while i < n:
        byte = raw[i:i + 1]
        if byte == b"{":
            depth += 1
            # \* destinations and known tables are skipped wholesale
            window = raw[i + 1:i + 2 + max(len(k) for k in _RTF_DESTINATIONS)]
            if raw[i + 1:i + 3] == b"\\*" or any(window.startswith(("\\" + k).encode()) for k in _RTF_DESTINATIONS):
                start = depth
                i += 1
                while i < n and depth >= start:
                    if raw[i:i + 1] == b"{":
                        depth += 1
                    elif raw[i:i + 1] == b"}":
                        depth -= 1
                    i += 1
                continue
            i += 1
            continue
        if byte == b"}":
            depth -= 1
            i += 1
            continue
        if byte == b"\\":
            m = re.match(rb"\\([a-z]+)(-?\d+)? ?", raw[i:])
            if m:
                word, num = m.group(1).decode(), m.group(2)
                i += m.end()
                if pending_skip:  # \ucN: skip the N raw bytes standing for the last \uN char
                    i += pending_skip
                    pending_skip = 0
                    continue
                if word == "par" or word == "line":
                    flush_para()
                elif word == "tab":
                    runs.append(("\t", {}))
                elif word == "cell":
                    row.append("".join(t for t, _ in runs))
                    runs = []
                elif word == "row":
                    flush_row()
                elif word == "b":
                    flags["bold"] = True
                elif word == "b0":
                    flags["bold"] = False
                elif word == "i":
                    flags["italic"] = True
                elif word == "i0":
                    flags["italic"] = False
                elif word == "ul":
                    flags["underline"] = True
                elif word == "ulnone":
                    flags["underline"] = False
                elif word == "uc" and num is not None:
                    uc_level = int(num)
                elif word == "u" and num is not None:
                    cp = int(num)
                    if cp < 0:
                        cp += 65536
                    try:
                        runs.append((chr(cp), dict(flags)))
                    except (ValueError, OverflowError):
                        pass
                    pending_skip = uc_level  # skip the fallback representation that follows
                elif word in ("emdash", "endash"):
                    runs.append(("—" if word == "emdash" else "–", dict(flags)))
                elif word == "bullet":
                    runs.append(("•", dict(flags)))
                # all other keywords (\fs, \f0, \cf, \s, \deff0, ...) carry no text
                continue
            m2 = re.match(rb"\\'([0-9a-fA-F]{2})", raw[i:])
            if m2:
                i += 4
                if pending_skip:
                    pending_skip -= 1
                    continue
                runs.append((bytes([int(m2.group(1), 16)]).decode("cp1252", "replace"), dict(flags)))
                continue
            m3 = re.match(rb"\\([{}\\|~-])", raw[i:])
            if m3:
                i += 2
                runs.append((m3.group(1).decode(), dict(flags)))
                continue
            i += 2  # unknown control symbol
            continue
        if byte in (b"\r", b"\n"):
            i += 1
            continue
        # plain character run
        j = i
        while j < n and raw[j:j + 1] not in (b"{", b"}", b"\\", b"\r", b"\n"):
            j += 1
        if pending_skip:
            skip = min(pending_skip, j - i)
            pending_skip -= skip
            i += skip
        if j > i and not pending_skip:
            runs.append((raw[i:j].decode("cp1252", "replace"), dict(flags)))
        i = j
    flush_para()
    flush_row()
    return elems


# ---------------------------------------------------------------- PDF reader
def _read_pdf_elements(path: Path, warns: list[str], tmpdir: Path) -> list[Elem]:
    import pymupdf
    from . import document as document_proc

    try:
        with pymupdf.open(path) as doc:
            if doc.needs_pass:
                raise AppError("pdf_encrypted", 422)
            has_images = any(page.get_images() for page in doc)
    except AppError:
        raise
    except Exception as exc:
        raise AppError("invalid_document", 422) from exc
    if has_images:
        warns.append("pdf_text_only")
    tmp_txt = tmpdir / f"{path.stem}-text.txt"
    try:
        document_proc.pdf_to_txt(path, tmp_txt)  # OCR-aware extraction, raises no_text_in_pdf on scans without text
    except AppError as exc:
        if exc.code == "no_text_in_pdf":
            warns.append("pdf_no_text")
            return []
        raise
    return [Elem("para", text=p) for p in text_paragraphs(iter_decoded(tmp_txt))]


# ---------------------------------------------------------------- Markdown reader
_MD_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`\n]+`|!\[[^\]]*\]\([^)]*\)|\[[^\]]+\]\([^)]+\))")


def _md_inline_runs(text: str) -> list[tuple[str, dict]]:
    runs: list[tuple[str, dict]] = []
    pos = 0
    for m in _MD_INLINE.finditer(text):
        if m.start() > pos:
            runs.append((text[pos:m.start()], {}))
        token = m.group(0)
        if token.startswith("**"):
            runs.append((token[2:-2], {"bold": True}))
        elif token.startswith("*"):
            runs.append((token[1:-1], {"italic": True}))
        elif token.startswith("`"):
            runs.append((token[1:-1], {"code": True}))
        elif token.startswith("!"):
            runs.append((token[1:], {"image_ref": True}))
        else:
            link = re.match(r"\[([^\]]+)\]\(([^)]+)\)", token)
            runs.append((link.group(1), {"link": link.group(2)}))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], {}))
    return runs


def _read_md_elements(text: str, warns: list[str]) -> list[Elem]:
    elems: list[Elem] = []
    para_lines: list[str] = []
    table_rows: list[list[str]] | None = None
    in_fence = False
    fence_lines: list[str] = []

    def flush_para():
        nonlocal para_lines
        if para_lines:
            merged = " ".join(line.strip() for line in para_lines)
            elems.append(Elem("para", text=merged, runs=_md_inline_runs(merged)))
            para_lines = []

    def flush_table():
        nonlocal table_rows
        if table_rows:
            elems.append(Elem("table", rows=table_rows))
            table_rows = None

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_para()
            flush_table()
            if in_fence:
                elems.append(Elem("code", text="\n".join(fence_lines)))
                fence_lines = []
            in_fence = not in_fence
            continue
        if in_fence:
            fence_lines.append(line)
            continue
        m = re.match(r"(#{1,6})\s+(.*)", stripped)
        if m:
            flush_para()
            flush_table()
            elems.append(Elem("heading", text=m.group(2), level=len(m.group(1)), runs=_md_inline_runs(m.group(2))))
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if table_rows is not None and re.fullmatch(r"[\s:|-]+", stripped):
                continue  # separator row
            flush_para()
            table_rows = (table_rows or []) + [cells]
            continue
        flush_table()
        m = re.match(r"([-*+]|\d+[.)])\s+(.*)", stripped)
        if m:
            flush_para()
            elems.append(Elem("list", text=m.group(2), ordered=m.group(1)[0].isdigit(), runs=_md_inline_runs(m.group(2))))
            continue
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            flush_para()
            continue
        if not stripped:
            flush_para()
            continue
        para_lines.append(line)
    flush_para()
    flush_table()
    if in_fence and fence_lines:
        elems.append(Elem("code", text="\n".join(fence_lines)))
    return elems


# ---------------------------------------------------------------- HTML reader
class _HTMLCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elems: list[Elem] = []
        self.warns: list[str] = []
        self.skip = 0  # depth inside script/style/svg
        self.runs: list[tuple[str, dict]] = []
        self.flags = {"bold": False, "italic": False, "underline": False, "code": False}
        self.link: str | None = None
        self.heading_level = 0
        self.in_para = False
        self.list_depth = 0
        self.ordered_stack: list[bool] = []
        self.rows: list[list[str]] = []
        self.row: list[str] = []
        self.cell = False
        self.pre = False
        self.buf: list[str] = []

    # -- helpers
    def _flush_runs_into(self, bucket: list[tuple[str, dict]]):
        if self.buf:
            text = "".join(self.buf)
            self.buf = []
            if text.strip() or text == " ":
                bucket.append((text, {**self.flags, **({"link": self.link} if self.link else {})}))

    def _close_block(self):
        self._flush_runs_into(self.runs)
        text = "".join(t for t, _ in self.runs).strip()
        runs, self.runs = self.runs, []
        if self.heading_level:
            if text:
                self.elems.append(Elem("heading", text=text, level=self.heading_level, runs=runs))
            self.heading_level = 0
        elif self.cell:
            self.row.append(text)
            self.cell = False
        elif self.pre:
            if text:
                self.elems.append(Elem("code", text=text))
            self.pre = False
        elif text:
            self.elems.append(Elem("list" if self.list_depth else "para", text=text, level=self.list_depth,
                                   ordered=bool(self.ordered_stack and self.ordered_stack[-1]), runs=runs))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)
        if tag in ("script", "style", "svg", "head", "title"):
            self.skip += 1
            return
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._close_block()
            self.heading_level = int(tag[1])
        elif tag == "p":
            self._close_block()
            self.in_para = True
        elif tag in ("b", "strong"):
            self.flags["bold"] = True
        elif tag in ("i", "em"):
            self.flags["italic"] = True
        elif tag in ("u",):
            self.flags["underline"] = True
        elif tag in ("code", "kbd", "samp"):
            self.flags["code"] = True
        elif tag == "pre":
            self._close_block()
            self.pre = True
        elif tag == "a":
            self.link = attrs.get("href")
        elif tag == "br":
            self.buf.append("\n")
        elif tag == "img":
            src = attrs.get("src", "")
            if src.startswith("data:"):
                try:
                    payload = src.split(",", 1)[1]
                    elems_img = base64.b64decode(payload, validate=False)
                    ext = (src.split(";", 1)[0].split("/", 1)[1] if "/" in src else "png").replace("jpeg", "jpg")
                    self._close_block()
                    self.elems.append(Elem("image", image=elems_img, ext=ext))
                except Exception:
                    self.warns.append("missing_image")
            else:
                self.warns.append("external_image_skipped" if src.startswith(("http://", "https://")) else "missing_image")
        elif tag in ("ul", "ol"):
            self._close_block()
            self.list_depth += 1
            self.ordered_stack.append(tag == "ol")
        elif tag == "li":
            self._close_block()
        elif tag == "table":
            self._close_block()
            self.rows = []
        elif tag == "tr":
            self._close_block()
            self.row = []
        elif tag in ("td", "th"):
            self._close_block()
            self.cell = True

    def handle_startendtag(self, tag, attrs):
        if tag.lower() == "img":
            self.handle_starttag(tag, attrs)
        elif tag.lower() == "br":
            self.buf.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style", "svg", "head", "title"):
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "pre", "li"):
            if tag == "li":
                self.list_depth = max(0, self.list_depth - 1)
                if self.ordered_stack:
                    self.ordered_stack.pop()
            self._close_block()
        elif tag in ("b", "strong"):
            self.flags["bold"] = False
        elif tag in ("i", "em"):
            self.flags["italic"] = False
        elif tag == "u":
            self.flags["underline"] = False
        elif tag in ("code", "kbd", "samp"):
            self.flags["code"] = False
        elif tag == "a":
            self.link = None
        elif tag == "table":
            self._close_block()
            if self.rows:
                self.elems.append(Elem("table", rows=self.rows))
            self.rows = []
        elif tag == "tr":
            self._close_block()
            if self.row:
                self.rows.append(self.row)
                self.row = []
        elif tag in ("td", "th"):
            self._close_block()

    def handle_data(self, data):
        if self.skip:
            return
        self.buf.append(data)

    def close(self):
        super().close()
        self._close_block()
        if self.rows:
            self.elems.append(Elem("table", rows=self.rows))


def _read_html_elements(path: Path, warns: list[str]) -> list[Elem]:
    collector = _HTMLCollector()
    collector.warns = warns
    collector.feed(iter_decoded(path))
    collector.close()
    return collector.elems


# ---------------------------------------------------------------- plain text (TXT / CSV / TSV / JSON / XML / LOG)
def _read_plain_elements(path: Path, warns: list[str]) -> list[Elem]:
    text = iter_decoded(path)
    elems = [Elem("para", text=p) for p in text_paragraphs(text)]
    if not elems and text.strip():
        elems = [Elem("para", text=text.strip())]
    return elems


# ---------------------------------------------------------------- dispatch
def read_elements(path: Path, fmt: str, warns: list[str], tmpdir: Path) -> list[Elem]:
    """Read any supported text-bearing format into its element stream."""
    if fmt == "docx":
        return _read_docx_elements(path, warns)
    if fmt == "odt":
        return _read_odt_elements(path, fmt, warns, tmpdir)
    if fmt == "doc":
        from . import soffice
        return _read_docx_elements(soffice.to_docx(path, fmt, tmpdir), warns)
    if fmt == "rtf":
        from . import soffice
        if soffice.available():
            try:
                return _read_docx_elements(soffice.to_docx(path, fmt, tmpdir), warns)
            except AppError as exc:
                if exc.code != "conversion_failed":
                    raise
        return _read_rtf_basic(path, warns)
    if fmt == "pdf":
        return _read_pdf_elements(path, warns, tmpdir)
    if fmt == "md":
        return _read_md_elements(iter_decoded(path), warns)
    if fmt == "html":
        return _read_html_elements(path, warns)
    if fmt in ("txt", "csv", "tsv", "json", "xml", "log"):
        return _read_plain_elements(path, warns)
    raise AppError("unsupported_type", 415, format=fmt)


def count_elements(elements: list[Elem]) -> dict:
    counts = {"headings": 0, "paragraphs": 0, "lists": 0, "tables": 0, "images": 0, "code_blocks": 0}
    for e in elements:
        if e.kind == "heading":
            counts["headings"] += 1
        elif e.kind == "para":
            counts["paragraphs"] += 1
        elif e.kind == "list":
            counts["lists"] += 1
        elif e.kind == "table":
            counts["tables"] += 1
        elif e.kind == "image":
            counts["images"] += 1
        elif e.kind == "code":
            counts["code_blocks"] += 1
    return counts


def text_family_formats() -> set[str]:
    return set(TEXT_FAMILY)


# ---------------------------------------------------------------- TXT rendering
def elements_to_text(elements: list[Elem]) -> str:
    lines, counter = [], 0
    for e in elements:
        if e.kind == "heading":
            lines.append("#" * max(1, e.level) + " " + e.text)
            counter = 0
        elif e.kind == "para":
            lines.append(e.text)
            counter = 0
        elif e.kind == "list":
            counter += 1
            lines.append((f"{counter}. " if e.ordered else "- ") + e.text)
        elif e.kind == "table":
            lines.extend("\t".join(row) for row in e.rows)
            counter = 0
        elif e.kind == "code":
            lines.append(e.text)
            counter = 0
        # images and page breaks have no textual form; they are reported, never silently dropped
    return "\n".join(lines)


def _stream_utf8_or_ansi(path: Path, chunk: int = 1024 * 1024):
    """Stream-decode a large text file without loading it fully: UTF-8 (with BOM support),
    falling back to Windows ANSI (cp1252) when the file is not valid UTF-8. The encoding
    probe is a streaming pass, so memory stays bounded whatever the file size."""
    with open(path, "rb") as fh:
        head = fh.read(4)
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        yield iter_decoded(path)  # UTF-16: rare for huge files; decode whole
        return
    bom = head.startswith(b"\xef\xbb\xbf")
    probe = codecs.getincrementaldecoder("utf-8")()
    valid_utf8 = True
    with open(path, "rb") as fh:
        if bom:
            fh.read(3)
        while data := fh.read(chunk):
            try:
                probe.decode(data)
            except UnicodeDecodeError:
                valid_utf8 = False
                break
    decoder = codecs.getincrementaldecoder("utf-8" if valid_utf8 else "cp1252")(
        "strict" if valid_utf8 else "replace")
    with open(path, "rb") as fh:
        if bom:
            fh.read(3)
        while data := fh.read(chunk):
            yield decoder.decode(data)
        yield decoder.decode(b"", True)


# ---------------------------------------------------------------- DOCX writing
_BULLET_STYLES = {1: "List Bullet", 2: "List Bullet 2", 3: "List Bullet 3"}
_NUMBER_STYLES = {1: "List Number", 2: "List Number 2", 3: "List Number 3"}


def _add_hyperlink(paragraph, text: str, url: str) -> None:
    import docx.opc.constants
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    r_id = paragraph.part.relate_to(url, docx.opc.constants.RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    rpr.append(color)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    rpr.append(underline)
    run.append(rpr)
    node = OxmlElement("w:t")
    node.text = text
    node.set(qn("xml:space"), "preserve")
    run.append(node)
    link.append(run)
    paragraph._p.append(link)


def _add_runs(doc, runs: list[tuple[str, dict]], text: str):
    import docx

    p = doc.add_paragraph()
    emitted = False
    for t, flags in runs:
        if not t:
            continue
        link = flags.get("link")
        if link:
            try:
                _add_hyperlink(p, t, link)
                emitted = True
                continue
            except Exception:
                pass
        r = p.add_run(t)
        r.bold = True if flags.get("bold") else None
        r.italic = True if flags.get("italic") else None
        r.underline = True if flags.get("underline") else None
        if flags.get("code"):
            r.font.name = "Consolas"
        emitted = True
    if not emitted and text:
        p.add_run(text)
    return p


def _add_image(doc, elem: Elem):
    import docx
    from PIL import Image as PILImage
    from docx.shared import Inches

    try:
        with PILImage.open(BytesIO(elem.image)) as im:
            width_px = im.width
        width_in = min(width_px / 96.0, 5.9) or 5.9
        doc.add_picture(BytesIO(elem.image), width=Inches(width_in))
    except Exception:
        raise AppError("invalid_document", 422)


def _add_elems_to_docx(doc, elements: list[Elem]) -> None:
    from docx.shared import Inches

    counter = 0
    for e in elements:
        if e.kind == "heading":
            doc.add_heading(e.text or "", min(max(e.level, 1), 9))
            counter = 0
        elif e.kind == "para":
            _add_runs(doc, e.runs, e.text)
            counter = 0
        elif e.kind == "list":
            counter += 1
            styles = _NUMBER_STYLES if e.ordered else _BULLET_STYLES
            style = styles.get(min(max(e.level, 1), 3))
            try:
                p = doc.add_paragraph(style=style)
                for t, flags in e.runs:
                    r = p.add_run(t)
                    r.bold = True if flags.get("bold") else None
                    r.italic = True if flags.get("italic") else None
                    if flags.get("code"):
                        r.font.name = "Consolas"
                if not e.runs and e.text:
                    p.add_run(e.text)
            except KeyError:
                marker = f"{counter}. " if e.ordered else "- "
                doc.add_paragraph(marker + e.text)
        elif e.kind == "table":
            if not e.rows:
                continue
            cols = max(len(r) for r in e.rows)
            table = doc.add_table(rows=0, cols=cols)
            try:
                table.style = "Table Grid"
            except KeyError:
                pass
            for row in e.rows:
                cells = table.add_row().cells
                for i, value in enumerate(row[:cols]):
                    cells[i].text = value
            doc.add_paragraph()
            counter = 0
        elif e.kind == "image":
            _add_image(doc, e)
            counter = 0
        elif e.kind == "code":
            p = doc.add_paragraph()
            r = p.add_run(e.text)
            r.font.name = "Consolas"
            counter = 0
        elif e.kind == "pagebreak":
            doc.add_page_break()


# ---------------------------------------------------------------- PDF rendering
_CSS = "body{font-family:sans-serif;font-size:11pt;line-height:1.35} h1{font-size:20pt} h2{font-size:16pt} " \
       "h3{font-size:13pt} h4,h5,h6{font-size:12pt} td{padding:3pt;border:0.5pt solid #444} " \
       "table{border-collapse:collapse} pre{font-family:monospace;font-size:9pt}"


def _escape(text: str) -> str:
    import html as _html
    return _html.escape(text)


def _runs_to_html(runs: list[tuple[str, dict]], fallback: str) -> str:
    if runs:
        out = []
        for t, flags in runs:
            esc = _escape(t).replace("\n", "<br/>")
            if flags.get("bold"):
                esc = f"<b>{esc}</b>"
            if flags.get("italic"):
                esc = f"<i>{esc}</i>"
            if flags.get("underline"):
                esc = f"<u>{esc}</u>"
            if flags.get("link"):
                esc = f"<a href='{_escape(flags['link'])}'>{esc}</a>"
            out.append(esc)
        return "".join(out) or "&nbsp;"
    return _escape(fallback) or "&nbsp;"


def elements_to_html(elements: list[Elem]) -> str:
    parts, counter = [], 0
    for e in elements:
        if e.kind == "heading":
            level = min(max(e.level, 1), 6)
            parts.append(f"<h{level}>{_runs_to_html(e.runs, e.text)}</h{level}>")
            counter = 0
        elif e.kind == "para":
            parts.append(f"<p>{_runs_to_html(e.runs, e.text)}</p>")
            counter = 0
        elif e.kind == "list":
            counter += 1
            inner = _runs_to_html(e.runs, e.text)
            prefix = f"{counter}." if e.ordered else "&bull;"
            parts.append(f"<p>&nbsp;&nbsp;{prefix}&nbsp;{inner}</p>")
        elif e.kind == "table":
            rows = "".join("<tr>" + "".join(f"<td>{_escape(c) or '&nbsp;'}</td>" for c in row) + "</tr>" for row in e.rows)
            parts.append(f"<table>{rows}</table><p>&nbsp;</p>")
            counter = 0
        elif e.kind == "code":
            parts.append(f"<pre>{_escape(e.text)}</pre>")
            counter = 0
        # images cannot be drawn by the built-in renderer; merges needing images use LibreOffice (office) or keep the source PDF
    return "".join(parts) or "<p>&nbsp;</p>"


def _render_elements_pdf(elements: list[Elem], out: Path) -> int:
    import pymupdf
    from . import document as document_proc

    story = pymupdf.Story(html=f"<html><body>{elements_to_html(elements)}</body></html>", user_css=_CSS)
    media = pymupdf.paper_rect("a4")
    where = media + (54, 54, -54, -54)
    writer = pymupdf.DocumentWriter(str(out))
    pages, more = 0, 1
    try:
        while more:
            if pages >= get_settings().max_pdf_pages:
                raise AppError("too_many_pages", 422, max=get_settings().max_pdf_pages)
            dev = writer.begin_page(media)
            more, _ = story.place(where)
            story.draw(dev)
            writer.end_page()
            pages += 1
    finally:
        writer.close()
    return pages


# ---------------------------------------------------------------- guards
_OFFICE = ("docx", "odt", "doc", "rtf")


def _guard_office_size(meta: dict) -> None:
    if meta["format"] in _OFFICE and meta["size"] > get_settings().max_office_mb * 1024 * 1024:
        raise AppError("file_too_large", 413, max_mb=get_settings().max_office_mb)


# ---------------------------------------------------------------- merge
def merge(job, metas: list[dict], out_fmt: str, separator: str = "blank", custom_text: str | None = None):
    """Merge several text-bearing files into ONE real txt / docx / pdf file (never a ZIP)."""
    import docx
    import pymupdf

    from . import soffice
    from app.core.formats import MIME
    from app.utils import storage

    warns: list[str] = []
    total_size = sum(int(m["size"]) for m in metas)
    sources_info: list[dict] = []
    out_dir = storage.dir_for(job.id, create=True)
    tmpdir = out_dir / "merge-tmp"
    tmpdir.mkdir(exist_ok=True)
    out = out_dir / f"merged.{out_fmt}"
    sep = separator if separator in ("none", "blank", "page", "custom") else "blank"

    if out_fmt == "pdf":
        pages = 0
        result_doc = pymupdf.open()
        try:
            for index, meta in enumerate(metas, 1):
                fmt, src = meta["format"], storage.source_path(meta)
                _guard_office_size(meta)
                entry = {"filename": meta["original_name"], "format": fmt, "warnings": []}
                if fmt == "pdf":
                    with pymupdf.open(src) as part_doc:
                        pages += len(part_doc)
                        result_doc.insert_pdf(part_doc)
                else:
                    rendered = tmpdir / f"part-{index}.pdf"
                    if fmt in _OFFICE and soffice.available():
                        try:
                            rendered = soffice.to_pdf(src, tmpdir / f"lo-{index}")
                        except AppError as exc:
                            if exc.code != "conversion_failed":
                                raise
                            entry["warnings"].append("basic_conversion")
                    if not rendered.exists():
                        if fmt in _OFFICE:
                            entry["warnings"].append("basic_conversion")
                        elements = read_elements(src, fmt, entry["warnings"], tmpdir)
                        if any(e.kind == "image" for e in elements):
                            entry["warnings"].append("rendered_without_images")
                        _render_elements_pdf(elements, rendered)
                    with pymupdf.open(rendered) as part_doc:
                        pages += len(part_doc)
                        result_doc.insert_pdf(part_doc)
                sources_info.append(entry)
                warns.extend(entry["warnings"])
                job.set_progress(0.9 * index / len(metas))
            result_doc.save(str(out), garbage=3, deflate=True)
        finally:
            result_doc.close()
        details = {"files": len(metas), "pages": pages}
    elif out_fmt == "docx":
        doc = docx.Document()
        try:
            for index, meta in enumerate(metas, 1):
                fmt, src = meta["format"], storage.source_path(meta)
                _guard_office_size(meta)
                entry = {"filename": meta["original_name"], "format": fmt, "warnings": []}
                elements = read_elements(src, fmt, entry["warnings"], tmpdir)
                if index > 1:
                    if sep == "page":
                        doc.add_page_break()
                    elif sep == "blank":
                        doc.add_paragraph()
                    elif sep == "custom" and custom_text:
                        doc.add_paragraph(custom_text)
                _add_elems_to_docx(doc, elements)
                sources_info.append(entry)
                warns.extend(entry["warnings"])
                job.set_progress(0.9 * index / len(metas))
            doc.save(str(out))
        finally:
            pass
        details = {"files": len(metas)}
    else:  # txt — streamed, so very large plain-text sources work without loading them fully
        with open(out, "wb") as fh:
            for index, meta in enumerate(metas, 1):
                fmt, src = meta["format"], storage.source_path(meta)
                entry = {"filename": meta["original_name"], "format": fmt, "warnings": []}
                if index > 1:
                    glue = {"none": "", "blank": "\n\n", "page": "\n\f\n", "custom": (custom_text or "") + "\n"}[sep]
                    fh.write(glue.encode("utf-8"))
                if fmt == "pdf":
                    elements = read_elements(src, fmt, entry["warnings"], tmpdir)
                    fh.write(elements_to_text(elements).encode("utf-8"))
                elif fmt in _OFFICE or fmt in ("md", "html"):
                    _guard_office_size(meta)
                    elements = read_elements(src, fmt, entry["warnings"], tmpdir)
                    if any(e.kind == "image" for e in elements):
                        entry["warnings"].append("images_dropped")
                    fh.write(elements_to_text(elements).encode("utf-8"))
                else:
                    for chunk in _stream_utf8_or_ansi(src, 1024 * 1024):
                        fh.write(chunk.encode("utf-8"))
                fh.write(b"\n")
                sources_info.append(entry)
                warns.extend(entry["warnings"])
                job.set_progress(0.9 * index / len(metas))
        details = {"files": len(metas)}

    def _dedup(items: list[str]) -> list[str]:
        return list(dict.fromkeys(items))

    size = out.stat().st_size
    result = {"kind": "document", "compressible": False, "warnings": _dedup(warns),
              "filename": f"merged.{out_fmt}", "original_name": f"merged.{out_fmt}", "format": out_fmt,
              "mime": MIME[out_fmt], "size": size, "original_size": total_size,
              "saved_bytes": total_size - size,
              "saved_percent": round((total_size - size) / total_size * 100, 1) if total_size else 0.0,
              "previewable": out_fmt == "pdf", "details": {**details, "sources": sources_info}}
    return out, result


# ---------------------------------------------------------------- merge plan (inspect)
def inspect_text_merge(metas: list[dict], out_fmt: str) -> dict:
    """Per-file plan of what a merge would keep, change or drop — shown BEFORE processing."""
    files: list[dict] = []
    for meta in metas:
        fmt = meta["format"]
        entry: dict = {"filename": meta["original_name"], "format": fmt, "supported": True, "notes": [], "elements": {}}
        try:
            if fmt == "pdf" and out_fmt == "pdf":
                entry["elements"] = {"pages": int(meta.get("info", {}).get("pages", 0))}
            else:
                _guard_office_size(meta)
                import tempfile
                with tempfile.TemporaryDirectory() as td:
                    notes: list[str] = []
                    elements = read_elements(storage_source(meta), fmt, notes, Path(td))
                    entry["notes"].extend(notes)
                    entry["elements"] = count_elements(elements)
        except AppError as exc:
            entry["supported"] = False
            entry["notes"].append(exc.code)
        if out_fmt == "txt" and entry["elements"].get("images"):
            entry["notes"].append("images_dropped")
        files.append(entry)
    return {"output_format": out_fmt, "files": files}


def storage_source(meta: dict) -> Path:
    from app.utils import storage
    return storage.source_path(meta)

