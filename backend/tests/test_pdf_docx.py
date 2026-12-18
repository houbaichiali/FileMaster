"""PDF -> DOCX: tables must come out as real, editable Word tables with the original structure."""
import io
import shutil
import subprocess

import docx
import pymupdf
import pytest

from app.processors import pdf_layout
from app.core.errors import AppError
from . import pdf_fixtures as F
from .conftest import run, upload
from .spreadsheet_fixtures import LO

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
needs_ocr = pytest.mark.skipif(not pdf_layout.ocr_available(), reason="Tesseract not installed")
needs_lo = pytest.mark.skipif(not LO, reason="LibreOffice not installed")


def convert_via_api(client, pdf_path):
    up = upload(client, pdf_path)
    assert up.status_code == 200, up.text
    job = run(client, "convert", {"file_id": up.json()["id"], "target": "docx"}, )
    assert job["state"] == "done", job
    return job, docx.Document(io.BytesIO(client.get(f"/api/jobs/{job['id']}/download").content))


def test_pdf_page_rendering_respects_pixel_budget_and_rejects_extreme_dimensions():
    from app.core.config import get_settings

    dpi = pdf_layout.bounded_render_dpi(pymupdf.Rect(0, 0, 2000, 3000), 600)
    pixels = 2000 * 3000 * (dpi / 72) ** 2
    assert dpi < 600
    assert pixels <= get_settings().max_pdf_image_pixels
    with pytest.raises(AppError, match="pdf_page_too_large"):
        pdf_layout.bounded_render_dpi(pymupdf.Rect(0, 0, 200_000, 200_000), 300)


def tables_of(document):
    """Logical view of every <w:tbl>: rows of cells with grid position, spans, text, fill, borders, alignment."""
    result = []
    for t in document.tables:
        rows = []
        for tr in t._tbl.findall(W + "tr"):
            row, col = [], 0
            for tc in tr.findall(W + "tc"):
                pr = tc.find(W + "tcPr")
                span, vm, fill, borders, va = 1, None, None, {}, None
                if pr is not None:
                    gs = pr.find(W + "gridSpan")
                    span = int(gs.get(W + "val")) if gs is not None else 1
                    vme = pr.find(W + "vMerge")
                    vm = None if vme is None else (vme.get(W + "val") or "continue")
                    shd = pr.find(W + "shd")
                    fill = shd.get(W + "fill") if shd is not None else None
                    tb = pr.find(W + "tcBorders")
                    borders = {e.tag.replace(W, ""): (e.get(W + "val"), int(e.get(W + "sz")), e.get(W + "color")) for e in tb} if tb is not None else {}
                    v = pr.find(W + "vAlign")
                    va = v.get(W + "val") if v is not None else None
                paras = tc.findall(W + "p")
                text = "\n".join("".join(x.text or "" for x in p.iter(W + "t")) for p in paras).strip()
                jc = [p.find(W + "pPr").find(W + "jc").get(W + "val") for p in paras if p.find(W + "pPr") is not None and p.find(W + "pPr").find(W + "jc") is not None]
                bold = any(r.find(W + "rPr") is not None and r.find(W + "rPr").find(W + "b") is not None for r in tc.iter(W + "r"))
                row.append({"col": col, "span": span, "vmerge": vm, "text": text, "fill": fill, "borders": borders, "valign": va, "jc": jc[0] if jc else None, "bold": bold})
                col += span
            rows.append(row)
        result.append(rows)
    return result


def logical_cells(rows):
    """{(row, col): (rowspan, colspan, text, cell)} for anchor cells (vMerge continuations folded into rowspan)."""
    out = {}
    for r, row in enumerate(rows):
        for c in row:
            if c["vmerge"] == "continue":
                continue
            rs = 1
            if c["vmerge"] == "restart":
                while r + rs < len(rows) and any(x["col"] == c["col"] and x["vmerge"] == "continue" for x in rows[r + rs]):
                    rs += 1
            out[(r, c["col"])] = (rs, c["span"], c["text"], c)
    return out


def twips(document, table_index=0):
    grid = document.tables[table_index]._tbl.tblGrid
    return [int(g.get(W + "w")) for g in grid.findall(W + "gridCol")]


