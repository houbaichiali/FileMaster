"""Conversion -> Compression hand-over: the converted file moves to the compression tool without any re-upload."""
import hashlib
import os
import time

import pytest

from app.utils import storage
from .conftest import run, upload
from .test_compress_edit_trim import dl


def converted(client, path, target):
    up = upload(client, path).json()
    job = run(client, "convert", {"file_id": up["id"], "target": target})
    assert job["state"] == "done", job
    return up, job


def test_adopt_registers_the_converted_file_as_source(client, samples, tmp_work):
    up, job = converted(client, samples / "photo.png", "jpg")
    output = dl(client, job)
    r = client.post(f"/api/jobs/{job['id']}/adopt")
    assert r.status_code == 200, r.text
    meta = r.json()
    assert meta["id"] != up["id"] and meta["format"] == "jpg" and meta["kind"] == "image" and meta["compressible"] is True
    assert meta["original_name"] == "photo.jpg" and meta["size"] == len(output) and meta["info"]["width"] == 640
    # the actual file data is there (not just a name) and is byte-identical to the conversion result
    src = client.get(f"/api/files/{meta['id']}/preview")
    assert src.status_code == 200 and src.content == output and src.headers["content-type"] == "image/jpeg"
    assert client.get(f"/api/files/{meta['id']}").json() == meta                       # state can be restored later by id
    # no copy of the bytes: a hard link where the filesystem allows it (instant, even for huge files)
    a = tmp_work / job["id"] / "output.jpg"
    b = tmp_work / meta["id"] / "source.jpg"
    assert a.exists() and b.exists() and (os.path.samefile(a, b) or a.read_bytes() == b.read_bytes())


def test_adopt_is_idempotent_and_validated(client, samples):
    _, job = converted(client, samples / "photo.png", "webp")
    first = client.post(f"/api/jobs/{job['id']}/adopt").json()
    assert client.post(f"/api/jobs/{job['id']}/adopt").json()["id"] == first["id"]   # double click -> same file
    assert client.post("/api/jobs/" + "0" * 32 + "/adopt").status_code == 404
    assert client.post("/api/jobs/not-an-id/adopt").status_code == 404
    # a multi-sheet workbook converted to CSV is a ZIP: it cannot be adopted (and is flagged as not compressible)
    from .spreadsheet_fixtures import build_xlsx
    up = upload(client, build_xlsx(samples / "multi.xlsx")).json()
    zipjob = run(client, "convert", {"file_id": up["id"], "target": "csv"})
    assert zipjob["result"]["format"] == "zip" and zipjob["result"]["compressible"] is False
    assert client.post(f"/api/jobs/{zipjob['id']}/adopt").status_code == 415


def test_compression_runs_on_the_adopted_file_only_when_asked(client, samples):
    up, job = converted(client, samples / "photo.png", "jpg")
    meta = client.post(f"/api/jobs/{job['id']}/adopt").json()
    before = hashlib.sha256(client.get(f"/api/files/{meta['id']}/preview").content).hexdigest()
    comp = run(client, "compress", {"file_id": meta["id"], "level": "high"})            # user chooses the settings and starts it
    assert comp["state"] == "done" and comp["result"]["size"] < meta["size"]
    assert comp["result"]["original_size"] == meta["size"] and comp["result"]["filename"] == "photo_compressed.jpg"
    assert len(dl(client, comp)) == comp["result"]["size"]
    after = hashlib.sha256(client.get(f"/api/files/{meta['id']}/preview").content).hexdigest()
    assert before == after                                                              # never overwritten by the compression
    again = run(client, "compress", {"file_id": meta["id"], "level": "maximum"})        # still available for another try
    assert again["state"] == "done" and again["result"]["size"] <= comp["result"]["size"]


@pytest.mark.parametrize("path,target,compressible", [("note.txt", "docx", False), ("report.docx", "txt", False), ("tone.wav", "mp3", True), ("clip.mp4", "webm", True), ("doc.pdf", "txt", False)])
def test_result_says_whether_it_can_be_compressed(client, samples, path, target, compressible):
    _, job = converted(client, samples / path, target)
    assert job["result"]["compressible"] is compressible
    if compressible:
        meta = client.post(f"/api/jobs/{job['id']}/adopt").json()
        assert meta["compressible"] is True and meta["format"] == target


def test_adopted_file_outlives_the_job_and_is_not_swept_while_in_use(client, samples, tmp_work):
    import shutil
    up, job = converted(client, samples / "photo.png", "jpg")
    meta = client.post(f"/api/jobs/{job['id']}/adopt").json()
    shutil.rmtree(tmp_work / job["id"])                                                 # the job's own folder expires...
    assert client.get(f"/api/files/{meta['id']}/preview").status_code == 200           # ...the adopted file does not depend on it
    # sliding expiration: an old folder that is still being used is touched and survives the sweep
    old = time.time() - 7200
    os.utime(tmp_work / meta["id"], (old, old))
    assert client.get(f"/api/files/{meta['id']}").status_code == 200                    # use refreshes the timestamp
    storage.cleanup_expired(60)
    assert (tmp_work / meta["id"]).exists()
    os.utime(tmp_work / meta["id"], (old, old))                                         # truly idle -> removed
    storage.cleanup_expired(60)
    assert not (tmp_work / meta["id"]).exists()
    assert client.get(f"/api/files/{meta['id']}").status_code == 404


def test_download_still_works_directly_and_does_not_force_compression(client, samples):
    _, job = converted(client, samples / "photo.png", "webp")
    r = client.get(f"/api/jobs/{job['id']}/download")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and r.content[:4] == b"RIFF"
    assert job["result"]["details"].get("already_optimal") is None                      # nothing compressed implicitly
