"""Splitting text files into multiple smaller files.

Plain text (TXT, MD, CSV, TSV, LOG): lines, characters, words, paragraphs, byte size,
custom line ranges and (for Markdown) headings. Structured formats stay valid:
JSON arrays are chunked into valid JSON files, XML into files sharing the original
root, HTML into standalone section documents, and DOCX/ODT/DOC/RTF into documents
cut at headings or paragraph ranges. Raw byte splitting of structured formats happens
only when explicitly allowed, and is then flagged with a warning — never silently.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import safe_stem
from app.utils import storage
from . import textdoc
from .textdoc import Elem

PLAIN_TEXT_FORMATS = ("txt", "csv", "tsv", "log")
OFFICE_FORMATS = ("docx", "odt", "doc", "rtf")


def allowed_methods(fmt: str) -> tuple[str, ...]:
    if fmt == "md":
        return ("lines", "chars", "words", "paragraphs", "size", "ranges", "headings")
    if fmt in PLAIN_TEXT_FORMATS:
        return ("lines", "chars", "words", "paragraphs", "size", "ranges")
    if fmt == "json":
        return ("json_array", "jsonl")
    if fmt == "xml":
        return ("xml_elements",)
    if fmt == "html":
        return ("html_sections",)
    if fmt in OFFICE_FORMATS:
        return ("doc_sections", "doc_paragraphs", "doc_ranges")
    return ()


# ---------------------------------------------------------------- shared helpers
def _iter_lines(path: Path, chunk: int = 1024 * 1024):
    """Stream decoded lines of a (possibly huge) text file; newlines are stripped."""
    buffer = ""
    for piece in textdoc._stream_utf8_or_ansi(path, chunk):
        buffer += piece
        *lines, buffer = buffer.split("\n")
        for line in lines:
            yield line.rstrip("\r")
    if buffer:
        yield buffer.rstrip("\r")


def _lines_total(path: Path) -> int:
    return sum(1 for _ in _iter_lines(path))


def _guard_structured(meta: dict) -> None:
    if meta["size"] > get_settings().max_structured_mb * 1024 * 1024:
        raise AppError("file_too_large", 413, max_mb=get_settings().max_structured_mb)


class _PartWriter:
    """Writes numbered part files under the job directory and reports progress."""

    def __init__(self, job, stem: str, ext: str, total_hint: float):
        self.dir = storage.dir_for(job.id, create=True) / "parts"
        self.dir.mkdir(exist_ok=True)
        self.job, self.stem, self.ext = job, stem, ext
        self.total_hint = max(total_hint, 1.0)
        self.index = 0
        self.names: list[str] = []

    def path(self) -> Path:
        self.index += 1
        name = f"{self.stem}-part{self.index:02d}.{self.ext}"
        self.names.append(name)
        return self.dir / name

    def done(self) -> None:
        self.job.set_progress(min(0.95, self.index / self.total_hint))


def _zip_parts(job, meta: dict, names: list[str], parts_dir: Path, folder: str) -> tuple[Path, dict]:
    out = storage.dir_for(job.id, create=True) / "organized.zip"
    stem = safe_stem(meta["original_name"])
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for name in names:
            archive.write(parts_dir / name, arcname=f"{folder}/{name}")
    size = out.stat().st_size
    from app.core.formats import MIME
    result = {"kind": "archive", "compressible": False, "warnings": list(dict.fromkeys(job._split_warnings)),
              "filename": f"{stem}-split.zip", "original_name": meta["original_name"], "format": "zip",
              "mime": MIME["zip"], "size": size, "original_size": meta["size"],
              "saved_bytes": meta["size"] - size,
              "saved_percent": round((meta["size"] - size) / meta["size"] * 100, 1) if meta["size"] else 0.0,
              "previewable": False, "details": {"files": len(names), "method": job._split_method,
                                                 "folder": folder, "parts": len(names)}}
    return out, result


# ---------------------------------------------------------------- plain-text splitting
def _split_plain(job, meta: dict, method: str, size: int | None, ranges,
                 heading_level: int | None, tmpdir: Path | None):
    src = storage.source_path(meta)
    stem = safe_stem(meta["original_name"])
    total_lines = None
    if method in ("lines", "ranges", "paragraphs"):
        total_lines = _lines_total(src) if method != "paragraphs" else None
    writer = _PartWriter(job, stem, meta["format"], (total_lines or (meta["size"] / (size or 1)))+2)

    def new_part():
        return writer.path().open("w", encoding="utf-8", newline="")

    if method == "lines":
        per = size
        fh, count = None, 0
        try:
            for line in _iter_lines(src):
                if fh is None:
                    fh, count = new_part(), 0
                fh.write(line + "\n")
                count += 1
                if count >= per:
                    fh.close()
                    fh = None
                    writer.done()
            if fh is not None:
                fh.close()
        finally:
            if fh is not None:
                fh.close()
    elif method == "paragraphs":
        per, fh, count, para = size, None, 0, []
        try:
            for line in _iter_lines(src):
                if line.strip():
                    para.append(line)
                    continue
                if para:
                    if fh is None:
                        fh, count = new_part(), 0
                    fh.write("\n".join(para) + "\n\n")
                    para = []
                    count += 1
                    if count >= per:
                        fh.close()
                        fh = None
                        writer.done()
            if para:
                if fh is None:
                    fh = new_part()
                fh.write("\n".join(para) + "\n")
            if fh is not None:
                fh.close()
        finally:
            if fh is not None:
                fh.close()
    elif method == "chars":
        per, fh, count = size, None, 0
        try:
            for piece in textdoc._stream_utf8_or_ansi(src):
                pos = 0
                while pos < len(piece):
                    if fh is None:
                        fh, count = new_part(), 0
                    take = min(per - count, len(piece) - pos)
                    fh.write(piece[pos:pos + take])
                    count += take
                    pos += take
                    if count >= per:
                        fh.close()
                        fh = None
                        writer.done()
            if fh is not None:
                fh.close()
        finally:
            if fh is not None:
                fh.close()
    elif method == "words":
        # Tokens are complete only when followed by whitespace (or end of file), so words
        # split across chunk boundaries are never miscounted; the buffer stays small.
        per = size
        token = re.compile(r"\S+\s*")
        buf, fh, part_count, part_text = "", None, 0, []
        try:
            for piece in textdoc._stream_utf8_or_ansi(src):
                buf += piece
                pos = 0
                while True:
                    m = token.match(buf, pos)
                    if not m or m.end() >= len(buf):
                        break  # incomplete tail stays buffered
                    if fh is None:
                        fh = writer.path().open("w", encoding="utf-8", newline="")
                        part_count, part_text = 0, []
                    part_text.append(m.group(0))
                    part_count += 1
                    pos = m.end()
                    if part_count >= per:
                        fh.write("".join(part_text))
                        part_text = []
                        fh.close()
                        fh = None
                        writer.done()
                buf = buf[pos:]
            if part_text:
                # final part: flush the tokens accumulated since the last boundary
                fh.write("".join(part_text))
                part_text = []
                writer.done()
            if buf.strip():
                if fh is None:
                    fh = writer.path().open("w", encoding="utf-8", newline="")
                fh.write(buf)
            if fh is not None:
                fh.close()
                fh = None
        finally:
            if fh is not None:
                fh.close()
    elif method == "size":
        # byte-level split, cut at line boundaries when possible (a maximum size allows
        # a mid-line cut when a single line is longer than the limit)
        per = size
        fh = None
        try:
            with open(src, "rb") as source:
                buf = b""
                while True:
                    data = source.read(1024 * 1024)
                    buf += data
                    while len(buf) >= per:
                        window = buf[:per]
                        cut = window.rfind(b"\n")
                        cut = cut + 1 if cut != -1 else per
                        if fh is None:
                            fh = writer.path().open("wb")
                        fh.write(buf[:cut])
                        buf = buf[cut:]
                        fh.close()
                        fh = None
                        writer.done()
                    if not data:
                        if buf:
                            fh = writer.path().open("wb")
                            fh.write(buf)
                            buf = b""
                            fh.close()
                            fh = None
                            writer.done()
                        break
        finally:
            if fh is not None:
                fh.close()
    elif method == "headings":
        # Markdown-style headings: a line starting with #..###### cuts a new part.
        max_level = min(max(heading_level or 1, 1), 6)
        heading_re = re.compile(r"^(#{1,6})\s+")
        fh, current = None, []

        def flush_part():
            nonlocal fh, current
            if current:
                if fh is None:
                    fh = writer.path().open("w", encoding="utf-8", newline="")
                fh.write("\n".join(current) + "\n")
                current = []
            if fh is not None:
                fh.close()
                fh = None
            writer.done()

        try:
            for line in _iter_lines(src):
                m = heading_re.match(line.lstrip())
                if m and len(m.group(1)) <= max_level:
                    flush_part()
                    current = [line]
                else:
                    current.append(line)
            if current:
                fh = writer.path().open("w", encoding="utf-8", newline="")
                fh.write("\n".join(current) + "\n")
            if fh is not None:
                fh.close()
                fh = None
        finally:
            if fh is not None:
                fh.close()
    elif method == "ranges":
        ordered = sorted(ranges or [], key=lambda r: r[0])
        idx, fh, number, current_end = 0, None, 0, 0
        try:
            for line in _iter_lines(src):
                number += 1
                if idx < len(ordered) and number == ordered[idx][0]:
                    if fh is not None:
                        fh.close()
                    fh = writer.path().open("w", encoding="utf-8", newline="")
                    current_end = ordered[idx][1]
                    idx += 1
                    writer.done()
                if fh is not None and number <= current_end:
                    fh.write(line + "\n")
                    if number == current_end:
                        fh.close()
                        fh = None
            if fh is not None:
                fh.close()  # a range extending past EOF simply ends there
        finally:
            if fh is not None:
                fh.close()
    else:
        raise AppError("invalid_organize_action", 422)
    return writer.dir, writer.names


# ---------------------------------------------------------------- JSON / XML / HTML
def _split_json(job, meta: dict, method: str, size: int | None, allow_raw: bool):
    _guard_structured(meta)
    src = storage.source_path(meta)
    stem = safe_stem(meta["original_name"])
    writer = _PartWriter(job, stem, "json", (meta["size"] / max(size or 1, 1)) + 2)
    if method == "jsonl":
        per, fh, count = size, None, 0
        try:
            for line in _iter_lines(src):
                if not line.strip():
                    continue
                json.loads(line)  # every record must parse; invalid JSONL is rejected, not mangled
                if fh is None:
                    fh, count = writer.path().open("w", encoding="utf-8"), 0
                fh.write(line + "\n")
                count += 1
                if count >= per:
                    fh.close()
                    fh = None
                    writer.done()
            if fh is not None:
                fh.close()
        finally:
            if fh is not None:
                fh.close()
        return writer.dir, writer.names
    # json_array
    try:
        data = json.loads(src.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AppError("json_invalid", 422) from exc
    if not isinstance(data, list):
        if allow_raw:
            job._split_warnings.append("split_raw_fallback")
            return _split_plain(job, {**meta, "format": "json"}, "size", size, None, None, None)
        raise AppError("json_split_structure", 422)
    per = size or 1
    fh = None
    try:
        for start in range(0, len(data), per):
            fh = writer.path().open("w", encoding="utf-8")
            json.dump(data[start:start + per], fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.close()
            fh = None
            writer.done()
    finally:
        if fh is not None:
            fh.close()
    return writer.dir, writer.names


def _split_xml(job, meta: dict, size: int | None, allow_raw: bool):
    import xml.etree.ElementTree as ET

    _guard_structured(meta)
    src = storage.source_path(meta)
    stem = safe_stem(meta["original_name"])
    try:
        # collect namespace declarations so prefixes survive the split
        namespaces = {}
        for event, payload in ET.iterparse(src, events=["start-ns"]):
            prefix, uri = payload
            namespaces[prefix or ""] = uri
        for prefix, uri in namespaces.items():
            ET.register_namespace(prefix, uri)
        tree = ET.parse(src)
        root = tree.getroot()
    except ET.ParseError as exc:
        raise AppError("xml_invalid", 422) from exc
    children = list(root)
    if not children:
        if allow_raw:
            job._split_warnings.append("split_raw_fallback")
            return _split_plain(job, meta, "size", size, None, None, None)
        raise AppError("xml_split_structure", 422)
    per = size or 1
    writer = _PartWriter(job, stem, "xml", len(children) / per + 2)
    fh = None
    try:
        for start in range(0, len(children), per):
            fh = writer.path().open("wb")
            part_root = ET.Element(root.tag, root.attrib)
            part_root.extend(children[start:start + per])
            tree = ET.ElementTree(part_root)
            tree.write(fh, encoding="utf-8", xml_declaration=True)
            fh.close()
            fh = None
            writer.done()
    finally:
        if fh is not None:
            fh.close()
    return writer.dir, writer.names


def _split_html(job, meta: dict, heading_level: int | None):
    _guard_structured(meta)
    src = storage.source_path(meta)
    stem = safe_stem(meta["original_name"])
    text = textdoc.iter_decoded(src)
    lines = text.splitlines(keepends=True)
    line_starts = [0]
    for line in lines:
        line_starts.append(line_starts[-1] + len(line))

    def offset_of(pos):
        return line_starts[pos[0] - 1] + pos[1]

    import html.parser as hp

    body_start = body_end = head_start = head_end = None
    heading_offsets: list[tuple[int, int]] = []  # (level, char offset)
    depth_skip = 0

    class Finder(hp.HTMLParser):
        def handle_starttag(self, tag, attrs):
            nonlocal body_start, head_start, depth_skip
            tag = tag.lower()
            if tag in ("script", "style", "svg"):
                depth_skip += 1
                return
            if depth_skip:
                return
            if tag == "body" and body_start is None:
                body_start = offset_of(self.getpos())
            elif tag == "head" and head_start is None:
                head_start = offset_of(self.getpos())
            elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                heading_offsets.append((int(tag[1]), offset_of(self.getpos())))

        def handle_endtag(self, tag):
            nonlocal body_end, head_end, depth_skip
            tag = tag.lower()
            if tag in ("script", "style", "svg") and depth_skip:
                depth_skip -= 1
                return
            if depth_skip:
                return
            if tag == "body" and body_end is None:
                body_end = offset_of(self.getpos())
            elif tag == "head" and head_end is None:
                head_end = offset_of(self.getpos())

    finder = Finder(convert_charrefs=True)
    finder.feed(text)
    finder.close()
    max_level = min(max(heading_level or 2, 1), 6)
    if body_start is None:  # HTML fragment without <body>: treat the whole file as the body
        body_start, body_end = 0, len(text)
    boundaries = sorted({offset for level, offset in heading_offsets if level <= max_level})
    if not boundaries:
        raise AppError("html_no_sections", 422)
    end = body_end if body_end is not None else len(text)
    writer = _PartWriter(job, stem, "html", len(boundaries) + 1)
    head_html = text[head_start:head_end] if head_start is not None and head_end is not None else ""
    inner_head = re.sub(r"^<head[^>]*>", "", head_html, count=1, flags=re.IGNORECASE)  # offsets include the opening tag
    doctype_m = re.match(r"\s*<!DOCTYPE[^>]*>", text, re.IGNORECASE)
    doctype = doctype_m.group(0) if doctype_m else "<!DOCTYPE html>"
    parts: list[str] = []
    first = boundaries[0]
    preamble = re.sub(r"^<body[^>]*>", "", text[body_start:first], count=1, flags=re.IGNORECASE).strip()
    if preamble:
        parts.append(preamble)
    for i, start in enumerate(boundaries):
        stop = boundaries[i + 1] if i + 1 < len(boundaries) else end
        section = re.sub(r"</?body[^>]*>$", "", text[start:stop].strip(), count=1, flags=re.IGNORECASE).strip()
        if section:
            parts.append(section)
    fh = None
    try:
        for section in parts:
            fh = writer.path().open("w", encoding="utf-8")
            fh.write(f"{doctype}\n<html><head>{inner_head}</head><body>{section}\n</body></html>\n")
            fh.close()
            fh = None
            writer.done()
    finally:
        if fh is not None:
            fh.close()
    return writer.dir, writer.names


# ---------------------------------------------------------------- office splitting
def _split_office(job, meta: dict, method: str, size: int | None, ranges, heading_level: int | None):
    src = storage.source_path(meta)
    stem = safe_stem(meta["original_name"])
    warns: list[str] = []
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        elements = textdoc.read_elements(src, meta["format"], warns, Path(td))
    blocks = [e for e in elements if e.kind != "pagebreak"]
    if not blocks:
        raise AppError("invalid_document", 422)
    max_level = min(max(heading_level or 1, 1), 6)

    if method == "doc_sections":
        groups: list[list[Elem]] = []
        current: list[Elem] = []
        started = False
        for e in blocks:
            if e.kind == "heading" and e.level <= max_level:
                if current:
                    groups.append(current)
                current = [e]
                started = True
            else:
                current.append(e)
        if current:
            groups.append(current)
        if not started:
            raise AppError("doc_no_sections", 422)
    elif method == "doc_paragraphs":
        per = size or 1
        groups = [blocks[i:i + per] for i in range(0, len(blocks), per)]
    else:  # doc_ranges: element (block) ranges, 1-based inclusive
        groups = []
        for start, end in (ranges or []):
            if start < 1 or end < start or end > len(blocks):
                raise AppError("invalid_range", 422)
            groups.append(blocks[start - 1:end])
        if not groups:
            raise AppError("invalid_range", 422)

    import docx
    writer = _PartWriter(job, stem, "docx", len(groups) + 1)
    fh = None
    try:
        for group in groups:
            path = writer.path()
            document = docx.Document()
            textdoc._add_elems_to_docx(document, group)
            document.save(str(path))
            writer.done()
    finally:
        if fh is not None:
            fh.close()
    if meta["format"] != "docx":
        job._split_warnings.append("office_split_docx_output")
    job._split_warnings.extend(warns)
    return writer.dir, writer.names


# ---------------------------------------------------------------- entry point
def run(job, meta: dict, method: str, size: int | None = None, ranges=None,
        heading_level: int | None = None, allow_raw: bool = False):
    fmt = meta["format"]
    if method not in allowed_methods(fmt):
        raise AppError("invalid_organize_action", 422)
    needs_size = method in ("lines", "chars", "words", "paragraphs", "size", "json_array", "jsonl", "doc_paragraphs")
    needs_ranges = method in ("ranges", "doc_ranges")
    if needs_size and (not size or size < 1):
        raise AppError("invalid_request", 422)
    if needs_ranges and not ranges:
        raise AppError("invalid_request", 422)
    if size is not None:
        if method == "size":
            if size < 64:  # a part smaller than 64 bytes is never meaningful
                raise AppError("invalid_request", 422)
            size = min(size, 8 * 1024 * 1024 * 1024)
        else:
            size = min(size, 100_000_000)
    job._split_warnings: list[str] = []
    job._split_method = method
    tmpdir = storage.dir_for(job.id, create=True) / "split-tmp"
    tmpdir.mkdir(exist_ok=True)
    if fmt == "json":
        parts_dir, names = _split_json(job, meta, method, size, allow_raw)
    elif fmt == "xml":
        parts_dir, names = _split_xml(job, meta, size, allow_raw)
    elif fmt == "html":
        parts_dir, names = _split_html(job, meta, heading_level)
    elif fmt in OFFICE_FORMATS:
        parts_dir, names = _split_office(job, meta, method, size, ranges, heading_level)
    else:
        parts_dir, names = _split_plain(job, meta, method, size, ranges, heading_level, tmpdir)
    folder = f"{safe_stem(meta['original_name'])}-parts"
    out, result = _zip_parts(job, meta, names, parts_dir, folder)
    return out, result