# ---- 1. simple table ---------------------------------------------------------------------------------------
def test_simple_table_is_a_real_word_table(client, tmp_path):
    job, d = convert_via_api(client, F.simple(tmp_path / "simple.pdf"))
    assert len(d.tables) == 1
    (rows,) = tables_of(d)
    assert len(rows) == 4 and all(len(r) == 3 for r in rows)
    cells = logical_cells(rows)
    assert [cells[(0, c)][2] for c in range(3)] == ["Product", "Units", "Price"]
    assert [cells[(3, c)][2] for c in range(3)] == ["Cedar wood", "8", "310.00"]
    assert all(cells[(r, c)][:2] == (1, 1) for r in range(4) for c in range(3))      # no accidental merges
    header = cells[(0, 0)][3]
    assert header["fill"] == "C7C7C7" and header["bold"]
    assert cells[(1, 1)][3]["jc"] == "right" and cells[(1, 2)][3]["jc"] == "right"   # numbers keep their alignment
    assert cells[(1, 0)][3]["fill"] is None
    # borders: every cell edge is a real single line close to 0.8 pt
    for r in range(4):
        for c in range(3):
            b = cells[(r, c)][3]["borders"]
            assert set(b) == {"top", "left", "bottom", "right"} and all(v[0] == "single" and 5 <= v[1] <= 8 for v in b.values())
    # geometry: column widths 200/100/100 pt, row heights 26/24/24/24 pt
    grid = twips(d)
    assert [round(g / 20) for g in grid] == [200, 100, 100]
    heights = [int(tr.find(W + "trPr").find(W + "trHeight").get(W + "val")) for tr in d.tables[0]._tbl.findall(W + "tr")]
    assert [round(h / 20) for h in heights] == [26, 24, 24, 24]
    # the rest of the document is preserved around it, in order
    body = [("tbl" if el.tag == W + "tbl" else "".join(t.text or "" for t in el.iter(W + "t")).strip()) for el in d.element.body if el.tag in (W + "p", W + "tbl")]
    body = [b for b in body if b]
    assert body == ["Quarterly report", "This paragraph introduces the table below and should remain a normal paragraph in Word.", "tbl", "Closing remarks after the table, still plain text."]
    assert d.paragraphs[0].style.name == "Heading 1"
    assert job["result"]["details"]["tables"] == 1


# ---- 2. complex table with merged cells -------------------------------------------------------------------------
def test_complex_table_merges_widths_and_colours(client, tmp_path):
    _, d = convert_via_api(client, F.complex_table(tmp_path / "c.pdf"))
    (rows,) = tables_of(d)
    assert len(rows) == 6 and sum(c["span"] for c in rows[0]) == 5
    cells = logical_cells(rows)
    expect = {  # (row, col): (rowspan, colspan, text)
        (0, 0): (2, 1, "Region"), (0, 1): (1, 3, "Sales 2024"), (0, 4): (2, 1, "Notes"),
        (1, 1): (1, 1, "Q1"), (1, 2): (1, 1, "Q2"), (1, 3): (1, 1, "Q3"),
        (2, 0): (2, 1, "North"), (2, 1): (1, 1, "10"), (2, 4): (1, 1, "growth"), (3, 3): (1, 1, "15"), (3, 4): (1, 1, "dip"),
        (4, 0): (1, 1, "South"), (4, 1): (1, 3, "Merged block"), (4, 4): (1, 1, "ok"),
        (5, 0): (1, 1, "Total"), (5, 1): (1, 1, "52"), (5, 3): (1, 1, "71"), (5, 4): (1, 1, "-"),
    }
    for pos, (rs, cs, text) in expect.items():
        assert pos in cells, pos
        assert cells[pos][:3] == (rs, cs, text), (pos, cells[pos][:3])
    assert sum(1 for c in cells.values() if c[0] > 1 or c[1] > 1) == 5               # exactly the 5 merges of the source
    assert cells[(0, 0)][3]["fill"] == "C7C7C7" and cells[(0, 1)][3]["fill"] == "CCE0FF" and cells[(1, 2)][3]["fill"] == "EBEBEB"
    assert cells[(5, 3)][3]["fill"] == "C7C7C7" and cells[(2, 1)][3]["fill"] is None
    assert cells[(2, 1)][3]["jc"] == "right" and cells[(0, 0)][3]["bold"]
    assert cells[(0, 0)][3]["valign"] == "center"                                     # merged cell text is vertically centred
    assert [round(g / 20) for g in twips(d)] == [90, 70, 70, 70, 120]
    # a merged region keeps its outer borders on every row it covers (so it renders as one box)
    cont = [c for c in rows[1] if c["vmerge"] == "continue"]
    assert cont and all("left" in c["borders"] for c in cont)
    # real horizontal/vertical merge markup, not text tricks
    xml = d.tables[0]._tbl.xml
    assert xml.count("w:gridSpan") == 2 and xml.count('w:vMerge w:val="restart"') == 3


