"""Images merged into one PDF (organize page): pages, formats, orientation, margins, quality."""
import pymupdf
import pytest
from PIL import Image

from tests.conftest import upload, wait_job


def make_image(path, size, color, pil_format):
    Image.new("RGB", size, color).save(path, format=pil_format)
    return path


def upload_image(client, tmp_path, name, size, color, pil_format):
    path = make_image(tmp_path / f"{name}.{'jpg' if pil_format == 'JPEG' else 'png'}", size, color, pil_format)
    response = upload(client, path)
    assert response.status_code == 200, response.text
    return response.json()


def start(client, payload):
    response = client.post("/api/organize", json=payload)
    assert response.status_code == 202, response.text
    return wait_job(client, response.json()["job_id"])


def download_job(client, job):
    assert job["state"] == "done", job
    response = client.get(f"/api/jobs/{job['id']}/download")
    assert response.status_code == 200
    return response.content


def test_one_page_per_image_in_selection_order(client, tmp_path):
    first = upload_image(client, tmp_path, "first", (320, 240), (200, 30, 30), "PNG")
    second = upload_image(client, tmp_path, "second", (240, 320), (30, 200, 30), "JPEG")
    job = start(client, {"action": "image_merge", "file_ids": [first["id"], second["id"]]})
    assert job["state"] == "done", job
    result = job["result"]
    assert result["format"] == "pdf" and result["filename"] == "images-merged.pdf"
    assert result["kind"] == "document" and result["previewable"] is True
    assert result["details"]["pages"] == 2
    assert [entry["filename"] for entry in result["details"]["images"]] == \
        [first["original_name"], second["original_name"]]
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        assert len(doc) == 2
        # auto page size = the image pixels at 72 dpi, margins included (none here)
        assert (doc[0].rect.width, doc[0].rect.height) == (320, 240)
        assert (doc[1].rect.width, doc[1].rect.height) == (240, 320)


def test_fixed_format_with_forced_portrait_orientation(client, tmp_path):
    landscape = upload_image(client, tmp_path, "wide", (400, 200), (10, 10, 200), "PNG")
    portrait = upload_image(client, tmp_path, "tall", (200, 400), (200, 10, 10), "PNG")
    job = start(client, {"action": "image_merge", "file_ids": [landscape["id"], portrait["id"]],
                         "image_page_size": "a4", "image_orientation": "portrait"})
    assert job["state"] == "done", job
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        assert len(doc) == 2
        for page in doc:
            assert page.rect.width == pytest.approx(595.28, abs=0.5)
            assert page.rect.height == pytest.approx(841.89, abs=0.5)
    assert job["result"]["details"]["page_size"] == "a4"


def test_auto_orientation_turns_the_page_with_the_image(client, tmp_path):
    wide = upload_image(client, tmp_path, "wide", (400, 200), (10, 10, 200), "PNG")
    job = start(client, {"action": "image_merge", "file_ids": [wide["id"]], "image_page_size": "letter"})
    assert job["state"] == "done", job
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        # a landscape image on Letter gets a landscape page (792 x 612)
        assert doc[0].rect.width == pytest.approx(792, abs=0.5)
        assert doc[0].rect.height == pytest.approx(612, abs=0.5)


def test_margins_pad_auto_pages_without_distortion(client, tmp_path):
    img = upload_image(client, tmp_path, "note", (100, 80), (255, 255, 0), "PNG")
    job = start(client, {"action": "image_merge", "file_ids": [img["id"]], "image_margin": "medium"})
    assert job["state"] == "done", job
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        # auto page = image + 2 x 48 pt margin, image kept at 1:1
        assert doc[0].rect.width == pytest.approx(196, abs=0.5)
        assert doc[0].rect.height == pytest.approx(176, abs=0.5)
        placed = doc[0].get_image_rects(doc[0].get_images(full=True)[0][0])[0]
        assert placed.width == pytest.approx(100, abs=0.5)
        assert placed.height == pytest.approx(80, abs=0.5)


def test_fixed_format_scales_the_image_inside_the_margins(client, tmp_path):
    img = upload_image(client, tmp_path, "big", (1200, 600), (10, 120, 250), "PNG")
    job = start(client, {"action": "image_merge", "file_ids": [img["id"]],
                         "image_page_size": "a4", "image_orientation": "landscape", "image_margin": "small"})
    assert job["state"] == "done", job
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        page = doc[0]
        assert page.rect.width == pytest.approx(841.89, abs=0.5)
        assert page.rect.height == pytest.approx(595.28, abs=0.5)
        placed = page.get_image_rects(page.get_images(full=True)[0][0])[0]
        # 841.89 - 48 = 793.89 pt of printable width: the 1200 px image is scaled down
        assert placed.width == pytest.approx(793.89, abs=1)
        assert placed.height == pytest.approx(396.95, abs=1)


def test_quality_below_100_reencodes_and_warns(client, tmp_path):
    lossless = upload_image(client, tmp_path, "photo", (600, 400), (120, 40, 200), "PNG")
    reencoded = start(client, {"action": "image_merge", "file_ids": [lossless["id"]], "image_quality": 40})
    assert reencoded["state"] == "done", reencoded
    assert "images_reencoded" in reencoded["result"]["warnings"]
    lossless_run = start(client, {"action": "image_merge", "file_ids": [lossless["id"]], "image_quality": 100})
    assert lossless_run["result"]["warnings"] == []  # quality 100 embeds everything untouched


def test_jpeg_sources_are_embedded_untouched(client, tmp_path):
    photo = upload_image(client, tmp_path, "photo", (300, 200), (90, 140, 30), "JPEG")
    original = (tmp_path / "photo.jpg").read_bytes()
    job = start(client, {"action": "image_merge", "file_ids": [photo["id"]], "image_quality": 40})
    assert job["state"] == "done", job
    assert job["result"]["warnings"] == []  # JPEG is never re-encoded, whatever the quality
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        info = doc.extract_image(doc[0].get_images(full=True)[0][0])
        assert info["image"] == original


def test_alpha_png_is_flattened_on_white(client, tmp_path):
    path = tmp_path / "alpha.png"
    Image.new("RGBA", (120, 90), (30, 144, 255, 90)).save(path, format="PNG")
    meta = upload(client, path).json()
    job = start(client, {"action": "image_merge", "file_ids": [meta["id"]], "image_quality": 80})
    assert job["state"] == "done", job
    assert "images_reencoded" in job["result"]["warnings"]
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as doc:
        assert doc.extract_image(doc[0].get_images(full=True)[0][0])["ext"] == "jpeg"


def test_non_image_files_are_rejected(client, tmp_path):
    text = tmp_path / "note.txt"
    text.write_text("hello", encoding="utf-8")
    note = upload(client, text).json()
    response = client.post("/api/organize", json={"action": "image_merge", "file_ids": [note["id"]]})
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "organize_images_required"


def test_image_options_are_rejected_for_other_actions(client, tmp_path):
    text = tmp_path / "note.txt"
    text.write_text("hello", encoding="utf-8")
    note = upload(client, text).json()
    response = client.post("/api/organize", json={"action": "zip", "file_ids": [note["id"]], "image_margin": "large"})
    assert response.status_code == 422  # schema validation: options reserved for image merging
