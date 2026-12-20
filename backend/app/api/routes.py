import shutil
from pathlib import Path

import json
import re
from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import FileResponse

from app.api.schemas import (CompressRequest, ConvertRequest, ImageEditRequest, OrganizeRequest,
                             SpreadsheetInspectRequest, TextInspectRequest, TrimRequest, UploadSessionRequest)
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.formats import CONVERSIONS, MIME, PREVIEWABLE, TEXT_FAMILY, normalize
from app.core.security import sanitize_filename, valid_id
from app.processors import organize
from app.processors.textsplit import allowed_methods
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
    return {"conversions": CONVERSIONS, "max_upload_mb": None, "ttl_minutes": s.file_ttl_minutes,
            "levels": ["low", "medium", "high", "maximum"]}


@router.post("/upload")
async def upload(file: UploadFile):
    name = sanitize_filename(file.filename)
    file_id = storage.new_id()
    folder = storage.dir_for(file_id, create=True)
    tmp = folder / "upload.tmp"
    try:
        size = 0
        with open(tmp, "wb") as fh:
            while chunk := await file.read(8 * 1024 * 1024):
                size += len(chunk)
                storage.write_limited(fh, chunk)
        if size == 0:
            raise AppError("empty_file", 422)
        return register(file_id, tmp, name, size)
    except BaseException:
        storage.delete(file_id)
        raise


@router.post("/upload-sessions")
def start_upload_session(req: UploadSessionRequest):
    name = sanitize_filename(req.filename)
    if req.upload_id:
        upload_id = valid_id(req.upload_id)
        folder = storage.dir_for(upload_id)
        state_file = folder / "upload.json"
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AppError("upload_session_invalid", 404)
        if state.get("filename") != name or state.get("size") != req.size:
            raise AppError("upload_session_invalid", 409)
    else:
        upload_id = storage.new_id()
        folder = storage.dir_for(upload_id, create=True)
        state = {"filename": name, "size": req.size, "offset": 0}
        (folder / "upload.json").write_text(json.dumps(state), encoding="utf-8")
    storage.reserve(upload_id, req.size - int(state["offset"]))
    storage.touch(upload_id)
    return {"upload_id": upload_id, "offset": state["offset"], "chunk_size": 8 * 1024 * 1024}


@router.put("/upload-sessions/{upload_id}")
async def append_upload_chunk(upload_id: str, request: Request):
    upload_id = valid_id(upload_id)
    storage.touch(upload_id)
    folder = storage.dir_for(upload_id)
    state_file, data_file = folder / "upload.json", folder / "upload.part"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AppError("upload_session_invalid", 404)
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", request.headers.get("content-range", ""))
    if not match:
        raise AppError("invalid_content_range", 422)
    start, end, total = map(int, match.groups())
    if start != state["offset"] or total != state["size"] or end < start or end >= total:
        raise AppError("invalid_content_range", 422)
    expected = end - start + 1
    if expected > 8 * 1024 * 1024 or int(request.headers.get("content-length", expected)) != expected:
        raise AppError("invalid_content_range", 413)
    body = await request.body()
    if len(body) != expected:
        raise AppError("invalid_content_range", 422)
    with storage.upload_lock(upload_id):
        storage.touch(upload_id)
        state = json.loads(state_file.read_text(encoding="utf-8"))
        if start != state["offset"] or total != state["size"]:
            raise AppError("invalid_content_range", 409, offset=state["offset"])
        actual_size = data_file.stat().st_size if data_file.exists() else 0
        if actual_size > state["offset"]:
            with open(data_file, "r+b") as fh:
                fh.truncate(state["offset"])
        elif actual_size < state["offset"]:
            state["offset"] = actual_size
            state_file.write_text(json.dumps(state), encoding="utf-8")
            raise AppError("upload_offset_mismatch", 409, offset=actual_size)
        storage.reserve(upload_id, state["size"] - state["offset"])
        with open(data_file, "ab") as fh:
            storage.write_reserved(upload_id, fh, body)
        state["offset"] = end + 1
        state_file.write_text(json.dumps(state), encoding="utf-8")
        storage.touch(upload_id)
        if state["offset"] < state["size"]:
            return {"complete": False, "offset": state["offset"]}
        try:
            meta = register(upload_id, data_file, state["filename"], state["size"])
        except BaseException:
            storage.delete(upload_id, force=True)
            raise
        state_file.unlink(missing_ok=True)
        storage.release_reservation(upload_id)
        return {"complete": True, "file": meta}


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
    job = get_manager().submit("convert", lambda j: ops.convert(j, meta, target), meta["id"])
    return {"job_id": job.id}


@router.post("/compress", status_code=202)
def compress(req: CompressRequest):
    meta = storage.read_meta(valid_id(req.file_id))
    opts = req.model_dump(exclude={"file_id"})
    opts["output_format"] = _opt_fmt(req.output_format)
    job = get_manager().submit("compress", lambda j: ops.compress(j, meta, opts), meta["id"])
    return {"job_id": job.id}


@router.post("/image/edit", status_code=202)
def image_edit(req: ImageEditRequest):
    meta = storage.read_meta(valid_id(req.file_id))
    opts = req.model_dump(exclude={"file_id"})
    opts["output_format"] = _opt_fmt(req.output_format)
    job = get_manager().submit("image-edit", lambda j: ops.edit_image(j, meta, opts), meta["id"])
    return {"job_id": job.id}