# ---- 3. multi-page table -------------------------------------------------------------------------------------------
def test_multi_page_table_is_one_table_with_repeating_header(client, tmp_path):
    job, d = convert_via_api(client, F.multipage(tmp_path / "m.pdf"))
    assert len(d.tables) == 1
    (rows,) = tables_of(d)
    assert len(rows) == 71                                                            # 1 header + 70 data rows
    ids = [r[0]["text"] for r in rows[1:]]
    assert ids == [str(i) for i in range(1, 71)]                                       # order kept, repeated header row dropped
    assert rows[0][1]["text"] == "Item" and rows[70][1]["text"] == "Item 70" and rows[70][2]["text"] == "210"
    assert d.tables[0]._tbl.findall(W + "tr")[0].find(W + "trPr").find(W + "tblHeader") is not None  # header repeats in Word
    assert len(d.sections) == 1 and not any(p.paragraph_format.page_break_before for p in d.paragraphs)
    assert job["result"]["details"]["pages"] == 2


# ---- 4. paragraphs, headings, lists, images, table in one document --------------------------------------------------
def test_mixed_document_keeps_text_structure_images_and_table(client, tmp_path):
    job, d = convert_via_api(client, F.mixed(tmp_path / "mixed.pdf"))
    styles = [(p.style.name, p.text.strip()) for p in d.paragraphs if p.text.strip()]
    assert ("Heading 1", "Annual Overview") in styles and ("Heading 2", "Results") in styles
    assert [t for s, t in styles if s == "List Bullet"] == ["First bullet point", "Second bullet point"]
    body = next(p for p in d.paragraphs if p.text.startswith("This is a"))
    runs = {r.text: (r.bold, r.italic) for r in body.runs}
    assert any(b for t, (b, i) in runs.items() if "bold statement" in t) and any(i for t, (b, i) in runs.items() if "italic emphasis" in t)
    assert len(d.inline_shapes) == 1 and 170 < d.inline_shapes[0].width.pt < 190       # the logo, at its original size
    (rows,) = tables_of(d)
    cells = logical_cells(rows)
    assert cells[(0, 1)][1] == 2 and cells[(0, 1)][2] == "Scores" and cells[(0, 0)][3]["fill"] == "DDDDDD"
    assert [cells[(1, c)][2] for c in range(3)] == ["Amine", "91", "88"] and [cells[(2, c)][2] for c in range(3)] == ["Salma", "77", "95"]
    assert ("Normal", "Text after the table.") in styles
    assert job["result"]["details"]["images"] == 1


def test_borderless_aligned_columns_become_a_table_without_borders(client, tmp_path):
    _, d = convert_via_api(client, F.borderless(tmp_path / "b.pdf"))
    (rows,) = tables_of(d)
    cells = logical_cells(rows)
    assert len(rows) == 5 and [cells[(2, c)][2] for c in range(3)] == ["Salma", "Fes", "88"]
    assert all(not c["borders"] for r in rows for c in r)


