"""Text file management: registration of text formats, merging, splitting (spec: text files)."""
import io
import json
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import docx
import pytest

from tests.conftest import run, upload


def download_job(client, job):
    assert job["state"] == "done", job
    response = client.get(f"/api/jobs/{job['id']}/download")
    assert response.status_code == 200
    return response.content

MD_TEXT = """# Premier titre

Paragraphe avec **gras** et *italique* et un [lien](https://example.com).

## Sous-titre

- point un
- point deux

```python
print("code bloc")
```

# Deuxième titre

Texte final du document markdown.
"""

HTML_TEXT = """<!DOCTYPE html>
<html>
<head><title>Page HTML</title></head>
<body>
<h1>Titre HTML un</h1>
<p>Paragraphe HTML avec <b>gras</b> et <a href="https://example.com">lien</a>.</p>
<h1>Titre HTML deux</h1>
<table><tr><td>H1</td><td>H2</td></tr></table>
<h2>Sous-section</h2>
<p>Fin HTML.</p>
</body>
</html>
"""

XML_TEXT = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<catalogue xmlns="urn:exemple:catalogue">\n' +
            "".join(f'  <livre id="{i}"><titre>Livre {i}</titre></livre>\n' for i in range(1, 11)) +
            '</catalogue>\n')


def up_bytes(client, data, name):
    r = upload(client, None, name, data)
    assert r.status_code == 200, r.text
    return r.json()


def png_bytes() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), (30, 144, 255)).save(buf, format="PNG")
    return buf.getvalue()


def docx_bytes(image: bytes | None = None) -> bytes:
    d = docx.Document()
    d.add_heading("Rapport DOCX", 1)
    d.add_paragraph("Premier paragraphe du rapport.")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "A1"
    table.cell(0, 1).text = "B1"
    d.add_heading("Section deux", 2)
    d.add_paragraph("Deuxième partie du contenu.")
    if image:
        d.add_picture(io.BytesIO(image))
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def odt_bytes(tmp_path: Path) -> bytes:
    from odf.opendocument import OpenDocumentText
    from odf.text import H, P
    document = OpenDocumentText()
    document.text.addElement(H(outlinelevel=1, text="Titre ODT"))
    document.text.addElement(P(text="Contenu ODT accentué éà"))
    document.text.addElement(H(outlinelevel=2, text="Sous-titre ODT"))
    document.text.addElement(P(text="Suite du contenu."))
    document.text.addElement(H(outlinelevel=1, text="Titre ODT deux"))
    document.text.addElement(P(text="Deuxième section."))
    path = tmp_path / "doc.odt"
    document.save(str(path))
    return path.read_bytes()


def doc_bytes(tmp_path: Path) -> bytes:
    import subprocess
    src = tmp_path / "source.docx"
    src.write_bytes(docx_bytes())
    out = tmp_path / "converted"
    out.mkdir()
    subprocess.run(["soffice", "--headless", "--convert-to", "doc", "--outdir", str(out), str(src)],
                   capture_output=True, timeout=120, check=True)
    return (out / "source.doc").read_bytes()


def rtf_bytes() -> bytes:
    return (b"{\\rtf1\\ansi{\\fonttbl{\\f0 Times New Roman;}}\n"
            b"\\f0\\fs24{\\b Titre RTF}\\par\n"
            b"Ligne RTF avec caf\\'e9 et \\u233?accent.\\par\n"
            b"\\trowd\\cellx1000\\cellx2000\n"
            b"C1\\cell C2\\cell\\row\n"
            b"\\pard\\par Fin RTF.\\par\n}")


def organize(client, payload):
    return run(client, "organize", payload)


def unzip_parts(client, job):
    archive = zipfile.ZipFile(io.BytesIO(download_job(client, job)))
    return archive, {name: archive.read(name) for name in archive.namelist()}