@router.post("/trim", status_code=202)
def trim(req: TrimRequest):
    meta = storage.read_meta(valid_id(req.file_id))
    if req.end <= req.start:
        raise AppError("invalid_range", 422)
    opts = req.model_dump(exclude={"file_id"})
    opts["output_format"] = _opt_fmt(req.output_format)
    job = get_manager().submit("trim", lambda j: ops.trim(j, meta, opts), meta["id"])
    return {"job_id": job.id}


@router.post("/organize", status_code=202)
def organize_files(req: OrganizeRequest):
    ids = [valid_id(value) for value in req.file_ids]
    if len(ids) != len(set(ids)):
        raise AppError("duplicate_file", 422)
    metas = [storage.read_meta(value) for value in ids]
    table_actions = {"table_merge", "table_sheets", "table_sheet_files", "table_split", "table_regions"}
    if req.action in table_actions and any(meta["kind"] != "spreadsheet" for meta in metas):
        raise AppError("organize_spreadsheet_required", 415)
    if req.action == "table_merge" and len(metas) < 2:
        raise AppError("organize_multiple_spreadsheets_required", 422)
    if req.action == "table_split" and len(metas) != 1:
        raise AppError("invalid_organize_inputs", 422)
    if req.action == "image_merge":
        if any(meta["kind"] != "image" for meta in metas):
            raise AppError("organize_images_required", 415)
    elif req.action == "text_merge":
        if len(metas) < 2:
            raise AppError("organize_text_merge_requires_two", 422)
        if any(meta["format"] not in TEXT_FAMILY | {"pdf"} for meta in metas):
            raise AppError("organize_text_required", 415)
    elif req.action == "text_split":
        if len(metas) != 1:
            raise AppError("invalid_organize_inputs", 422)
        fmt = metas[0]["format"]
        if fmt not in TEXT_FAMILY:
            raise AppError("organize_text_required", 415)
        if req.split_method not in allowed_methods(fmt):
            raise AppError("text_split_method_invalid", 422, format=fmt)
    elif req.action not in table_actions and any(meta["kind"] == "spreadsheet" for meta in metas) and req.action != "zip":
        raise AppError("organize_pdf_required", 415)
    if req.action == "merge" and (len(metas) < 2 or any(m["format"] != "pdf" for m in metas)):
        raise AppError("organize_merge_requires_two", 422)
    if req.action in ("split", "extract") and (len(metas) != 1 or metas[0]["format"] != "pdf"):
        raise AppError("organize_pdf_required", 415)
    if req.action == "extract" and req.pages is None:
        raise AppError("invalid_page_selection", 422)
    if req.action == "zip" and len(metas) < 1:
        raise AppError("invalid_organize_inputs", 422)
    job = get_manager().submit("organize", lambda j: organize.run(
        j, metas, req.action, req.pages, req.pages_per_file, req.output_format, req.has_header, req.row_ranges,
        req.merge_axis, req.blank_separator, req.allow_mismatched_headers, req.region_output,
        req.merge_format, req.text_separator, req.custom_text, req.split_method, req.split_size,
        req.heading_level, req.allow_raw, req.image_page_size, req.image_orientation,
        req.image_margin, req.image_quality),
                                metas[0]["id"] if len(metas) == 1 else None, tuple(ids))
    return {"job_id": job.id}


@router.post("/organize/inspect")
def inspect_spreadsheets(req: SpreadsheetInspectRequest):
    ids = [valid_id(value) for value in req.file_ids]
    if len(ids) != len(set(ids)):
        raise AppError("duplicate_file", 422)
    metas = [storage.read_meta(value) for value in ids]
    if any(meta["kind"] != "spreadsheet" for meta in metas):
        raise AppError("organize_spreadsheet_required", 415)
    from app.processors.spreadsheet.organize import inspect_merge
    return inspect_merge(metas, req.output_format, req.has_header)


@router.post("/organize/inspect-text")
def inspect_text(req: TextInspectRequest):
    ids = [valid_id(value) for value in req.file_ids]
    if len(ids) != len(set(ids)):
        raise AppError("duplicate_file", 422)
    metas = [storage.read_meta(value) for value in ids]
    if any(meta["format"] not in TEXT_FAMILY | {"pdf"} for meta in metas):
        raise AppError("organize_text_required", 415)
    from app.processors.textdoc import inspect_text_merge
    return inspect_text_merge(metas, req.output_format)


@router.get("/jobs/{job_id}")
def job_status(job_id: str):
    job = get_manager().get(valid_id(job_id))
    if job.state == "done" and (job.out_path is None or not job.out_path.is_file()):
        raise AppError("result_expired", 410)
    return job.public()


@router.delete("/jobs/{job_id}", status_code=204)
def delete_job(job_id: str):
    get_manager().remove(valid_id(job_id))


def _finished(job_id: str):
    job = get_manager().get(valid_id(job_id))
    if job.state != "done" or job.out_path is None or not job.out_path.is_file():
        raise AppError("result_expired" if job.state == "done" else "result_not_ready", 410 if job.state == "done" else 409)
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
