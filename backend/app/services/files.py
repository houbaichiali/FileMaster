"""Registering a file (upload or adopted job output) as a source file with verified metadata."""
from pathlib import Path

from PIL import Image

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.formats import CONVERSIONS, PREVIEWABLE, can_compress, kind_of
from app.core.security import detect_format
from app.processors.spreadsheet.convert import validate as validate_spreadsheet
from app.utils import storage
from app.utils.ffmpeg import probe


def inspect(src: Path, fmt: str, kind: str) -> dict:
    s = get_settings()
    info: dict = {}
    if kind in ("audio", "video"):
        info = probe(src)
        if kind == "video" and not info["has_video"]:
            raise AppError("no_video_stream", 422)
    elif kind == "image":
        Image.MAX_IMAGE_PIXELS = s.max_image_pixels
        try:
            with Image.open(src) as im:
                info = {"width": im.width, "height": im.height}
        except Image.DecompressionBombError:
            raise AppError("image_too_large", 413)
        except Exception:
            raise AppError("invalid_image", 422)
        if info["width"] * info["height"] > s.max_image_pixels:
            raise AppError("image_too_large", 413)
    elif kind == "spreadsheet":
        info = validate_spreadsheet(src, fmt)
    elif kind == "document":
        if fmt == "pdf":
            import pymupdf
            try:
                with pymupdf.open(src) as doc:
                    if doc.needs_pass:
                        raise AppError("pdf_encrypted", 422)
                    if len(doc) > s.max_pdf_pages:
                        raise AppError("too_many_pages", 422, max=s.max_pdf_pages)
                    info = {"pages": len(doc)}
            except AppError:
                raise
            except Exception:
                raise AppError("invalid_document", 422)
        elif fmt == "json":
            info = _validate_json(src)
        elif fmt == "xml":
            info = _validate_xml(src)
        elif fmt == "odt":
            info = _validate_odt(src)
        elif fmt == "doc":
            from app.processors import soffice
            info = {"converter": soffice.available()}
    return info


def _validate_json(src: Path) -> dict:
    """JSON must parse fully (up to the configured guard): one document, or JSON Lines
    (one JSON value per line, a common Notepad/log export). Beyond the guard a structural
    check applies."""
    import json
    if src.stat().st_size > get_settings().max_structured_mb * 1024 * 1024:
        return _structural_check(src)
    try:
        text = src.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError("json_invalid", 422) from exc
    try:
        json.loads(text)
        return {}
    except json.JSONDecodeError:
        pass
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise AppError("json_invalid", 422)
    for line in lines:
        try:
            json.loads(line)
        except json.JSONDecodeError as exc:
            raise AppError("json_invalid", 422) from exc
    return {"records": len(lines)}


def _validate_xml(src: Path) -> dict:
    import xml.etree.ElementTree as ET
    if src.stat().st_size > get_settings().max_structured_mb * 1024 * 1024:
        return _structural_check(src)
    try:
        context = ET.iterparse(src, events=("start", "end"))
        for event, element in context:
            if event == "end":
                element.clear()  # streaming check: the tree is discarded as it grows
    except ET.ParseError as exc:
        raise AppError("xml_invalid", 422) from exc
    return {}


def _validate_odt(src: Path) -> dict:
    import zipfile
    try:
        with zipfile.ZipFile(src) as zf:
            names = zf.namelist()
    except zipfile.BadZipFile as exc:
        raise AppError("invalid_document", 422) from exc
    if "content.xml" not in names:
        raise AppError("invalid_document", 422)
    return {}


def _structural_check(src: Path) -> dict:
    """Above the parse guard: verify the envelope characters only (documented in the report)."""
    size = src.stat().st_size
    with open(src, "rb") as fh:
        head = fh.read(4096).lstrip(b"\xef\xbb\xbf \t\r\n")
        fh.seek(max(size - 64, 0))
        tail = fh.read().rstrip(b" \t\r\n")
    if head[:1] not in (b"{", b"[", b"<"):
        raise AppError("invalid_document", 422)
    if tail[-1:] not in (b"}", b"]", b">"):
        raise AppError("invalid_document", 422)
    return {"checked": "structural"}


def register(file_id: str, tmp: Path, name: str, size: int) -> dict:
    """Detect the real format of `tmp`, move it to source.<fmt>, write and return the metadata."""
    folder = storage.dir_for(file_id)
    fmt = detect_format(tmp, name)
    src = folder / f"source.{fmt}"
    tmp.rename(src) if tmp.parent == folder else _place(tmp, src)
    kind = kind_of(fmt)
    info = inspect(src, fmt, kind)
    meta = {"id": file_id, "original_name": name, "format": fmt, "kind": kind, "size": size, "info": info,
            "targets": CONVERSIONS[fmt], "previewable": fmt in PREVIEWABLE, "compressible": can_compress(fmt)}
    storage.write_meta(file_id, meta)
    return meta


def _place(tmp: Path, dest: Path) -> None:
    """Hard-link (instant, no copy) when possible; copy otherwise. The original is left untouched."""
    import os
    try:
        os.link(tmp, dest)
    except OSError:
        storage.copy_limited(tmp, dest)