# ---------------------------------------------------------------- registration
@pytest.mark.parametrize("name,data,fmt", [
    ("notes.md", MD_TEXT.encode(), "md"),
    ("page.html", HTML_TEXT.encode(), "html"),
    ("data.xml", XML_TEXT.encode(), "xml"),
    ("data.json", json.dumps({"items": [1, 2, 3]}, ensure_ascii=False).encode(), "json"),
    ("doc.rtf", rtf_bytes(), "rtf"),
    ("list.csv", "nom,age\nAlice,30\nBob,25\n".encode(), "csv"),
])
def test_register_text_formats(client, name, data, fmt):
    meta = up_bytes(client, data, name)
    assert meta["format"] == fmt
    assert meta["kind"] == "document" or meta["kind"] == "spreadsheet"
    if fmt == "csv":
        assert meta["kind"] == "spreadsheet"  # CSV keeps its dedicated spreadsheet workflow


def test_register_htm_and_log_aliases(client):
    assert up_bytes(client, HTML_TEXT.encode(), "page.htm")["format"] == "html"
    assert up_bytes(client, b"2026-12-19 INFO demarrage\n", "app.log")["format"] == "txt"


def test_register_odt_and_doc(client, tmp_path):
    meta = up_bytes(client, odt_bytes(tmp_path), "doc.odt")
    assert meta["format"] == "odt"
    doc_data = doc_bytes(tmp_path)
    meta = up_bytes(client, doc_data, "old.doc")
    assert meta["format"] == "doc"


def test_invalid_json_and_xml_rejected(client):
    r = upload(client, None, "broken.json", b"not json at all{")
    assert r.status_code == 422 and r.json()["error"]["code"] == "json_invalid"
    r = upload(client, None, "broken.xml", b"<root><unclosed>")
    assert r.status_code == 422 and r.json()["error"]["code"] == "xml_invalid"


def test_notepad_encodings(client, tmp_path):
    """Windows Notepad: modern UTF-8 with CRLF, UTF-8 BOM and legacy ANSI (cp1252)."""
    utf8 = up_bytes(client, "Première ligne\r\nDeuxième ligne éà\r\n\r\nFin.\r\n".encode("utf-8"), "note.txt")
    assert utf8["format"] == "txt"
    ansi = up_bytes(client, "Résumé du document éà\r\n".encode("cp1252"), "ansi.txt")
    assert ansi["format"] == "txt"
    utf16 = up_bytes(client, "Texte UTF-16 éà\r\n".encode("utf-16"), "u16.txt")
    assert utf16["format"] == "txt"
    bom = up_bytes(client, b"\xef\xbb\xbf" + json.dumps([1, 2]).encode(), "bom.json")
    assert bom["format"] == "json"


# ---------------------------------------------------------------- merging
def test_merge_txt_docx_to_txt(client):
    a = up_bytes(client, "Contenu du fichier texte.\nDeuxième ligne.\n".encode(), "a.txt")
    b = up_bytes(client, docx_bytes(), "b.docx")
    job = organize(client, {"action": "text_merge", "file_ids": [a["id"], b["id"]],
                            "merge_format": "txt", "text_separator": "blank"})
    assert job["state"] == "done", job
    result = job["result"]
    assert result["format"] == "txt" and result["filename"] == "merged.txt"
    text = download_job(client, job).decode("utf-8")
    assert "Contenu du fichier texte." in text
    assert "Premier paragraphe du rapport." in text
    assert "Rapport DOCX" in text  # heading content preserved
    assert "\t".join(("A1", "B1")) in text  # docx table rendered as text