def test_plain_text_pdf_stays_paragraphs_no_false_tables(client, tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    F.para(p, 70, "A normal paragraph of prose. " * 12)
    F.para(p, 200, "Another paragraph, quite different from the first one. " * 8)
    doc.save(tmp_path / "prose.pdf")
    _, d = convert_via_api(client, tmp_path / "prose.pdf")
    assert len(d.tables) == 0 and len([p for p in d.paragraphs if p.text.strip()]) >= 2


# ---- 5. scanned PDFs (OCR) -------------------------------------------------------------------------------------------
@needs_ocr
def test_scanned_complex_table_is_rebuilt_with_ocr(client, tmp_path):
    scan = F.scanned(tmp_path / "scan.pdf", F.complex_table)
    assert not pymupdf.open(scan)[0].get_text().strip()                                # really image-only
    job, d = convert_via_api(client, scan)
    assert job["result"]["details"]["ocr_pages"] == 1 and "ocr_used" in job["result"]["warnings"]
    (rows,) = tables_of(d)
    cells = logical_cells(rows)
    assert len(rows) == 6 and sum(1 for c in cells.values() if c[0] > 1 or c[1] > 1) == 5
    assert cells[(0, 1)][1] == 3 and cells[(0, 0)][0] == 2 and cells[(4, 1)][1] == 3 and cells[(2, 0)][0] == 2
    truth = {(0, 0): "Region", (0, 1): "Sales 2024", (0, 4): "Notes", (1, 1): "Q1", (1, 2): "Q2", (1, 3): "Q3", (2, 0): "North", (2, 1): "10",
             (2, 2): "12", (2, 3): "14", (2, 4): "growth", (3, 1): "11", (3, 2): "9", (3, 3): "15", (3, 4): "dip", (4, 0): "South",
             (4, 1): "Merged block", (4, 4): "ok", (5, 0): "Total", (5, 1): "52", (5, 2): "60", (5, 3): "71", (5, 4): "-"}
    good = sum(1 for k, v in truth.items() if k in cells and cells[k][2] == v)
    assert good / len(truth) >= 0.85, {k: cells.get(k, (0, 0, None))[2] for k in truth}


@needs_ocr
def test_scanned_page_with_text_and_table(client, tmp_path):
    _, d = convert_via_api(client, F.scanned(tmp_path / "s.pdf", F.simple))
    (rows,) = tables_of(d)
    cells = logical_cells(rows)
    assert len(rows) == 4 and all(len(r) == 3 for r in rows)
    assert [cells[(1, c)][2] for c in range(3)] == ["Zellige", "120", "12.50"]
    texts = " ".join(p.text for p in d.paragraphs)
    assert "Quarterly report" in texts and "Closing remarks" in texts
    assert len(d.inline_shapes) == 0                                                   # the scan image itself is not pasted


@needs_ocr
def test_scanned_pdf_to_txt_uses_ocr(client, tmp_path):
    up = upload(client, F.scanned(tmp_path / "s.pdf", F.simple)).json()
    job = run(client, "convert", {"file_id": up["id"], "target": "txt"})
    text = client.get(f"/api/jobs/{job['id']}/download").text
    assert job["state"] == "done" and "Quarterly report" in text and "Zellige" in text


def test_image_only_pdf_without_text_keeps_the_picture(client, tmp_path):
    """A pdf holding just a photo: no text to recognise -> the page image is kept instead of failing."""
    from PIL import Image
    Image.new("RGB", (300, 200), (120, 140, 160)).save(tmp_path / "p.png")
    doc = pymupdf.open(); pg = doc.new_page(); pg.insert_image(pg.rect, filename=str(tmp_path / "p.png")); doc.save(tmp_path / "photo.pdf")
    job, d = convert_via_api(client, tmp_path / "photo.pdf")
    assert len(d.tables) == 0 and len(d.inline_shapes) == 1
    assert {"ocr_no_text", "ocr_unavailable"} & set(job["result"]["warnings"])


def test_unreadable_and_encrypted_pdfs(client, tmp_path):
    doc = pymupdf.open(); doc.new_page().insert_text((72, 72), "secret"); doc.save(tmp_path / "enc.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    r = upload(client, tmp_path / "enc.pdf")
    assert r.status_code == 422 and r.json()["error"]["code"] == "pdf_encrypted"


# ---- independent check: LibreOffice renders our DOCX tables back as tables --------------------------------------------
def lo_pdf(docx_path, outdir):
    subprocess.run([LO, "--headless", "--convert-to", "pdf", "--outdir", str(outdir), str(docx_path)], capture_output=True, timeout=180,
                   env={"HOME": str(outdir), "PATH": "/usr/bin:/bin"})
    return outdir / (docx_path.stem + ".pdf")


@needs_lo
@pytest.mark.parametrize("builder,shape", [(F.simple, (4, 3)), (F.complex_table, (6, 5))])
def test_libreoffice_roundtrip_detects_same_table(client, tmp_path, builder, shape):
    job, _ = convert_via_api(client, builder(tmp_path / "src.pdf"))
    out = tmp_path / "rt.docx"; out.write_bytes(client.get(f"/api/jobs/{job['id']}/download").content)
    pdf = lo_pdf(out, tmp_path / "lo")
    assert pdf.exists(), "LibreOffice could not open the generated DOCX"
    tabs = pymupdf.open(pdf)[0].find_tables().tables
    assert len(tabs) == 1 and (tabs[0].row_count, tabs[0].col_count) == shape
    assert sum(1 for row in tabs[0].rows for c in row.cells if c is None) == (0 if shape == (4, 3) else 7)  # 5 merges = 2+1+1+1+2 absorbed positions


@needs_lo
def test_libreoffice_multipage_table_repeats_header(client, tmp_path):
    job, _ = convert_via_api(client, F.multipage(tmp_path / "src.pdf"))
    out = tmp_path / "mp.docx"; out.write_bytes(client.get(f"/api/jobs/{job['id']}/download").content)
    pdf = pymupdf.open(lo_pdf(out, tmp_path / "lo"))
    assert len(pdf) >= 2
    text = [pg.get_text() for pg in pdf]
    assert all("Item" in t and "ID" in t.split() for t in text[:2])                  # header row re-printed on each page
    assert "Item 70" in text[-1]
