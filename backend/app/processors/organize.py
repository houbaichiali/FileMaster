"""Bounded PDF organization and archive operations."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import safe_stem, sanitize_filename
from app.services.jobs import Job
from app.utils import storage
from app.processors.spreadsheet import organize as spreadsheet_organize


def _output(job: Job, suffix: str) -> Path:
    return storage.dir_for(job.id, create=True) / f"organized.{suffix}"


def _pdf(meta: dict) -> pymupdf.Document:
    if meta["format"] != "pdf":
        raise AppError("organize_pdf_required", 415)
    try:
        doc = pymupdf.open(storage.source_path(meta))
        if doc.needs_pass:
            doc.close()
            raise AppError("pdf_encrypted", 422)
        return doc
    except AppError:
        raise
    except Exception:
        raise AppError("invalid_document", 422)


def run(job: Job, metas: list[dict], action: str, pages: list[int] | None = None,
        pages_per_file: int = 1, output_format: str | None = None, has_header: bool = True,
        row_ranges: list[tuple[int, int]] | None = None, merge_axis: str = "rows",
        blank_separator: bool = False, allow_mismatched_headers: bool = False,
        region_output: str = "sheets", merge_format: str | None = None, text_separator: str = "blank",
        custom_text: str | None = None, split_method: str | None = None, split_size: int | None = None,
        heading_level: int | None = None, allow_raw: bool = False,
        image_page_size: str = "auto", image_orientation: str = "auto",
        image_margin: str = "none", image_quality: int = 92) -> tuple[Path, dict]:
    settings = get_settings()
    total_size = sum(int(meta["size"]) for meta in metas)
    if action == "text_merge":
        from . import textdoc
        return textdoc.merge(job, metas, merge_format, text_separator, custom_text)
    if action == "text_split":
        from . import textsplit
        return textsplit.run(job, metas[0], split_method, split_size, row_ranges, heading_level, allow_raw)
    if action == "image_merge":
        from . import images_pdf
        return images_pdf.merge_images(job, metas, image_page_size, image_orientation, image_margin, image_quality)
    if action.startswith("table_"):
        return spreadsheet_organize.run(job, metas, action, output_format, has_header, row_ranges,
                                        merge_axis, blank_separator, allow_mismatched_headers, region_output)
    if action == "zip":
        out = _output(job, "zip")
        seen: set[str] = set()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for index, meta in enumerate(metas, 1):
                name = sanitize_filename(meta["original_name"])
                if name.lower() in seen:
                    name = f"{index}-{name}"
                seen.add(name.lower())
                archive.write(storage.source_path(meta), arcname=name)
                job.set_progress(index / len(metas))
        return out, _result(out, "zip", "organized-files.zip", total_size, {"files": len(metas)})

    if len(metas) != 1 and action != "merge":
        raise AppError("invalid_organize_inputs", 422)
    sources = [_pdf(meta) for meta in metas]
    try:
        page_count = sum(len(doc) for doc in sources)
        if page_count > settings.max_pdf_pages:
            raise AppError("too_many_pages", 422, max=settings.max_pdf_pages)
        stem = safe_stem(metas[0]["original_name"])
        if action == "merge":
            if len(sources) < 2:
                raise AppError("organize_merge_requires_two", 422)
            result = pymupdf.open()
            try:
                for index, doc in enumerate(sources, 1):
                    result.insert_pdf(doc)
                    job.set_progress(0.85 * index / len(sources))
                out = _output(job, "pdf")
                result.save(out, garbage=3, deflate=True)
            finally:
                result.close()
            return out, _result(out, "pdf", "merged.pdf", total_size,
                                {"files": len(metas), "pages": page_count})

        source = sources[0]
        if action == "extract":
            selected = pages or []
            if not selected or len(set(selected)) != len(selected) or any(p < 1 or p > len(source) for p in selected):
                raise AppError("invalid_page_selection", 422)
            result = pymupdf.open()
            try:
                for index, number in enumerate(selected, 1):
                    result.insert_pdf(source, from_page=number - 1, to_page=number - 1)
                    job.set_progress(0.85 * index / len(selected))
                out = _output(job, "pdf")
                result.save(out, garbage=3, deflate=True)
            finally:
                result.close()
            return out, _result(out, "pdf", f"{stem}-pages.pdf", total_size,
                                {"pages": len(selected), "source_pages": len(source)})

        if action == "split":
            chunk = max(1, pages_per_file)
            out = _output(job, "zip")
            with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
                for start in range(0, len(source), chunk):
                    part = pymupdf.open()
                    try:
                        part.insert_pdf(source, from_page=start, to_page=min(len(source) - 1, start + chunk - 1))
                        data = part.tobytes(garbage=3, deflate=True)
                    finally:
                        part.close()
                    archive.writestr(f"{stem}-pages-{start + 1}-{min(len(source), start + chunk)}.pdf", data)
                    job.set_progress(min(0.95, (start + chunk) / len(source)))
            return out, _result(out, "zip", f"{stem}-split.zip", total_size,
                                {"pages": len(source), "files": (len(source) + chunk - 1) // chunk})
        raise AppError("invalid_organize_action", 422)
    finally:
        for source in sources:
            source.close()


def _result(out: Path, fmt: str, filename: str, original_size: int, details: dict) -> dict:
    from app.core.formats import MIME
    return {"kind": "document" if fmt == "pdf" else "archive", "compressible": False,
            "warnings": [], "filename": filename, "original_name": filename, "format": fmt,
            "mime": MIME[fmt], "size": out.stat().st_size, "original_size": original_size,
            "saved_bytes": original_size - out.stat().st_size,
            "saved_percent": round((original_size - out.stat().st_size) / original_size * 100, 1) if original_size else 0.0,
            "previewable": fmt == "pdf", "details": details}
