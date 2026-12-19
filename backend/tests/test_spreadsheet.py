import csv
import datetime as dt
import io
import time
import zipfile

import openpyxl
import pytest
import xlrd

from app.processors.spreadsheet import odsio, xlsio, xlsxio
from .conftest import run, upload
from .spreadsheet_fixtures import DATE, LO, TRICKY, build_ods, build_xls, build_xlsx, lo_convert

FORMATS = ["csv", "tsv", "xls", "xlsx", "ods"]


@pytest.fixture(scope="session")
def sheets(tmp_path_factory):
    d = tmp_path_factory.mktemp("sheets")
    files = {"xlsx": build_xlsx(d / "rich.xlsx"), "xls": build_xls(d / "rich.xls")}
    files["ods"] = build_ods(d / "rich.ods")
    rows = [["Produit", "Qté", "Prix", "Actif", "Date"], ["Zellige é à ç", 3, 12.5, "TRUE", "2024-03-15"], ["Marbre مرحبا", 2, 40.25, "FALSE", "2024-03-16"], [TRICKY, 0, "0.00001", "TRUE", ""]]
    for fmt, delim in (("csv", ","), ("tsv", "\t")):
        p = d / f"data.{fmt}"
        with open(p, "w", encoding="utf-8", newline="") as fh:
            csv.writer(fh, delimiter=delim).writerows(rows)
        files[fmt] = p
    return files


def convert(client, path, target, name=None):
    up = upload(client, path, name)
    assert up.status_code == 200, up.text
    job = run(client, "convert", {"file_id": up.json()["id"], "target": target})
    return up.json(), job


def fetch(client, job) -> bytes:
    r = client.get(f"/api/jobs/{job['id']}/download")
    assert r.status_code == 200
    return r.content


def norm(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, (dt.datetime, dt.date)):
        v = v.isoformat()[:10]
    return str(v) if v is not None else None


def cells_of(fmt: str, data: bytes, tmp_path) -> list[list]:
    """Independent read of the first sheet (xlsx/xls with their own libraries)."""
    p = tmp_path / f"out.{fmt}"
    p.write_bytes(data)
    if fmt == "xlsx":
        ws = openpyxl.load_workbook(p).worksheets[0]
        return [[c.value for c in row] for row in ws.iter_rows()]
    if fmt == "xls":
        book = xlrd.open_workbook(str(p))
        sh = book.sheet_by_index(0)
        def val(r, c):
            v = sh.cell_value(r, c)
            return xlrd.xldate.xldate_as_datetime(v, book.datemode) if sh.cell_type(r, c) == xlrd.XL_CELL_DATE else v
        return [[val(r, c) for c in range(sh.ncols)] for r in range(sh.nrows)]
    if fmt == "ods":
        return [[c.value if c else None for c in r] for r in odsio.read(p, False).sheets[0].rows()]
    delim = "," if fmt == "csv" else "\t"
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig")), delimiter=delim))


@pytest.mark.parametrize("src", FORMATS)
@pytest.mark.parametrize("target", FORMATS)
def test_every_pair_is_a_real_conversion(client, sheets, tmp_path, src, target):
    if src == target:
        pytest.skip("same format")
    meta, job = convert(client, sheets[src], target)
    assert target in meta["targets"] and src not in meta["targets"]
    assert job["state"] == "done", job
    out_fmt = job["result"]["format"]
    data = fetch(client, job)
    assert len(data) > 20 and not data.startswith(open(sheets[src], "rb").read()[:50])  # not a renamed copy
    if out_fmt == "zip":  # multi-sheet workbook -> one CSV per sheet
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            assert len(zf.namelist()) >= 2
            data, out_fmt = zf.read(zf.namelist()[0]), target
    flat = {norm(v) for row in cells_of(out_fmt, data, tmp_path) for v in row}
    assert "Zellige é à ç" in flat and "Marbre مرحبا" in flat
    assert {"3", "12.5", "2024-03-15"} <= flat, flat          # int, float and date all carried over


