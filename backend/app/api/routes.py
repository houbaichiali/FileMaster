import shutil
from pathlib import Path

from fastapi import APIRouter, UploadFile
from fastapi.responses import FileResponse

from app.api.schemas import CompressRequest, ConvertRequest, ImageEditRequest, TrimRequest
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.formats import CONVERSIONS, MIME, PREVIEWABLE, normalize
from app.core.security import sanitize_filename, valid_id
from app.services import operations as ops
from app.services.files import register
from app.services.jobs import get_manager
from app.utils import storage

router = APIRouter(prefix="/api")

_NO_SNIFF = {"X-Content-Type-Options": "nosniff"}


def _opt_fmt(value: str | None) -> str | None:
    return normalize(value) if value else None


@router.get("/health")
def health():
    return {"status": "ok", "ffmpeg": shutil.which(get_settings().ffmpeg_path) is not None,
            "ffprobe": shutil.which(get_settings().ffprobe_path) is not None}


@router.get("/formats")
def formats():
    s = get_settings()
    return {"conversions": CONVERSIONS, "max_upload_mb": s.max_upload_mb, "ttl_minutes": s.file_ttl_minutes,
            "levels": ["low", "medium", "high", "maximum"]}


@router.post("/upload")
async def upload(file: UploadFile):
    s = get_settings()
    name = sanitize_filename(file.filename)
    file_id = storage.new_id()
    folder = storage.dir_for(file_id, create=True)
    tmp = folder / "upload.tmp"
    try:
        size = 0
        with open(tmp, "wb") as fh:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > s.max_upload_bytes:
                    raise AppError("file_too_large", 413, max_mb=s.max_upload_mb)
                fh.write(chunk)
        if size == 0:
            raise AppError("empty_file", 422)
        return register(file_id, tmp, name, size)
    except BaseException:
        storage.delete(file_id)
        raise


@router.get("/files/{file_id}/preview")
def preview_source(file_id: str):
    meta = storage.read_meta(valid_id(file_id))
    if meta["format"] not in PREVIEWABLE:
        raise AppError("preview_not_available", 415)
    return _serve(storage.source_path(meta), meta["format"], meta["original_name"], inline=True)


@router.get("/files/{file_id}")
def file_info(file_id: str):
    return storage.read_meta(valid_id(file_id))


@router.delete("/files/{file_id}", status_code=204)
def delete_file(file_id: str):
    storage.delete(valid_id(file_id))


def _serve(path: Path, fmt: str, filename: str, inline: bool) -> FileResponse:
    headers = dict(_NO_SNIFF)
    if fmt != "pdf":
        headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(path, media_type=MIME[fmt], filename=filename, headers=headers,
                        content_disposition_type="inline" if inline else "attachment")


@router.post("/convert", status_code=202)
def convert(req: ConvertRequest):
    meta = storage.read_meta(valid_id(req.file_id))
    target = normalize(req.target)
    if target not in CONVERSIONS.get(meta["format"], []):
        raise AppError("unsupported_conversion", 400)
    job = get_manager().submit("convert", lambda j: ops.convert(j, meta, target))
    return {"job_id": job.id}


@router.post("/compress", status_code=202)
def compress(req: CompressRequest):
    meta = storage.read_meta(valid_id(req.file_id))
    opts = req.model_dump(exclude={"file_id"})
    opts["output_format"] = _opt_fmt(req.output_format)
    job = get_manager().submit("compress", lambda j: ops.compress(j, meta, opts))
    return {"job_id": job.id}


@router.post("/image/edit", status_code=202)
def image_edit(req: ImageEditRequest):
    meta = storage.read_meta(valid_id(req.file_id))
    opts = req.model_dump(exclude={"file_id"})
    opts["output_format"] = _opt_fmt(req.output_format)
    job = get_manager().submit("image-edit", lambda j: ops.edit_image(j, meta, opts))
    return {"job_id": job.id}


@router.post("/trim", status_code=202)
def trim(req: TrimRequest):
    meta = storage.read_meta(valid_id(req.file_id))
    if req.end <= req.start:
        raise AppError("invalid_range", 422)
    opts = req.model_dump(exclude={"file_id"})
    opts["output_format"] = _opt_fmt(req.output_format)
    job = get_manager().submit("trim", lambda j: ops.trim(j, meta, opts))
    return {"job_id": job.id}


@router.get("/jobs/{job_id}")
def job_status(job_id: str):
    return get_manager().get(valid_id(job_id)).public()


def _finished(job_id: str):
    job = get_manager().get(valid_id(job_id))
    if job.state != "done" or job.out_path is None or not job.out_path.is_file():
        raise AppError("result_not_ready", 409)
    storage.touch(job.id)
    return job


@router.post("/jobs/{job_id}/adopt")
def adopt(job_id: str):
    """Turn a finished job's output into a regular source file (no re-upload) so another tool can work on it."""
    job = _finished(job_id)
    if job.adopted:
        try:
            return storage.read_meta(job.adopted)  # idempotent: a double click does not duplicate the file
        except AppError:
            job.adopted = None
    file_id = storage.new_id()
    folder = storage.dir_for(file_id, create=True)
    try:
        meta = register(file_id, job.out_path, job.result["filename"], job.out_path.stat().st_size)
    except BaseException:
        storage.delete(file_id)
        raise
    job.adopted = file_id
    storage.touch(job.id)
    return meta


@router.get("/jobs/{job_id}/download")
def download(job_id: str):
    job = _finished(job_id)
    return _serve(job.out_path, job.result["format"], job.result["filename"], inline=False)


@router.get("/jobs/{job_id}/preview")
def preview_result(job_id: str):
    job = _finished(job_id)
    if job.result["format"] not in PREVIEWABLE:
        raise AppError("preview_not_available", 415)
    return _serve(job.out_path, job.result["format"], job.result["filename"], inline=True)
