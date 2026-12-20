"""Streaming ZIP compression: packages any single file into a ZIP without loading it into RAM.

Used by the compression page for text-bearing formats (TXT, MD, HTML, XML, JSON, CSV, TSV,
DOCX, ODT, RTF, DOC). The source is read in 1 MiB chunks, so even multi-gigabyte files
compress with constant memory; ZIP64 is always enabled for results above 4 GiB.
"""
import zipfile
from pathlib import Path

from app.core.errors import AppError

CHUNK = 1024 * 1024


def compress(src: Path, out: Path, on_progress=None, arcname: str | None = None) -> dict:
    total = src.stat().st_size
    name = arcname or src.name
    done = 0
    try:
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            with archive.open(name, "w", force_zip64=True) as target:
                with open(src, "rb") as source:
                    while chunk := source.read(CHUNK):
                        target.write(chunk)
                        done += len(chunk)
                        if on_progress:
                            on_progress(done / total if total else 1.0)
    except OSError as exc:
        raise AppError("processing_failed", 422) from exc
    return {"mode": "zip_stream", "bytes_in": total}
