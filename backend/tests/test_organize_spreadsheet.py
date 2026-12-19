import io
import zipfile

import openpyxl
import pytest

from tests.conftest import upload, wait_job


def _start(client, payload):
    response = client.post("/api/organize", json=payload)
    assert response.status_code == 202, response.text
    return wait_job(client, response.json()["job_id"])


def _result_bytes(client, job):
    assert job["state"] == "done", job
    response = client.get(f"/api/jobs/{job['id']}/download")
    assert response.status_code == 200
    return response.content


def test_merge_csv_and_tsv_into_one_xlsx_table(client, tmp_path):
    csv = tmp_path / "first.csv"
    tsv = tmp_path / "second.tsv"
    csv.write_text("id,name\n1,Alice\n2,Bob\n", encoding="utf-8")
    tsv.write_text("id\tname\n3\tChloé\n4\tDana\n", encoding="utf-8")
    first, second = upload(client, csv).json(), upload(client, tsv).json()

    job = _start(client, {"action": "table_merge", "file_ids": [first["id"], second["id"]], "output_format": "xlsx"})
    book = openpyxl.load_workbook(io.BytesIO(_result_bytes(client, job)), data_only=True)
    try:
        rows = list(book.active.values)
        assert rows == [("id", "name"), (1, "Alice"), (2, "Bob"), (3, "Chloé"), (4, "Dana")]
    finally:
        book.close()


def test_separate_mixed_spreadsheet_files_into_real_xlsx_sheets(client, tmp_path):
    csv = tmp_path / "north.csv"
    csv.write_text("id\n1\n", encoding="utf-8")
    xlsx = tmp_path / "south.xlsx"
    wb = openpyxl.Workbook()
    wb.active.title = "Sales"
    wb.active.append(["id"])
    wb.active.append([2])
    wb.save(xlsx)
    first, second = upload(client, csv).json(), upload(client, xlsx).json()

    job = _start(client, {"action": "table_sheets", "file_ids": [first["id"], second["id"]], "output_format": "xlsx"})
    result = openpyxl.load_workbook(io.BytesIO(_result_bytes(client, job)), data_only=True)
    try:
        assert result.sheetnames == ["north-Sheet1", "south-Sales"]
        assert list(result.worksheets[0].values) == [("id",), (1,)]
        assert list(result.worksheets[1].values) == [("id",), (2,)]
    finally:
        result.close()


def test_separate_each_existing_workbook_sheet_into_its_own_output_file(client, tmp_path):
    path = tmp_path / "regional.xlsx"
    book = openpyxl.Workbook()
    book.active.title = "North"
    book.active.append(["region", "value"])
    book.active.append(["north", 10])
    south = book.create_sheet("South")
    south.append(["region", "value"])
    south.append(["south", 20])
    book.save(path)
    meta = upload(client, path).json()

    job = _start(client, {"action": "table_sheet_files", "file_ids": [meta["id"]], "output_format": "xlsx"})
    archive = zipfile.ZipFile(io.BytesIO(_result_bytes(client, job)))
    try:
        assert archive.namelist() == ["regional-North.xlsx", "regional-South.xlsx"]
        north = openpyxl.load_workbook(io.BytesIO(archive.read("regional-North.xlsx")), data_only=True)
        south = openpyxl.load_workbook(io.BytesIO(archive.read("regional-South.xlsx")), data_only=True)
        try:
            assert list(north.active.values) == [("region", "value"), ("north", 10)]
            assert list(south.active.values) == [("region", "value"), ("south", 20)]
        finally:
            north.close()
            south.close()
    finally:
        archive.close()


def test_split_explicit_row_ranges_into_separate_csv_files_and_repeat_header(client, tmp_path):
    source = tmp_path / "data.csv"
    source.write_text("id,value\n1,a\n2,b\n3,c\n4,d\n", encoding="utf-8")
    meta = upload(client, source).json()
    job = _start(client, {"action": "table_split", "file_ids": [meta["id"]], "output_format": "csv",
                          "has_header": True, "row_ranges": [[1, 2], [3, 4]]})
    archive = zipfile.ZipFile(io.BytesIO(_result_bytes(client, job)))
    try:
        assert archive.namelist() == ["rows-1-2.csv", "rows-3-4.csv"]
        assert archive.read("rows-1-2.csv").decode("utf-8-sig").splitlines() == ["id,value", "1,a", "2,b"]
        assert archive.read("rows-3-4.csv").decode("utf-8-sig").splitlines() == ["id,value", "3,c", "4,d"]
    finally:
        archive.close()


