"""Large-file architecture: no artificial size caps, resumable uploads, streaming
compression, and meaningful errors when real resources run out (spec: large files).

The declared-size test proves a 20 GB upload is accepted at the application level.
The sandbox itself only has ~8 GB of free disk, which is exactly the kind of
infrastructure limit the specification asks us to surface honestly (507) instead of
hiding behind an arbitrary cap.
"""
import io
import json
import zipfile

import pytest

from tests.conftest import run, upload, wait_job


def download_job(client, job):
    assert job["state"] == "done", job
    response = client.get(f"/api/jobs/{job['id']}/download")
    assert response.status_code == 200
    return response.content

LINE = "Ligne de test volumineux avec accents éà pour le grand fichier.\n"
GIB = 1024 ** 3


def write_big_text(path, total, line=LINE):
    """Build a large text file on disk with constant memory."""
    block = (line.encode() * 20000)
    with open(path, "wb") as fh:
        written = 0
        while written < total:
            take = min(len(block), total - written)
            fh.write(block[:take])
            written += take
    return path


def upload_in_chunks(client, path, chunk_size=8 * 1024 * 1024):
    """Resumable upload of a real file through the session API."""
    size = path.stat().st_size
    r = client.post("/api/upload-sessions", json={"filename": path.name, "size": size})
    assert r.status_code == 200, r.text
    session = r.json()
    offset = session["offset"]
    with open(path, "rb") as fh:
        fh.seek(offset)
        while offset < size:
            chunk = fh.read(chunk_size)
            end = offset + len(chunk) - 1
            r = client.put(f"/api/upload-sessions/{session['upload_id']}",
                           headers={"Content-Range": f"bytes {offset}-{end}/{size}",
                                    "Content-Type": "application/octet-stream"},
                           content=chunk)
            assert r.status_code == 200, r.text
            body = r.json()
            if body.get("complete"):
                return body["file"]
            offset = body["offset"]
            if body.get("complete"):
                return body["file"]
    raise AssertionError("upload session never completed")


def patch_free_disk(monkeypatch, free_bytes):
    import shutil
    real = shutil.disk_usage

    def fake(path):
        return real(path)._replace(free=free_bytes)

    monkeypatch.setattr("app.utils.storage.shutil.disk_usage", fake)


# ---------------------------------------------------------------- no app-level caps
def test_formats_report_no_upload_cap(client):
    body = client.get("/api/formats").json()
    assert body["max_upload_mb"] is None  # no arbitrary application limit


def test_upload_session_20gb_declared_is_accepted(client, monkeypatch, tmp_path):
    """A 20 GB upload must be accepted by the application when disk can hold it.

    The sandbox disk is mocked here to prove there is no hidden software cap; the
    real-disk rejection is covered by the next test.
    """
    patch_free_disk(monkeypatch, 25 * GIB)
    size = 20 * GIB
    r = client.post("/api/upload-sessions", json={"filename": "huge.bin", "size": size})
    assert r.status_code == 200, r.text
    session = r.json()
    assert session["offset"] == 0
    # one real 1 MiB chunk flows through the same validated pipeline
    chunk = b"x" * (1024 * 1024)
    r = client.put(f"/api/upload-sessions/{session['upload_id']}",
                   headers={"Content-Range": f"bytes 0-{len(chunk) - 1}/{size}",
                            "Content-Type": "application/octet-stream"},
                   content=chunk)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["complete"] is False and body["offset"] == len(chunk)
    # resuming from the reported offset is accepted (same session)
    r = client.post("/api/upload-sessions", json={"filename": "huge.bin", "size": size,
                                                  "upload_id": session["upload_id"]})
    assert r.status_code == 200 and r.json()["offset"] == len(chunk)
    # the reservation is released and the temp file cleaned up
    from app.utils import storage
    storage.delete(session["upload_id"], force=True)


def test_upload_session_20gb_rejected_only_by_real_disk(client):
    """With the real ~8 GB sandbox disk, a 20 GB upload fails with a truthful error
    (infrastructure limit, not an artificial cap)."""
    size = 20 * GIB
    r = client.post("/api/upload-sessions", json={"filename": "huge.bin", "size": size})
    assert r.status_code == 507
    assert r.json()["error"]["code"] == "disk_space_low"


def test_upload_streams_and_reports_disk_exhaustion(client, monkeypatch):
    patch_free_disk(monkeypatch, 0)
    data = b"contenu\n" * 1000
    r = client.post("/api/upload", files={"file": ("note.txt", data, "application/octet-stream")})
    assert r.status_code == 507
    assert r.json()["error"]["code"] == "disk_space_low"


