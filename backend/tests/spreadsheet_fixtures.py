"""Builders for spreadsheet test files. xlsx/xls are created with the independent openpyxl/xlwt libraries,
ods through LibreOffice when it is installed (tests that need it are skipped otherwise)."""
import datetime as dt
import shutil
import subprocess
from pathlib import Path

import openpyxl
import xlwt
from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import Table, TableCell, TableRow
from odf.text import P
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

LO = shutil.which("soffice")
DATE = dt.date(2024, 3, 15)
STAMP = dt.datetime(2024, 3, 15, 13, 45, 30)
TRICKY = 'a,"b"\nc;d'


def build_xlsx(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ventes"
    thin = Side("thin", color="000000")
    for c, h in enumerate(["Produit", "Qté", "Prix", "Remise", "Date"], start=1):
        cell = ws.cell(1, c, h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="222222")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
    rows = [("Zellige é à ç", 3, 12.5, 0.15, DATE), ("Marbre مرحبا", 2, 40.25, 0.0, STAMP), (TRICKY, 0, 1e-5, 0.5, None), ("00123", 7, 1234567.891, 1.0, DATE)]
    for r, (a, b, c, d, e) in enumerate(rows, start=2):
        ws.cell(r, 1, a).data_type = "s"
        ws.cell(r, 2, b)
        ws.cell(r, 3, c).number_format = "#,##0.00"
        ws.cell(r, 4, d).number_format = "0%"
        if e is not None:
            ws.cell(r, 5, e).number_format = "dd/mm/yyyy" if e == DATE else "yyyy-mm-dd hh:mm:ss"
    ws["F1"] = "Actif"
    ws["F2"] = True
    ws["F3"] = False
    ws["A8"] = "Fusion"
    ws["A8"].fill = PatternFill("solid", fgColor="CCCCCC")
    ws["A8"].alignment = Alignment(horizontal="right", vertical="top", wrap_text=True)
    ws["A8"].border = Border(left=Side("medium", color="000000"), top=Side("dashed", color="000000"))
    ws["A8"].font = Font(italic=True, bold=True)
    ws.merge_cells("A8:B9")
    ws["G1"] = "Total"
    ws["G2"] = "=B2*C2"
    ws["G3"] = "=SUM(B2:B5)"
    ws["G4"] = '=IF(B3>1,"oui,non","x")'
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["C"].width = 14
    ws.row_dimensions[1].height = 30
    s2 = wb.create_sheet("Résumé")
    s2["A1"] = "Somme"
    s2["B1"] = "=SUM(Ventes!B2:B5)"
    s2["A2"] = "Texte"
    s2["B2"] = "=Ventes!A2"
    wb.save(path)
    return path


def build_xls(path: Path) -> Path:
    wb = xlwt.Workbook(encoding="utf-8")
    ws = wb.add_sheet("Ventes")
    bold = xlwt.easyxf("font: bold on, colour white; pattern: pattern solid, fore_colour black; align: horiz center; borders: left thin, right thin, top thin, bottom thin")
    for c, h in enumerate(["Produit", "Qté", "Prix", "Remise", "Date"]):
        ws.write(0, c, h, bold)
    ws.write(1, 0, "Zellige é à ç")
    ws.write(1, 1, 3)
    ws.write(1, 2, 12.5, xlwt.easyxf(num_format_str="#,##0.00"))
    ws.write(1, 3, 0.15, xlwt.easyxf(num_format_str="0%"))
    ws.write(1, 4, DATE, xlwt.easyxf(num_format_str="DD/MM/YYYY"))
    ws.write(2, 0, "Marbre مرحبا")
    ws.write(2, 1, 2)
    ws.write(2, 5, True)
    ws.write_merge(5, 6, 0, 1, "Fusion", xlwt.easyxf("font: italic on; align: horiz right, vert top, wrap on; borders: left medium"))
    ws.col(0).width = 24 * 256
    ws.row(0).height_mismatch = True
    ws.row(0).height = 30 * 20
    ws.write(3, 1, xlwt.Formula("B2*2"))
    wb.add_sheet("Résumé").write(0, 0, "Autre")
    wb.save(str(path))
    return path


def build_ods(path: Path) -> Path:
    """Create a compact independent ODS fixture without requiring LibreOffice."""
    doc = OpenDocumentSpreadsheet()
    table = Table(name="Ventes")
    rows = [
        [("Produit", "string"), ("Qté", "string"), ("Prix", "string"), ("Actif", "string"), ("Date", "string")],
        [("Zellige é à ç", "string"), (3, "float"), (12.5, "float"), (True, "boolean"), ("2024-03-15", "string")],
        [("Marbre مرحبا", "string"), (2, "float"), (40.25, "float"), (False, "boolean"), ("2024-03-16", "string")],
        [(TRICKY, "string"), (0, "float"), (0.00001, "float"), (True, "boolean"), ("", "string")],
    ]
    for values in rows:
        row = TableRow()
        for value, kind in values:
            attrs = {"valuetype": kind}
            if kind == "string":
                cell = TableCell(**attrs)
                cell.addElement(P(text=str(value)))
            elif kind == "float":
                cell = TableCell(**attrs, value=float(value))
            else:
                cell = TableCell(**attrs, booleanvalue=bool(value))
            row.addElement(cell)
        table.addElement(row)
    doc.spreadsheet.addElement(table)
    doc.save(str(path))
    return path


def lo_convert(src: Path, fmt: str, outdir: Path) -> Path | None:
    if not LO:
        return None
    outdir.mkdir(exist_ok=True)
    subprocess.run([LO, "--headless", "--convert-to", fmt, "--outdir", str(outdir), str(src)], capture_output=True, timeout=180,
                   env={"HOME": str(outdir), "PATH": "/usr/bin:/bin"})
    target = outdir / (src.stem + "." + fmt.split(":")[0])
    return target if target.exists() else None