def test_merge_docx_rtf_odt_to_docx(client, tmp_path):
    files = [up_bytes(client, docx_bytes(), "a.docx"),
             up_bytes(client, rtf_bytes(), "b.rtf"),
             up_bytes(client, odt_bytes(tmp_path), "c.odt")]
    job = organize(client, {"action": "text_merge", "file_ids": [f["id"] for f in files],
                            "merge_format": "docx", "text_separator": "page"})
    assert job["state"] == "done", job
    data = download_job(client, job)
    merged = docx.Document(io.BytesIO(data))
    all_text = "\n".join(p.text for p in merged.paragraphs)
    assert "Rapport DOCX" in all_text
    assert "Ligne RTF avec caf" in all_text and "é" in all_text
    assert "Titre ODT" in all_text
    assert len(merged.tables) >= 2  # the DOCX table and the RTF table row both survive
    assert any(p.style.name.startswith("Heading") for p in merged.paragraphs)
    inner = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml")
    assert inner.count(b'w:type="page"') >= 1  # the chosen page separator is real


def test_merge_html_md_txt_to_pdf(client):
    files = [up_bytes(client, HTML_TEXT.encode(), "page.html"),
             up_bytes(client, MD_TEXT.encode(), "doc.md"),
             up_bytes(client, "Texte brut final.\n".encode(), "note.txt")]
    job = organize(client, {"action": "text_merge", "file_ids": [f["id"] for f in files], "merge_format": "pdf"})
    assert job["state"] == "done", job
    import pymupdf
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as pdf:
        assert len(pdf) >= 3
        text = "".join(page.get_text() for page in pdf).replace("\ufb01", "fi")  # Story may ligate "fi"
    assert "Titre HTML un" in text
    assert "Premier titre" in text
    assert "Texte brut final." in text


def test_merge_docx_txt_pdf_to_pdf(client, tmp_path):
    import pymupdf
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Page PDF originale.")
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    files = [up_bytes(client, docx_bytes(), "a.docx"),
             up_bytes(client, "Ligne texte simple.\n".encode(), "a.txt"),
             up_bytes(client, buf.getvalue(), "orig.pdf")]
    job = organize(client, {"action": "text_merge", "file_ids": [f["id"] for f in files], "merge_format": "pdf"})
    assert job["state"] == "done", job
    assert job["result"]["details"]["files"] == 3
    with pymupdf.open(stream=download_job(client, job), filetype="pdf") as merged:
        assert len(merged) >= 3  # rendered docx + rendered txt + original pdf page (kept as-is)
        text = "".join(p.get_text() for p in merged)
    assert "Page PDF originale." in text
    assert "Ligne texte simple." in text


def test_merge_order_and_custom_separator(client):
    first = up_bytes(client, "AAA début.\n".encode(), "1.txt")
    second = up_bytes(client, "BBB fin.\n".encode(), "2.txt")
    job = organize(client, {"action": "text_merge", "file_ids": [second["id"], first["id"]],
                            "merge_format": "txt", "text_separator": "custom", "custom_text": "-----8<-----"})
    assert job["state"] == "done", job
    text = download_job(client, job).decode("utf-8")
    assert text.index("BBB fin.") < text.index("AAA début.")  # user-chosen order respected
    assert "-----8<-----" in text


def test_merge_page_separator_txt(client):
    files = [up_bytes(client, "Page une.\n".encode(), "1.txt"),
             up_bytes(client, "Page deux.\n".encode(), "2.txt")]
    job = organize(client, {"action": "text_merge", "file_ids": [f["id"] for f in files],
                            "merge_format": "txt", "text_separator": "page"})
    assert job["state"] == "done", job
    assert "\f" in download_job(client, job).decode("utf-8")


def test_merge_images_dropped_are_announced(client):
    meta = up_bytes(client, docx_bytes(png_bytes()), "avec-image.docx")
    # the plan explains the drop BEFORE processing
    r = client.post("/api/organize/inspect-text", json={"file_ids": [meta["id"], up_bytes(client, "x\n".encode(), "t.txt")["id"]],
                                                        "output_format": "txt"})
    assert r.status_code == 200, r.text
    plan = r.json()
    docx_entry = next(f for f in plan["files"] if f["format"] == "docx")
    assert docx_entry["elements"]["images"] == 1
    assert "images_dropped" in docx_entry["notes"]
    # and the result repeats it — never a silent discard
    other = up_bytes(client, "y\n".encode(), "t2.txt")
    job = organize(client, {"action": "text_merge",
                            "file_ids": [meta["id"], other["id"]],
                            "merge_format": "txt"})
    assert job["state"] == "done", job
    assert "images_dropped" in job["result"]["warnings"]


