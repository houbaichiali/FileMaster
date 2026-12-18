"""Isolated per-file / per-job working directories with TTL cleanup."""
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import valid_id

_capacity_lock = threading.RLock()
_protected_ids: set[str] = set()
_reservations: dict[str, int] = {}
_upload_locks: dict[str, threading.RLock] = {}


def _root() -> Path:
    root = get_settings().root
    root.mkdir(parents=True, exist_ok=True)
    return root


def new_id() -> str:
    return uuid.uuid4().hex


def dir_for(item_id: str, create: bool = False) -> Path:
    path = _root() / valid_id(item_id)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def write_meta(item_id: str, meta: dict) -> None:
    (dir_for(item_id) / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def touch(item_id: str) -> None:
    """Sliding expiration: anything still in use is never swept by the TTL cleanup."""
    try:
        os.utime(dir_for(item_id), None)
    except OSError:
        pass


def read_meta(item_id: str) -> dict:
    path = dir_for(item_id) / "meta.json"
    if not path.is_file():
        raise AppError("file_not_found", 404)
    touch(item_id)
    return json.loads(path.read_text(encoding="utf-8"))


def source_path(meta: dict) -> Path:
    return dir_for(meta["id"]) / f"source.{meta['format']}"


def delete(item_id: str, *, force: bool = False) -> None:
    item_id = valid_id(item_id)
    with upload_lock(item_id):
        with _capacity_lock:
            if item_id in _protected_ids and not force:
                raise AppError("file_busy", 409)
            shutil.rmtree(dir_for(item_id), ignore_errors=True)
            _reservations.pop(item_id, None)
            _protected_ids.discard(item_id)
            _upload_locks.pop(item_id, None)


def reserve(item_id: str, amount: int) -> None:
    """Reserve actual free disk space for this upload, without an application quota."""
    item_id = valid_id(item_id)
    if amount < 0:
        raise AppError("invalid_request", 422)
    with _capacity_lock:
        held = sum(_reservations.values()) - _reservations.get(item_id, 0)
        if shutil.disk_usage(_root()).free < held + amount:
            raise AppError("disk_space_low", 507)
        _reservations[item_id] = amount


def release_reservation(item_id: str) -> None:
    with _capacity_lock:
        _reservations.pop(item_id, None)


def upload_lock(item_id: str) -> threading.RLock:
    item_id = valid_id(item_id)
    with _capacity_lock:
        return _upload_locks.setdefault(item_id, threading.RLock())


def write_reserved(item_id: str, fh, data: bytes) -> None:
    with _capacity_lock:
        remaining = _reservations.get(item_id)
        if remaining is None or len(data) > remaining:
            raise AppError("upload_session_invalid", 409)
        if shutil.disk_usage(_root()).free < len(data):
            raise AppError("disk_space_low", 507)
        fh.write(data)
        _reservations[item_id] = remaining - len(data)


def protect(*item_ids: str) -> None:
    with _capacity_lock:
        _protected_ids.update(valid_id(value) for value in item_ids if value)


def unprotect(*item_ids: str) -> None:
    with _capacity_lock:
        _protected_ids.difference_update(item_ids)


def write_limited(fh, data: bytes) -> None:
    """Write a chunk when physical disk space is available; there is no app-level size quota."""
    with _capacity_lock:
        held = sum(_reservations.values())
        if shutil.disk_usage(_root()).free < held + len(data):
            raise AppError("disk_space_low", 507)
        fh.write(data)


def copy_limited(src: Path, dest: Path) -> None:
    with open(src, "rb") as source, open(dest, "wb") as target:
        while chunk := source.read(1024 * 1024):
            write_limited(target, chunk)


def cleanup_expired(ttl_minutes: int | None = None) -> int:
    ttl = (ttl_minutes if ttl_minutes is not None else get_settings().file_ttl_minutes) * 60
    now, removed = time.time(), 0
    with _capacity_lock:
        for child in _root().iterdir():
            try:
                if child.name in _protected_ids:
                    continue
                if child.is_dir() and now - child.stat().st_mtime > ttl:
                    shutil.rmtree(child, ignore_errors=True)
                    _reservations.pop(child.name, None)
                    removed += 1
            except OSError:
                continue
    return removed


def start_cleanup_thread(stop: threading.Event) -> threading.Thread:
    def loop():
        while not stop.wait(get_settings().cleanup_interval_s):
            cleanup_expired()

    thread = threading.Thread(target=loop, name="filemaster-cleanup", daemon=True)
    thread.start()
    return thread