@pytest.mark.parametrize("target", ["ods", "xls"])
def test_table_merge_writes_other_real_workbook_formats(client, tmp_path, target):
    from app.processors.spreadsheet import odsio, xlsio

    one, two = tmp_path / "one.csv", tmp_path / "two.tsv"
    one.write_text("key\nA\n", encoding="utf-8")
    two.write_text("key\nB\n", encoding="utf-8")
    first, second = upload(client, one).json(), upload(client, two).json()
    job = _start(client, {"action": "table_merge", "file_ids": [first["id"], second["id"]], "output_format": target})
    path = tmp_path / f"merged.{target}"
    path.write_bytes(_result_bytes(client, job))
    if target == "ods":
        workbook = odsio.read(path, streaming=False)
    else:
        workbook = xlsio.read(path)
    try:
        assert [[cell.value if cell else None for cell in row] for row in workbook.sheets[0].rows()] == [["key"], ["A"], ["B"]]
    finally:
        workbook.close()


def test_table_merge_rejects_mismatched_headers_without_creating_false_success(client, tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.tsv"
    a.write_text("id,name\n1,A\n", encoding="utf-8")
    b.write_text("name\tid\nB\t2\n", encoding="utf-8")
    first, second = upload(client, a).json(), upload(client, b).json()
    job = _start(client, {"action": "table_merge", "file_ids": [first["id"], second["id"]], "output_format": "xlsx"})
    assert job["state"] == "error"
    assert job["error"]["code"] == "organize_headers_mismatch"


def test_mismatched_headers_can_be_inspected_and_unioned_when_confirmed(client, tmp_path):
    a, b = tmp_path / "people.csv", tmp_path / "departments.tsv"
    a.write_text("id,name\n1,Alice\n", encoding="utf-8")
    b.write_text("id\tdepartment\n2\tSales\n", encoding="utf-8")
    first, second = upload(client, a).json(), upload(client, b).json()
    ids = [first["id"], second["id"]]
    inspection = client.post("/api/organize/inspect", json={"file_ids": ids, "output_format": "xlsx"})
    assert inspection.status_code == 200
    assert inspection.json()["header_mismatch"] is True
    assert [table["columns"] for table in inspection.json()["tables"]] == [["id", "name"], ["id", "department"]]

    job = _start(client, {"action": "table_merge", "file_ids": ids, "output_format": "xlsx",
                          "allow_mismatched_headers": True, "blank_separator": True})
    book = openpyxl.load_workbook(io.BytesIO(_result_bytes(client, job)), data_only=True)
    try:
        assert list(book.active.values) == [
            ("id", "name", "department"), (1, "Alice", None), (None, None, None), (2, None, "Sales")]
    finally:
        book.close()


def test_tables_with_different_headers_can_be_placed_side_by_side(client, tmp_path):
    a, b = tmp_path / "left.csv", tmp_path / "right.tsv"
    a.write_text("id,name\n1,Alice\n2,Bob\n", encoding="utf-8")
    b.write_text("product\tqty\nBook\t3\n", encoding="utf-8")
    first, second = upload(client, a).json(), upload(client, b).json()
    job = _start(client, {"action": "table_merge", "file_ids": [first["id"], second["id"]],
                          "output_format": "xlsx", "merge_axis": "columns", "blank_separator": True,
                          "allow_mismatched_headers": True})
    book = openpyxl.load_workbook(io.BytesIO(_result_bytes(client, job)), data_only=True)
    try:
        assert list(book.active.values) == [
            ("id", "name", None, "product", "qty"), (1, "Alice", None, "Book", 3),
            (2, "Bob", None, None, None)]
    finally:
        book.close()


def test_merge_does_not_silently_drop_values_wider_than_header(client, tmp_path):
    a, b = tmp_path / "normal.csv", tmp_path / "ragged.tsv"
    a.write_text("id,name\n1,Alice\n", encoding="utf-8")
    b.write_text("id\tname\n2\tBob\tunexpected\n", encoding="utf-8")
    first, second = upload(client, a).json(), upload(client, b).json()
    job = _start(client, {"action": "table_merge", "file_ids": [first["id"], second["id"]],
                          "output_format": "xlsx"})
    assert job["state"] == "error"
    assert job["error"]["code"] == "table_row_width_mismatch"


def test_detects_tables_separated_by_blank_rows_and_columns(client, tmp_path):
    path = tmp_path / "mixed.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["id", "name", None, "sku", "price"])
    sheet.append([1, "Alice", None, "A-1", 10])
    sheet.append([2, "Bob", None, "B-1", 20])
    sheet.append([])
    sheet.append(["month", "total"])
    sheet.append(["Jan", 100])
    book.save(path)
    meta = upload(client, path).json()

    job = _start(client, {"action": "table_regions", "file_ids": [meta["id"]], "output_format": "xlsx",
                          "region_output": "sheets"})
    result = openpyxl.load_workbook(io.BytesIO(_result_bytes(client, job)), data_only=True)
    try:
        assert len(result.sheetnames) == 3
        assert list(result.worksheets[0].values) == [("id", "name"), (1, "Alice"), (2, "Bob")]
        assert list(result.worksheets[1].values) == [("sku", "price"), ("A-1", 10), ("B-1", 20)]
        assert list(result.worksheets[2].values) == [("month", "total"), ("Jan", 100)]
    finally:
        result.close()


def test_detected_tables_can_be_exported_as_separate_workbook_files(client, tmp_path):
    path = tmp_path / "summary.csv"
    path.write_text("city,total\nRabat,5\n\nitem,count\nPens,8\n", encoding="utf-8")
    meta = upload(client, path).json()
    job = _start(client, {"action": "table_regions", "file_ids": [meta["id"]], "output_format": "xlsx",
                          "region_output": "files"})
    archive = zipfile.ZipFile(io.BytesIO(_result_bytes(client, job)))
    try:
        assert archive.namelist() == ["summary-Sheet1-Table1.xlsx", "summary-Sheet1-Table2.xlsx"]
        first = openpyxl.load_workbook(io.BytesIO(archive.read(archive.namelist()[0])), data_only=True)
        second = openpyxl.load_workbook(io.BytesIO(archive.read(archive.namelist()[1])), data_only=True)
        try:
            assert list(first.active.values) == [("city", "total"), ("Rabat", 5)]
            assert list(second.active.values) == [("item", "count"), ("Pens", 8)]
        finally:
            first.close()
            second.close()
    finally:
        archive.close()


def test_spreadsheet_organization_rejects_pdf_mixed_into_table_operation(client, tmp_path, samples):
    csv = tmp_path / "data.csv"
    csv.write_text("id\n1\n", encoding="utf-8")
    table, pdf = upload(client, csv).json(), upload(client, samples / "doc.pdf").json()
    response = client.post("/api/organize", json={"action": "table_sheets", "file_ids": [table["id"], pdf["id"]],
                                                  "output_format": "xlsx"})
    assert response.status_code == 415


def test_spreadsheet_organization_schema_requires_output_and_row_ranges(client):
    missing_output = client.post("/api/organize", json={"action": "table_sheets", "file_ids": ["0" * 32]})
    assert missing_output.status_code == 422
    missing_ranges = client.post("/api/organize", json={"action": "table_split", "file_ids": ["0" * 32], "output_format": "xlsx"})
    assert missing_ranges.status_code == 422


def test_removed_tools_are_no_longer_exposed_by_the_api(client):
    assert client.get("/api/privacy").status_code == 404
    assert client.get(f"/api/files/{'0' * 32}/analysis").status_code == 404
    assert client.post("/api/workflow", json={}).status_code == 404
    assert client.post("/api/repair", json={}).status_code == 404


def test_split_never_silently_drops_rows_after_the_last_range(client, tmp_path):
    source = tmp_path / "data.csv"
    source.write_text("id,value\n" + "".join(f"{n},v{n}\n" for n in range(1, 11)), encoding="utf-8")
    meta = upload(client, source).json()
    job = _start(client, {"action": "table_split", "file_ids": [meta["id"]], "output_format": "csv",
                          "has_header": True, "row_ranges": [[1, 4]]})
    archive = zipfile.ZipFile(io.BytesIO(_result_bytes(client, job)))
    try:
        assert archive.namelist() == ["rows-1-4.csv"]
        assert archive.read("rows-1-4.csv").decode("utf-8-sig").splitlines() == ["id,value", "1,v1", "2,v2", "3,v3", "4,v4"]
    finally:
        archive.close()
    assert "rows_outside_ranges" in job["result"]["warnings"]
    assert job["result"]["details"]["rows"] == 10
    assert job["result"]["details"]["excluded_rows"] == 6


def test_split_warns_for_rows_skipped_inside_a_gap_between_ranges(client, tmp_path):
    source = tmp_path / "gap.csv"
    source.write_text("id\n1\n2\n3\n4\n5\n6\n", encoding="utf-8")
    meta = upload(client, source).json()
    job = _start(client, {"action": "table_split", "file_ids": [meta["id"]], "output_format": "csv",
                          "has_header": True, "row_ranges": [[1, 2], [5, 6]]})
    archive = zipfile.ZipFile(io.BytesIO(_result_bytes(client, job)))
    try:
        assert archive.namelist() == ["rows-1-2.csv", "rows-5-6.csv"]
    finally:
        archive.close()
    assert "rows_outside_ranges" in job["result"]["warnings"]
    assert job["result"]["details"]["excluded_rows"] == 2


def test_split_full_coverage_stays_warning_free(client, tmp_path):
    source = tmp_path / "full.csv"
    source.write_text("id\n1\n2\n3\n", encoding="utf-8")
    meta = upload(client, source).json()
    job = _start(client, {"action": "table_split", "file_ids": [meta["id"]], "output_format": "csv",
                          "has_header": True, "row_ranges": [[1, 3]]})
    archive = zipfile.ZipFile(io.BytesIO(_result_bytes(client, job)))
    try:
        assert archive.namelist() == ["rows-1-3.csv"]
    finally:
        archive.close()
    assert "rows_outside_ranges" not in job["result"]["warnings"]
    assert job["result"]["details"]["excluded_rows"] == 0