def test_merge_scanned_pdf_announces_no_text(client, samples):
    scan = upload(client, samples / "scan.pdf")
    assert scan.status_code == 200, scan.text
    plain = up_bytes(client, "Du texte normal.\n".encode(), "t.txt")
    job = organize(client, {"action": "text_merge", "file_ids": [scan.json()["id"], plain["id"]],
                            "merge_format": "txt"})
    assert job["state"] == "done", job
    assert "pdf_no_text" in job["result"]["warnings"]
    text = download_job(client, job).decode("utf-8")
    assert "Du texte normal." in text


def test_inspect_text_merge_plan(client):
    files = [up_bytes(client, docx_bytes(), "r.docx"), up_bytes(client, MD_TEXT.encode(), "d.md")]
    r = client.post("/api/organize/inspect-text", json={"file_ids": [f["id"] for f in files],
                                                        "output_format": "docx"})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["output_format"] == "docx"
    docx_entry = next(f for f in plan["files"] if f["format"] == "docx")
    assert docx_entry["supported"] is True
    assert docx_entry["elements"]["headings"] == 2
    assert docx_entry["elements"]["tables"] == 1
    md_entry = next(f for f in plan["files"] if f["format"] == "md")
    assert md_entry["elements"]["headings"] == 3
    assert md_entry["elements"]["code_blocks"] == 1


def test_text_merge_rejects_non_text(client):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, format="PNG")
    img = up_bytes(client, buf.getvalue(), "x.png")
    r = client.post("/api/organize", json={"action": "text_merge", "file_ids": [img["id"], img["id"]],
                                           "merge_format": "txt"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] in ("organize_text_required", "duplicate_file")


# ---------------------------------------------------------------- splitting
def test_split_lines(client):
    data = "".join(f"ligne {i:05d}\n" for i in range(1, 101))
    meta = up_bytes(client, data.encode(), "grand.txt")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "lines", "split_size": 10})
    assert job["state"] == "done", job
    archive, files = unzip_parts(client, job)
    assert len(files) == 10
    assert all(name.startswith("grand-parts/") for name in files)
    joined = b"".join(v for _, v in sorted(files.items()))
    assert joined.decode().count("\n") == 100
    assert files["grand-parts/grand-part01.txt"].decode().splitlines()[0] == "ligne 00001"
    assert job["result"]["details"]["files"] == 10


def test_split_words(client):
    words = " ".join(f"mot{i}" for i in range(1, 41))
    meta = up_bytes(client, words.encode(), "mots.txt")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "words", "split_size": 7})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    joined = " ".join(" ".join(v.decode().split()) for _, v in sorted(files.items()))
    assert joined.split() == words.split()
    assert len(files) == 6  # 40 words / 7 -> 6 parts


def test_split_chars(client):
    text = "abcdefghij" * 100  # 1000 chars
    meta = up_bytes(client, text.encode(), "car.txt")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "chars", "split_size": 300})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    joined = "".join(v.decode() for _, v in sorted(files.items()))
    assert joined == text
    assert len(files) == 4


def test_split_paragraphs(client):
    text = "\n\n".join(f"Paragraphe {i}." for i in range(1, 13)) + "\n"
    meta = up_bytes(client, text.encode(), "para.txt")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "paragraphs", "split_size": 5})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    counts = [len([p for p in v.decode().split("\n\n") if p.strip()]) for _, v in sorted(files.items())]
    assert counts == [5, 5, 2]


def test_split_size_cut_at_lines(client):
    line = "x" * 99 + "\n"
    data = line * 40  # 4000 bytes
    meta = up_bytes(client, data.encode(), "taille.txt")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "size", "split_size": 1024})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    joined = b"".join(v for _, v in sorted(files.items()))
    assert joined == data.encode()
    assert all(len(v) <= 1024 + 100 for v in files.values())
    assert all(v.endswith(b"\n") for v in files.values())