def test_resumable_upload_recovers_from_interruption(client, tmp_path):
    """An interrupted upload resumes exactly where it stopped; the file is then complete."""
    data = (LINE * 1500).encode()  # ~90 KB
    size = len(data)
    r = client.post("/api/upload-sessions", json={"filename": "reprise.txt", "size": size})
    session = r.json()
    first = data[:50000]
    r = client.put(f"/api/upload-sessions/{session['upload_id']}",
                   headers={"Content-Range": f"bytes 0-{len(first) - 1}/{size}",
                            "Content-Type": "application/octet-stream"}, content=first)
    assert r.status_code == 200 and r.json()["offset"] == len(first)
    # client reconnects and asks the server where to continue
    r = client.post("/api/upload-sessions", json={"filename": "reprise.txt", "size": size,
                                                  "upload_id": session["upload_id"]})
    assert r.status_code == 200
    offset = r.json()["offset"]
    assert offset == len(first)
    r = client.put(f"/api/upload-sessions/{session['upload_id']}",
                   headers={"Content-Range": f"bytes {offset}-{size - 1}/{size}",
                            "Content-Type": "application/octet-stream"}, content=data[offset:])
    assert r.status_code == 200
    body = r.json()
    assert body["complete"] is True
    meta = body["file"]
    assert meta["size"] == size
    # the assembled file is byte-identical
    job = run(client, "organize", {"action": "zip", "file_ids": [meta["id"]]})
    archive = zipfile.ZipFile(io.BytesIO(download_job(client, job)))
    assert archive.read("reprise.txt") == data
    client.delete(f"/api/files/{meta['id']}")


# ---------------------------------------------------------------- real large transfers
def test_one_gib_roundtrip_compress_and_split(client, tmp_path):
    """1 GiB end-to-end: chunked upload, streaming ZIP compression and streamed
    splitting, all with bounded memory. This is the largest practical size for this
    sandbox (8 GB disk); the 20 GB ceiling is proven at session level above."""
    total = GIB
    source = write_big_text(tmp_path / "un-giga.txt", total)
    assert source.stat().st_size == total
    meta = upload_in_chunks(client, source)
    assert meta["size"] == total
    assert meta["format"] == "txt"

    # streaming compression: the source is never loaded fully into RAM
    job = run(client, "compress", {"file_id": meta["id"], "output_format": "zip", "level": "medium"},
              timeout=300)
    assert job["state"] == "done", job
    assert job["result"]["original_size"] == total
    assert job["result"]["size"] < total // 10  # repetitive text: massive real saving
    archive = zipfile.ZipFile(io.BytesIO(download_job(client, job)))
    assert archive.namelist() == ["un-giga.txt"]
    with archive.open("un-giga.txt") as entry:
        assert entry.read(len(LINE.encode()) * 3).decode() == LINE * 3

    # streamed splitting into 256 MiB parts (line-aligned): parts are cut at line
    # boundaries *within* the limit, so remainders accumulate into a 5th part
    job = run(client, "organize", {"action": "text_split", "file_ids": [meta["id"]],
                                   "split_method": "size", "split_size": 256 * 1024 * 1024}, timeout=300)
    assert job["state"] == "done", job
    parts_count = job["result"]["details"]["files"]
    assert 4 <= parts_count <= 6
    names = [f"un-giga-parts/un-giga-part{i:02d}.txt" for i in range(1, parts_count + 1)]
    split_zip = zipfile.ZipFile(io.BytesIO(download_job(client, job)))
    assert split_zip.namelist() == names
    sizes = [split_zip.getinfo(n).file_size for n in names]
    assert sum(sizes) == total
    assert all(s <= 256 * 1024 * 1024 + len(LINE) for s in sizes)
    with split_zip.open(names[0]) as entry:
        assert entry.read(len(LINE.encode()) * 2).decode() == LINE * 2

    # the original file is preserved untouched until the user deletes it
    info = client.get(f"/api/files/{meta['id']}")
    assert info.status_code == 200 and info.json()["size"] == total
    assert client.delete(f"/api/files/{meta['id']}").status_code == 204


def test_merge_two_large_text_files_streamed(client, tmp_path):
    """Merging large plain-text files streams through the source files."""
    each = 200 * 1024 * 1024
    a = write_big_text(tmp_path / "a.txt", each, LINE)
    b = write_big_text(tmp_path / "b.txt", each, "Deuxième source avec du contenu différent.\n")
    meta_a = upload_in_chunks(client, a)
    meta_b = upload_in_chunks(client, b)
    job = run(client, "organize", {"action": "text_merge", "file_ids": [meta_a["id"], meta_b["id"]],
                                   "merge_format": "txt", "text_separator": "blank"}, timeout=300)
    assert job["state"] == "done", job
    result = job["result"]
    assert result["format"] == "txt"
    # merged file = source a + trailing newline + glue + source b + trailing newline;
    # verify through spot checks instead of holding the content in RAM twice
    merged = download_job(client, job)
    assert abs(len(merged) - 2 * each) <= 8
    head = merged[:200].decode()
    tail = merged[-200:].decode()
    assert head.startswith("Ligne de test volumineux")
    assert "Deuxième source" in tail
    client.delete(f"/api/files/{meta_a['id']}")
    client.delete(f"/api/files/{meta_b['id']}")