def test_csv_to_xlsx_keeps_types(client, tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("id;prix;actif;date;note\n00123;3,5;TRUE;2024-03-15;=1+1\n+33612345678;-2;false;2024-03-15 10:30:00;12345678901234567890\n", encoding="utf-8")
    _, job = convert(client, p, "xlsx")
    assert job["state"] == "done" and job["result"]["details"]["delimiter"] == ";"
    ws = openpyxl.load_workbook(io.BytesIO(fetch(client, job))).active
    assert ws["A2"].value == "00123" and ws["A2"].data_type == "s"            # leading zeros preserved
    assert ws["B2"].value == 3.5 and ws["B3"].value == -2                    # decimal comma -> number
    assert ws["C2"].value is True and ws["C3"].value is False
    assert ws["D2"].value == dt.datetime(2024, 3, 15) and ws["D3"].value == dt.datetime(2024, 3, 15, 10, 30)
    assert ws["E2"].value == "=1+1" and ws["E2"].data_type == "s"            # never becomes a live formula
    assert ws["A3"].value == "+33612345678" and ws["E3"].value == "12345678901234567890"


@pytest.mark.parametrize("encoding,delim,text", [("cp1252", ";", "Nom;Ville\nRené;Fès\n"), ("utf-16", "\t", "Nom\tVille\nRené\tFès\n"), ("utf-8-sig", ",", "Nom,Ville\nRené,Fès\n"), ("latin-1", "|", "Nom|Ville\nRené|Fès\n")])
def test_csv_encodings_and_delimiters(client, tmp_path, encoding, delim, text):
    p = tmp_path / "enc.csv"
    p.write_bytes(text.encode(encoding))
    _, job = convert(client, p, "xlsx")
    assert job["state"] == "done", job
    rows = [[c.value for c in r] for r in openpyxl.load_workbook(io.BytesIO(fetch(client, job))).active.iter_rows()]
    assert rows == [["Nom", "Ville"], ["René", "Fès"]]


def test_csv_with_quoted_newlines_roundtrips(client, sheets, tmp_path):
    _, job = convert(client, sheets["xlsx"], "csv")
    with zipfile.ZipFile(io.BytesIO(fetch(client, job))) as zf:
        assert sorted(zf.namelist()) == ["Résumé.csv", "Ventes.csv"]
        rows = list(csv.reader(io.StringIO(zf.read("Ventes.csv").decode("utf-8-sig"))))
    assert rows[0][:5] == ["Produit", "Qté", "Prix", "Remise", "Date"]
    assert rows[3][0] == TRICKY                                        # comma, quote, newline, semicolon survive
    assert rows[1][4] == "2024-03-15" and rows[2][4].startswith("2024-03-15 13:45:30") and rows[1][5] == "TRUE"
    assert rows[1][3] == "0.15" and rows[4][0] == "00123"
    assert "multi_sheet_zip" in job["result"]["warnings"] and job["result"]["format"] == "zip"


def test_single_sheet_csv_tsv_encoding(client, sheets, tmp_path):
    _, job = convert(client, sheets["xls"], "ods")  # build a one-sheet source first
    p = tmp_path / "one.xlsx"
    wb = openpyxl.Workbook(); wb.active.append(["é", 1.5, True]); wb.save(p)
    _, j1 = convert(client, p, "csv"); b1 = fetch(client, j1)
    _, j2 = convert(client, p, "tsv"); b2 = fetch(client, j2)
    assert b1.startswith(b"\xef\xbb\xbf") and b1.decode("utf-8-sig").strip() == "é,1.5,TRUE"
    assert not b2.startswith(b"\xef\xbb\xbf") and b2.decode().strip() == "é\t1.5\tTRUE"


# ---- fidelity (formatting, merges, widths, formulas) ------------------------------------------
def style_at(sheet, r, c):
    row = list(sheet.rows())[r - 1]
    return row[c - 1].style if len(row) >= c and row[c - 1] and row[c - 1].style else None


@pytest.mark.parametrize("target", ["xls", "ods"])
def test_formatting_survives_from_xlsx(client, sheets, tmp_path, target):
    _, job = convert(client, sheets["xlsx"], target)
    p = tmp_path / f"o.{target}"; p.write_bytes(fetch(client, job))
    wb = xlsio.read(p) if target == "xls" else odsio.read(p, False)
    s = wb.sheets[0]
    assert [x.name for x in wb.sheets] == ["Ventes", "Résumé"]
    head = style_at(s, 1, 1)
    assert head.bold and head.fill == "222222" and head.halign == "center" and head.color == "FFFFFF"
    assert all(head.borders) and head.left[0] == "thin"
    assert (8, 1, 9, 2) in s.merges
    m = style_at(s, 8, 1)
    assert m.italic and m.bold and m.fill == "CCCCCC" and m.halign == "right" and m.valign == "top" and m.wrap
    assert m.left[0] == "medium" and m.top[0] == "dashed"
    assert abs(s.col_widths[1] - 24) < 1.2 and abs(s.col_widths[3] - 14) < 1.2
    assert abs(s.row_heights[1] - 30) < 1.0
    assert style_at(s, 2, 3).number_format == "#,##0.00" and style_at(s, 2, 4).number_format == "0%"
    assert style_at(s, 2, 5).number_format.lower() == "dd/mm/yyyy"
    values = [[c.value if c else None for c in r] for r in s.rows()]
    assert values[1][:2] == ["Zellige é à ç", 3] and values[1][3] == 0.15 and values[1][4] == DATE and values[1][5] is True


def test_formulas_survive_xlsx_ods_xlsx(client, sheets, tmp_path):
    _, job = convert(client, sheets["xlsx"], "ods")
    ods = tmp_path / "f.ods"; ods.write_bytes(fetch(client, job))
    wb = odsio.read(ods, False)
    got = {(i, r, c): cell.formula for i, s in enumerate(wb.sheets) for r, row in enumerate(s.rows(), 1) for c, cell in enumerate(row, 1) if cell and cell.formula}
    assert got[(0, 2, 7)] == "=B2*C2" and got[(0, 3, 7)] == "=SUM(B2:B5)"
    assert got[(0, 4, 7)] == '=IF(B3>1,"oui,non","x")' and got[(1, 1, 2)] == "=SUM(Ventes!B2:B5)"
    _, back = convert(client, ods, "xlsx", name="f.ods")
    ws = openpyxl.load_workbook(io.BytesIO(fetch(client, back)))["Ventes"]
    assert ws["G2"].value == "=B2*C2" and ws["G4"].value == '=IF(B3>1,"oui,non","x")'
    assert openpyxl.load_workbook(io.BytesIO(fetch(client, back)))["Résumé"]["B1"].value == "=SUM(Ventes!B2:B5)"


def test_xlsx_to_xls_writes_formulas_and_xls_to_xlsx_reports_values_only(client, sheets, tmp_path):
    _, job = convert(client, sheets["xlsx"], "xls")
    p = tmp_path / "f.xls"; p.write_bytes(fetch(client, job))
    assert xlsio.has_formulas(p) is True
    _, job = convert(client, p, "xlsx", name="f.xls")
    assert "xls_formulas_values_only" in job["result"]["warnings"]
    _, job = convert(client, sheets["xls"], "xlsx")  # the xlwt fixture does contain a formula
    assert job["state"] == "done" and "xls_formulas_values_only" in job["result"]["warnings"]


def test_xls_to_xlsx_preserves_styles_and_merges(client, sheets, tmp_path):
    _, job = convert(client, sheets["xls"], "xlsx")
    ws = openpyxl.load_workbook(io.BytesIO(fetch(client, job)))["Ventes"]
    assert ws["A1"].font.b and ws["A1"].fill.fgColor.rgb[-6:] == "000000" and ws["A1"].alignment.horizontal == "center"
    assert "A6:B7" in {str(r) for r in ws.merged_cells.ranges}
    assert ws["A6"].font.i and ws["A6"].border.left.style == "medium" and ws["A6"].alignment.wrap_text
    assert abs(ws.column_dimensions["A"].width - 24) < 1 and abs(ws.row_dimensions[1].height - 30) < 1
    assert ws["C2"].number_format == "#,##0.00" and ws["D2"].number_format == "0%"
    assert ws["E2"].value == dt.datetime(2024, 3, 15) and ws["F3"].value is True


# ---- limits, errors, large files, security ---------------------------------------------------------
def test_xls_row_limit_is_reported(client, tmp_path):
    p = tmp_path / "big.csv"
    p.write_text("a\n" + "1\n" * 70000)
    _, job = convert(client, p, "xls")
    assert job["state"] == "error" and job["error"]["code"] == "too_many_rows" and job["error"]["params"]["max"] == 65536
    _, job = convert(client, p, "xlsx")
    assert job["state"] == "done"


def test_corrupted_and_disguised_spreadsheets(client, sheets, tmp_path):
    good = sheets["xlsx"].read_bytes()
    assert upload(client, None, "broken.xlsx", good[: len(good) // 2]).status_code in (415, 422)
    assert upload(client, None, "fake.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600).json()["error"]["code"] == "invalid_spreadsheet"
    assert upload(client, None, "rand.xls", bytes(range(256)) * 8).status_code == 415
    assert upload(client, sheets["xlsx"], "renamed.csv").status_code in (200, 415)  # a zip is not text
    assert upload(client, sheets["xlsx"], "renamed.ods").json()["error"]["code"] == "extension_mismatch"
    assert upload(client, sheets["csv"], "renamed.xlsx").status_code == 415
    ods = io.BytesIO()
    with zipfile.ZipFile(ods, "w") as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet"); zf.writestr("content.xml", "<not-xml")
    up = upload(client, None, "bad.ods", ods.getvalue())
    assert up.status_code == 200
    assert run(client, "convert", {"file_id": up.json()["id"], "target": "xlsx"})["error"]["code"] == "invalid_spreadsheet"


def test_large_csv_streams_to_xlsx_and_back(client, tmp_path, monkeypatch):
    rows = 120_000
    p = tmp_path / "large.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([f"c{i}" for i in range(8)])
        for r in range(rows):
            w.writerow([r, r * 1.5, f"text {r}", "2024-01-31", r % 2 == 0, "x" * 10, -r, "é"])
    t0 = time.time()
    _, job = convert(client, p, "xlsx")
    assert job["state"] == "done" and job["result"]["details"]["rows"] == rows + 1
    assert time.time() - t0 < 90
    big = tmp_path / "large.xlsx"; big.write_bytes(fetch(client, job))
    monkeypatch.setenv("FILEMASTER_SPREADSHEET_STREAM_MB", "1")  # force the streaming reader for the xlsx source
    from app.core.config import get_settings; get_settings.cache_clear()
    _, back = convert(client, big, "csv")
    assert back["state"] == "done" and back["result"]["details"]["mode"] == "streaming"
    assert "streaming_no_formatting" in back["result"]["warnings"]
    lines = fetch(client, back).decode("utf-8-sig").splitlines()
    assert len(lines) == rows + 1 and lines[-1].startswith(f"{rows - 1},{(rows - 1) * 1.5}")  # values intact


def test_formula_injection_text_is_never_executed(client, tmp_path):
    p = tmp_path / "inj.csv"
    p.write_text('a,b\n"=HYPERLINK(""http://evil"")",@SUM(1)\n', encoding="utf-8")
    for target in ("xlsx", "xls", "ods"):
        _, job = convert(client, p, target)
        assert job["state"] == "done"
        data = fetch(client, job)
        (tmp_path / f"o.{target}").write_bytes(data)
        if target == "xlsx":
            c = openpyxl.load_workbook(io.BytesIO(data)).active["A2"]
            assert c.data_type == "s" and c.value == '=HYPERLINK("http://evil")'
        elif target == "xls":
            assert xlsio.read(tmp_path / "o.xls").stats["has_formulas"] is False
        else:
            wb = odsio.read(tmp_path / "o.ods", False)
            assert list(wb.sheets[0].rows())[1][0].formula is None


def test_zip_bomb_is_rejected(client, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<x/>")
        zf.writestr("xl/workbook.xml", "<x/>")
        zf.writestr("xl/big.bin", b"\x00" * (120 * 1024 * 1024))
    r = upload(client, None, "bomb.xlsx", buf.getvalue())
    assert r.status_code == 415 and r.json()["error"]["code"] == "suspicious_archive"


def test_entity_expansion_attack_does_not_hang(client, tmp_path):
    lol = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">' + "".join(
        f'<!ENTITY lol{i} "{ "&lol%d;" % (i - 1) * 10 }">' if i else "" for i in range(1, 10)).replace("&lol0;", "&lol;") + "]><lolz>&lol9;</lolz>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet"); zf.writestr("content.xml", lol)
    up = upload(client, None, "lol.ods", buf.getvalue())
    t0 = time.time()
    if up.status_code == 200:
        job = run(client, "convert", {"file_id": up.json()["id"], "target": "csv"}, )
        assert job["state"] == "error"
    assert time.time() - t0 < 20


# ---- cross-validation with LibreOffice as an independent oracle (skipped when not installed) -----------
needs_lo = pytest.mark.skipif(not LO, reason="LibreOffice not installed")


@needs_lo
def test_libreoffice_made_files_convert_correctly(client, sheets, tmp_path):
    """Files produced by LibreOffice (independent writer) are read correctly by our readers."""
    for fmt in ("ods", "xls"):
        src = lo_convert(sheets["xlsx"], fmt, tmp_path / f"lo_{fmt}")
        assert src is not None, f"LibreOffice could not produce the {fmt} oracle file"
        _, job = convert(client, src, "xlsx")
        assert job["state"] == "done", job
        ws = openpyxl.load_workbook(io.BytesIO(fetch(client, job)))["Ventes"]
        assert ws["A1"].font.b and ws["A1"].fill.fgColor.rgb[-6:] == "222222" and ws["A1"].alignment.horizontal == "center"
        assert ws["A2"].value == "Zellige é à ç" and ws["B2"].value == 3 and ws["C2"].value == 12.5 and ws["D2"].value == 0.15
        assert ws["A5"].value == "00123" and ws["F2"].value in (True, "=TRUE()")  # LibreOffice stores booleans as TRUE()
        assert "A8:B9" in {str(r) for r in ws.merged_cells.ranges}
        assert abs(ws.column_dimensions["A"].width - 24) < 1.5
        assert ws["C2"].number_format == "#,##0.00" and ws["D2"].number_format == "0%" and ws["E2"].number_format.lower() == "dd/mm/yyyy"
        if fmt == "ods":
            assert ws["G2"].value == "=B2*C2" and ws["G3"].value == "=SUM(B2:B5)"


@needs_lo
@pytest.mark.parametrize("target", ["ods", "xls"])
def test_libreoffice_opens_our_output_and_computes_formulas(client, sheets, tmp_path, target):
    _, job = convert(client, sheets["xlsx"], target)
    p = tmp_path / f"ours.{target}"; p.write_bytes(fetch(client, job))
    out = lo_convert(p, "csv", tmp_path / "lo_csv")
    assert out is not None, "LibreOffice could not open our file"
    rows = list(csv.reader(out.read_text(encoding="utf-8").splitlines()))
    assert rows[0][:5] == ["Produit", "Qté", "Prix", "Remise", "Date"]
    assert rows[1][0] == "Zellige é à ç" and rows[1][3] == "15%"
    assert rows[1][6] == "37.5" or rows[1][6] == "37,5"           # =B2*C2 calculated by LibreOffice from our formula
    assert rows[2][6] == "12"                                      # =SUM(B2:B5)
    assert rows[3][6] == "oui,non"                                 # IF with a comma inside a string