def test_split_custom_ranges(client):
    data = "".join(f"ligne {i:03d}\n" for i in range(1, 101))
    meta = up_bytes(client, data.encode(), "r.txt")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "ranges", "row_ranges": [[1, 5], [90, 100]]})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) == 2
    first = sorted(files.items())[0][1].decode().splitlines()
    last = sorted(files.items())[1][1].decode().splitlines()
    assert first == [f"ligne {i:03d}" for i in range(1, 6)]
    assert last[0] == "ligne 090" and last[-1] == "ligne 100"


def test_split_md_headings(client):
    meta = up_bytes(client, MD_TEXT.encode(), "doc.md")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "headings", "heading_level": 1})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) == 2
    texts = [v.decode() for _, v in sorted(files.items())]
    assert texts[0].startswith("# Premier titre")
    assert texts[1].startswith("# Deuxième titre")
    # level 2 cuts deeper
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "headings", "heading_level": 2})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) >= 3


def test_split_json_array(client):
    data = json.dumps([{"id": i, "v": f"v{i}"} for i in range(100)], ensure_ascii=False)
    meta = up_bytes(client, data.encode(), "items.json")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "json_array", "split_size": 25})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) == 4
    chunks = [json.loads(v) for _, v in sorted(files.items())]
    assert [c["id"] for chunk in chunks for c in chunk] == list(range(100))
    assert all(len(chunk) == 25 for chunk in chunks[:3]) and len(chunks[3]) == 25


def test_split_json_object_needs_warning(client):
    meta = up_bytes(client, json.dumps({"a": 1, "b": 2}).encode(), "obj.json")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "json_array", "split_size": 1})
    assert job["state"] == "error"
    assert job["error"]["code"] == "json_split_structure"
    # explicit escape hatch: raw byte split, loudly announced
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "json_array", "split_size": 20, "allow_raw": True})
    assert job["state"] == "done", job
    assert "split_raw_fallback" in job["result"]["warnings"]


def test_split_jsonl(client):
    records = "\n".join(json.dumps({"n": i}) for i in range(5))
    meta = up_bytes(client, records.encode(), "l.json")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "jsonl", "split_size": 2})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    parsed = [json.loads(line) for _, v in sorted(files.items()) for line in v.decode().splitlines() if line.strip()]
    assert [p["n"] for p in parsed] == list(range(5))
    assert len(files) == 3


def test_split_xml_valid_parts(client):
    meta = up_bytes(client, XML_TEXT.encode(), "catalogue.xml")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "xml_elements", "split_size": 3})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) == 4
    seen = 0
    for _, v in sorted(files.items()):
        root = ET.fromstring(v)
        assert root.tag == "{urn:exemple:catalogue}catalogue"  # original root (and namespace) preserved
        children = list(root)
        seen += len(children)
        assert all(child.tag == "{urn:exemple:catalogue}livre" for child in children)
    assert seen == 10


def test_split_html_sections(client):
    meta = up_bytes(client, HTML_TEXT.encode(), "page.html")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "html_sections", "heading_level": 1})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) == 2  # two h1 sections
    texts = [v.decode() for _, v in sorted(files.items())]
    assert all(t.lstrip().startswith("<!DOCTYPE html>") for t in texts)
    assert all("<title>Page HTML</title>" in t for t in texts)  # the head is copied into every part
    assert "Titre HTML un" in texts[0] and "Titre HTML deux" in texts[1]


