"""LibreOffice bridge: high-fidelity conversion for DOC / RTF / ODT / DOCX / HTML.

LibreOffice is optional. When installed, office documents keep their images and
layout through real rendering; without it, FileMaster falls back to internal
basic readers and says so (never silently degrading output).
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import AppError


def available() -> bool:
    return shutil.which(get_settings().soffice_path) is not None


def convert(src: Path, target: str, outdir: Path) -> Path:
    """Convert `src` to `target` (e.g. "docx", "pdf") into `outdir` and return the produced file."""
    soffice = get_settings().soffice_path
    outdir.mkdir(parents=True, exist_ok=True)
    # A private profile avoids clashes with concurrent soffice runs and first-run wizards.
    cmd = [soffice, "--headless", "--norestore", f"-env:UserInstallation=file://{outdir / '.lo-profile'}",
           "--convert-to", target, "--outdir", str(outdir), str(src)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=get_settings().soffice_timeout_s)
    except subprocess.TimeoutExpired as exc:
        raise AppError("conversion_failed", 422) from exc
    except OSError as exc:
        raise AppError("conversion_failed", 422) from exc
    produced = list(outdir.glob(f"*.{target}"))
    if proc.returncode != 0 or not produced:
        raise AppError("conversion_failed", 422)
    return produced[0]


def to_docx(src: Path, fmt: str, tmpdir: Path) -> Path:
    """Normalize DOC / RTF / ODT (and DOCX passthrough) to a DOCX file for element-level reading."""
    if fmt == "docx":
        return src
    if not available():
        raise AppError("doc_requires_converter", 422, format=fmt)
    return convert(src, "docx", tmpdir)


def to_pdf(src: Path, tmpdir: Path) -> Path:
    if not available():
        raise AppError("doc_requires_converter", 422)
    return convert(src, "pdf", tmpdir)
