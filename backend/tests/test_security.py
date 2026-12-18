import pytest
from app.core.errors import AppError
from app.core.security import detect_format, sanitize_filename, valid_id
from .conftest import upload


def test_sanitize_filename_removes_paths_and_control_chars():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("..\\..\\windows\\evil.png") == "evil.png"
    assert sanitize_filename("we\x00ird\nname.jpg") == "weirdname.jpg"
    assert sanitize_filename("") == "file"
    assert sanitize_filename("a" * 500 + ".png").endswith(".png") and len(sanitize_filename("a" * 500 + ".png")) < 120
    assert "<" not in sanitize_filename("<script>.png")


@pytest.mark.parametrize("bad", ["../x", "abc", "G" * 32, "0" * 31, "0" * 32 + "/..", ""])
def test_ids_are_validated(bad):
    with pytest.raises(AppError):
        valid_id(bad)


def test_real_format_comes_from_content(tmp_path, samples):
    fake = tmp_path / "x.jpg"
    fake.write_bytes((samples / "photo.png").read_bytes())
    with pytest.raises(AppError) as e:
        detect_format(fake, "x.jpg")
    assert e.value.code == "extension_mismatch"
    exe = tmp_path / "evil.png"
    exe.write_bytes(b"MZ\x90\x00" + b"\x00" * 100)
    with pytest.raises(AppError) as e:
        detect_format(exe, "evil.png")
    assert e.value.code == "unsupported_type"


def test_upload_rejects_unsupported_and_mismatched(client, samples):
    assert upload(client, None, "evil.png", b"MZ\x90\x00" + b"A" * 200).status_code == 415
    assert upload(client, samples / "photo.png", "renamed.jpg").json()["error"]["code"] == "extension_mismatch"
    assert upload(client, None, "empty.txt", b"").json()["error"]["code"] == "empty_file"
    assert upload(client, None, "bin.txt", b"abc\x00def").status_code == 415
    assert upload(client, None, "noext", b"hello").status_code == 415


def test_upload_has_no_application_size_cap(client):
    big = b"FileMaster upload without a configured size cap\n" * 450_000
    assert len(big) > 20 * 1024 * 1024
    r = upload(client, None, "big.txt", big)
    assert r.status_code == 200
    assert client.get("/api/formats").json()["max_upload_mb"] is None


def test_organize_request_caps_file_count_at_50(client):
    response = client.post("/api/organize", json={"action": "zip", "file_ids": [f"{i:032x}" for i in range(51)]})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_upload_name_is_sanitised_and_no_path_leak(client, samples):
    r = upload(client, samples / "photo.png", "../../../tmp/photo.png")
    assert r.status_code == 200
    body = r.json()
    assert body["original_name"] == "photo.png"
    assert "/" not in str(body) .replace("image/", "")  # no filesystem paths in response


def test_unknown_ids_and_traversal(client):
    assert client.get("/api/jobs/..%2F..%2Fetc").status_code in (404, 422)
    assert client.get("/api/files/" + "0" * 32 + "/preview").status_code == 404
    assert client.get("/api/jobs/" + "0" * 32).status_code == 404
    assert client.post("/api/convert", json={"file_id": "../../x", "target": "png"}).status_code in (404, 422)


def test_invalid_request_body(client):
    r = client.post("/api/trim", json={"file_id": "0" * 32, "start": -1, "end": 5})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"
    r = client.post("/api/compress", json={"file_id": "0" * 32, "level": "extreme"})
    assert r.status_code == 422


def test_security_headers(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.json()["ffmpeg"] is True


def test_resumable_upload_requires_contiguous_ranges_and_reassembles(client):
    start = client.post("/api/upload-sessions", json={"filename": "hello.txt", "size": 11})
    assert start.status_code == 200
    upload_id = start.json()["upload_id"]
    bad = client.put(f"/api/upload-sessions/{upload_id}", headers={"Content-Range": "bytes 1-4/11"}, content=b"ello")
    assert bad.status_code == 422
    first = client.put(f"/api/upload-sessions/{upload_id}", headers={"Content-Range": "bytes 0-4/11"}, content=b"hello")
    assert first.status_code == 200 and first.json() == {"complete": False, "offset": 5}
    resumed = client.post("/api/upload-sessions", json={"filename": "hello.txt", "size": 11, "upload_id": upload_id})
    assert resumed.status_code == 200 and resumed.json()["offset"] == 5
    final = client.put(f"/api/upload-sessions/{upload_id}", headers={"Content-Range": "bytes 5-10/11"}, content=b" world")
    assert final.status_code == 200 and final.json()["complete"] is True
    meta = final.json()["file"]
    from app.utils import storage
    assert storage.source_path(meta).read_bytes() == b"hello world"


def test_active_files_cannot_be_deleted_while_protected(client):
    from app.utils import storage
    file_id = "a" * 32
    storage.dir_for(file_id, create=True)
    storage.protect(file_id)
    try:
        assert client.delete(f"/api/files/{file_id}").status_code == 409
    finally:
        storage.unprotect(file_id)
    assert client.delete(f"/api/files/{file_id}").status_code == 204


def test_large_upload_chunks_reassemble_without_corruption(client):
    import hashlib
    from app.utils import storage
    data = b"FileMaster-large-upload-check-" * (600_000)  # 18 MB, above the regular upload path threshold.
    response = client.post("/api/upload-sessions", json={"filename": "large.txt", "size": len(data)})
    assert response.status_code == 200, response.text
    upload_id = response.json()["upload_id"]
    chunk_size = response.json()["chunk_size"]
    offset = 0
    meta = None
    while offset < len(data):
        chunk = data[offset:offset + chunk_size]
        end = offset + len(chunk) - 1
        response = client.put(f"/api/upload-sessions/{upload_id}",
                              headers={"Content-Range": f"bytes {offset}-{end}/{len(data)}"}, content=chunk)
        assert response.status_code == 200, response.text
        offset += len(chunk)
        if response.json()["complete"]:
            meta = response.json()["file"]
    assert meta is not None and meta["size"] == len(data)
    assert hashlib.sha256(storage.source_path(meta).read_bytes()).digest() == hashlib.sha256(data).digest()


def test_chunk_upload_cors_preflight_allows_range_header(client):
    response = client.options("/api/upload-sessions/" + "a" * 32, headers={
        "Origin": "http://localhost:5173",
        "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "content-type,content-range",
    })
    assert response.status_code == 200
    assert "PUT" in response.headers["access-control-allow-methods"]
    assert "content-range" in response.headers["access-control-allow-headers"].lower()
