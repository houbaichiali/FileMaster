import io
import zipfile

import pymupdf

from tests.conftest import run, upload


def make_pdf(path, pages):
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(path)
    doc.close()
    return path


def uploaded_pdf(client, tmp_path, name, pages):
    path = make_pdf(tmp_path / name, pages)
    response = upload(client, path)
    assert response.status_code == 200, response.text
    return response.json()


def download_job(client, job):
    assert job["state"] == "done", job
    response = client.get(f"/api/jobs/{job['id']}/download")
    assert response.status_code == 200
    return response.content


def start(client, payload):
    response = client.post("/api/organize", json=payload)
    assert response.status_code == 202, response.text
    from tests.conftest import wait_job
    return wait_job(client, response.json()["job_id"])


def test_merge_keeps_pdf_order_and_all_pages(client, tmp_path):
    a = uploaded_pdf(client, tmp_path, "first.pdf", ["Alpha", "Beta"])
    b = uploaded_pdf(client, tmp_path, "second.pdf", ["Gamma"])
    job = start(client, {"action": "merge", "file_ids": [a["id"], b["id"]]})
    data = download_job(client, job)
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        assert len(doc) == 3
        assert [page.get_text().strip() for page in doc] == ["Alpha", "Beta", "Gamma"]


def test_extract_preserves_requested_page_order(client, tmp_path):
    source = uploaded_pdf(client, tmp_path, "source.pdf", ["One", "Two", "Three"])
    job = start(client, {"action": "extract", "file_ids": [source["id"]], "pages": [3, 1]})
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        assert len(doc) == 2
        assert [page.get_text().strip() for page in doc] == ["Three", "One"]


def test_split_zip_contains_valid_pdf_parts(client, tmp_path):
    source = uploaded_pdf(client, tmp_path, "source.pdf", ["One", "Two", "Three"])
    job = start(client, {"action": "split", "file_ids": [source["id"]], "pages_per_file": 2})
    data = download_job(client, job)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        assert len(names) == 2
        with pymupdf.open(stream=archive.read(names[0]), filetype="pdf") as first:
            assert len(first) == 2 and "One" in first[0].get_text()
        with pymupdf.open(stream=archive.read(names[1]), filetype="pdf") as second:
            assert len(second) == 1 and "Three" in second[0].get_text()


def test_zip_keeps_files_as_safe_distinct_entries(client, tmp_path):
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("alpha", encoding="utf-8")
    second.write_text("beta", encoding="utf-8")
    a, b = upload(client, first).json(), upload(client, second).json()
    job = start(client, {"action": "zip", "file_ids": [a["id"], b["id"]]})
    with zipfile.ZipFile(io.BytesIO(download_job(client, job))) as archive:
        assert archive.namelist() == ["a.txt", "b.txt"]
        assert [archive.read(name) for name in archive.namelist()] == [b"alpha", b"beta"]


def test_invalid_page_numbers_and_duplicate_ids_are_rejected(client, tmp_path):
    source = uploaded_pdf(client, tmp_path, "source.pdf", ["Only page"])
    response = client.post("/api/organize", json={"action": "extract", "file_ids": [source["id"]], "pages": [2]})
    assert response.status_code == 202
    from tests.conftest import wait_job
    result = wait_job(client, response.json()["job_id"])
    assert result["state"] == "error" and result["error"]["code"] == "invalid_page_selection"
    duplicate = client.post("/api/organize", json={"action": "zip", "file_ids": [source["id"], source["id"]]})
    assert duplicate.status_code == 422