def test_split_docx_sections(client):
    d = docx.Document()
    d.add_heading("Chapitre A", 1)
    d.add_paragraph("Texte du chapitre A.")
    d.add_heading("Chapitre B", 1)
    d.add_paragraph("Texte du chapitre B.")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "X"
    table.cell(0, 1).text = "Y"
    buf = io.BytesIO()
    d.save(buf)
    meta = up_bytes(client, buf.getvalue(), "livre.docx")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "doc_sections", "heading_level": 1})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) == 2
    parts = [docx.Document(io.BytesIO(v)) for _, v in sorted(files.items())]
    assert parts[0].paragraphs[0].text == "Chapitre A"
    assert parts[1].paragraphs[0].text == "Chapitre B"
    assert len(parts[1].tables) == 1  # the table stays inside its section
    assert parts[0].paragraphs[1].text == "Texte du chapitre A."


def test_split_docx_paragraphs(client):
    d = docx.Document()
    for i in range(10):
        d.add_paragraph(f"Paragraphe {i}.")
    buf = io.BytesIO()
    d.save(buf)
    meta = up_bytes(client, buf.getvalue(), "p.docx")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "doc_paragraphs", "split_size": 4})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    counts = [len([p for p in docx.Document(io.BytesIO(v)).paragraphs if p.text]) for _, v in sorted(files.items())]
    assert counts == [4, 4, 2]


def test_split_odt_and_doc(client, tmp_path):
    meta = up_bytes(client, odt_bytes(tmp_path), "d.odt")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "doc_sections", "heading_level": 1})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    assert len(files) == 2
    assert all(name.endswith(".docx") for name in files)
    assert "office_split_docx_output" in job["result"]["warnings"]  # ODT parts are DOCX, announced
    first = docx.Document(io.BytesIO(sorted(files.values())[0]))
    assert any("Titre ODT" in p.text for p in first.paragraphs)


def test_split_rtf(client):
    meta = up_bytes(client, rtf_bytes(), "d.rtf")
    job = organize(client, {"action": "text_split", "file_ids": [meta["id"]],
                            "split_method": "doc_paragraphs", "split_size": 2})
    assert job["state"] == "done", job
    _, files = unzip_parts(client, job)
    all_text = "\n".join(p.text for v in files.values() for p in docx.Document(io.BytesIO(v)).paragraphs)
    assert "Titre RTF" in all_text and "Fin RTF." in all_text


def test_split_method_invalid_for_format(client):
    meta = up_bytes(client, b'{"a": 1}', "x.json")
    r = client.post("/api/organize", json={"action": "text_split", "file_ids": [meta["id"]],
                                           "split_method": "lines", "split_size": 1})
    assert r.status_code == 422 and r.json()["error"]["code"] == "text_split_method_invalid"


def test_convert_new_text_formats(client):
    md = up_bytes(client, MD_TEXT.encode(), "d.md")
    job = run(client, "convert", {"file_id": md["id"], "target": "pdf"})
    assert job["state"] == "done", job
    assert job["result"]["format"] == "pdf"
    html = up_bytes(client, HTML_TEXT.encode(), "p.html")
    job = run(client, "convert", {"file_id": html["id"], "target": "docx"})
    assert job["state"] == "done", job
    merged = docx.Document(io.BytesIO(download_job(client, job)))
    assert any("Titre HTML un" in p.text for p in merged.paragraphs)


# ---------------------------------------------------------------- compression of text files
def test_zip_compress_text_file(client):
    """A ~32 MiB text file compresses through the streaming ZIP path (no RAM blowup, ZIP64 ready)."""
    block = "Lorem ipsum dolor sit amet, ligne de texte répétée.\n" * 1000  # ~52 KB
    data = (block * 660)[:32 * 1024 * 1024]
    meta = up_bytes(client, data.encode(), "gros.txt")
    assert meta["size"] >= 30 * 1024 * 1024
    job = run(client, "compress", {"file_id": meta["id"], "output_format": "zip", "level": "medium"})
    assert job["state"] == "done", job
    result = job["result"]
    assert result["format"] == "zip" and result["kind"] == "archive"
    assert result["size"] < result["original_size"]
    archive = zipfile.ZipFile(io.BytesIO(download_job(client, job)))
    assert archive.namelist() == ["gros.txt"]
    assert archive.read("gros.txt") == data.encode()
