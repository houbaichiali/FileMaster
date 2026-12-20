"""Combine, separate and split uploaded spreadsheets through the neutral workbook model."""
from __future__ import annotations

import itertools
import csv
import shutil
import zipfile
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.formats import MIME, kind_of
from app.core.security import safe_stem, sanitize_filename
from app.services.jobs import Job
from app.utils import storage
from . import convert, csvio, odsio, xlsio, xlsxio
from .model import Cell, Sheet, Workbook, safe_sheet_name

_TABLE_FORMATS = {"csv", "tsv", "xls", "xlsx", "ods"}


def _open(meta: dict, target: str) -> Workbook:
    if meta["kind"] != "spreadsheet" or meta["format"] not in _TABLE_FORMATS:
        raise AppError("organize_spreadsheet_required", 415)
    return convert._read(storage.source_path(meta), meta["format"], target)


def _rows(meta: dict, target: str, sheet_index: int = 0):
    """Open one source at a time so combining many tables does not pin every workbook in memory."""
    book = _open(meta, target)
    try:
        if sheet_index >= len(book.sheets):
            raise AppError("invalid_spreadsheet", 422)
        yield from book.sheets[sheet_index].rows()
    finally:
        book.close()


def _plain(row: list, workbook: Workbook, *, keep_style: bool = False) -> list:
    result = []
    for cell in row:
        if cell is None:
            result.append(None)
            continue
        if cell.formula is not None:
            workbook.warn("formulas_dropped")
            if cell.value is None:
                workbook.warn("cached_values_missing")
        style = cell.style if keep_style else None
        result.append(Cell(cell.value, style=style))
    return result


def _write(book: Workbook, path: Path, fmt: str) -> dict:
    if fmt in ("csv", "tsv"):
        return csvio.write(book, path, fmt)
    if fmt == "xlsx":
        return xlsxio.write(book, path)
    if fmt == "xls":
        return xlsio.write(book, path)
    if fmt == "ods":
        return odsio.write(book, path)
    raise AppError("invalid_output_format", 422)


def _result(out: Path, fmt: str, filename: str, original_size: int, details: dict,
            warnings: list[str] | None = None) -> dict:
    is_zip = fmt == "zip"
    return {"kind": "archive" if is_zip else (kind_of(fmt) or "document"), "compressible": False,
            "warnings": warnings or [], "filename": filename, "original_name": filename, "format": fmt,
            "mime": MIME[fmt], "size": out.stat().st_size, "original_size": original_size,
            "saved_bytes": original_size - out.stat().st_size,
            "saved_percent": round((original_size - out.stat().st_size) / original_size * 100, 1) if original_size else 0.0,
            "previewable": fmt == "pdf", "details": details}


def _first_row(meta: dict, target: str) -> tuple[list, int]:
    book = _open(meta, target)
    try:
        if len(book.sheets) != 1:
            raise AppError("organize_one_table_per_file", 422)
        first = next(iter(book.sheets[0].rows()), [])
        return first, len(book.sheets)
    finally:
        book.close()


def _header_names(row: list) -> list[str]:
    names = []
    used: dict[str, int] = {}
    for index, cell in enumerate(row):
        value = str(cell.value if cell and cell.value is not None else "").strip()
        label = value or f"Column {index + 1}"
        base = value.casefold() or f"__column_{index + 1}"
        duplicate = used.get(base, 0) + 1
        used[base] = duplicate
        names.append((f"{base}\0{duplicate}", label))
    return names


def inspect_merge(metas: list[dict], fmt: str, has_header: bool = True) -> dict:
    """Read headers only, so the UI can ask before accepting a mismatched-schema merge."""
    tables = []
    keys = []
    for meta in metas:
        first, sheets = _first_row(meta, fmt)
        columns = _header_names(first) if has_header else []
        keys.append([key for key, _ in columns])
        tables.append({"filename": meta["original_name"], "sheets": sheets,
                       "columns": [label for _, label in columns]})
    mismatch = bool(keys and any(header != keys[0] for header in keys[1:]))
    return {"header_mismatch": mismatch, "tables": tables}


def _merge(job: Job, metas: list[dict], fmt: str, has_header: bool, out: Path,
           axis: str = "rows", blank_separator: bool = False,
           allow_mismatched_headers: bool = False) -> tuple[Path, dict]:
    source_headers = []
    source_widths = []
    for meta in metas:
        first, _ = _first_row(meta, fmt)
        source_widths.append(len(first))
        source_headers.append(_header_names(first) if has_header else [])
    mismatch = has_header and any(headers != source_headers[0] for headers in source_headers[1:])
    if mismatch and not allow_mismatched_headers:
        raise AppError("organize_headers_mismatch", 422,
                       headers=[[label for _, label in headers] for headers in source_headers])

    max_rows = 65_536 if fmt == "xls" else 1_048_576
    max_cols = 256 if fmt == "xls" else 16_384

    def rowwise():
        # A schema union retains all named columns when sources differ.
        union: list[tuple[str, str]] = []
        lookup: dict[str, int] = {}
        per_source: list[list[int]] = []
        for headers in source_headers:
            mapping = []
            for key, label in headers:
                if key not in lookup:
                    lookup[key] = len(union)
                    union.append((key, label))
                mapping.append(lookup[key])
            per_source.append(mapping)
        if has_header:
            if len(union) > max_cols:
                raise AppError("too_many_columns", 422, max=max_cols)
            yield [Cell(label) for _, label in union]

        total = 1 if has_header else 0
        for index, meta in enumerate(metas):
            rows = _rows(meta, fmt)
            if has_header:
                next(rows, None)
            try:
                for row in rows:
                    total += 1
                    if total > max_rows:
                        raise AppError("too_many_rows", 422, max=max_rows)
                    plain = _plain(row, book)
                    if has_header:
                        if len(plain) > len(per_source[index]):
                            raise AppError("table_row_width_mismatch", 422, filename=meta["original_name"])
                        aligned = [None] * len(union)
                        for source_col, dest_col in enumerate(per_source[index]):
                            if source_col < len(plain):
                                aligned[dest_col] = plain[source_col]
                        yield aligned
                    else:
                        if len(plain) > max_cols:
                            raise AppError("too_many_columns", 422, max=max_cols)
                        yield plain
            finally:
                close = getattr(rows, "close", None)
                if close:
                    close()
            if blank_separator and index < len(metas) - 1:
                total += 1
                if total > max_rows:
                    raise AppError("too_many_rows", 422, max=max_rows)
                yield []
            job.set_progress(0.85 * (index + 1) / len(metas))

    def columnwise():
        streams = [_rows(meta, fmt) for meta in metas]
        total = 0
        try:
            for rows in itertools.zip_longest(*streams, fillvalue=None):
                total += 1
                if total > max_rows:
                    raise AppError("too_many_rows", 422, max=max_rows)
                combined = []
                for index, row in enumerate(rows):
                    if index and blank_separator:
                        combined.append(None)
                    if row is None:
                        combined.extend([None] * source_widths[index])
                    else:
                        values = _plain(row, book)
                        if len(values) > source_widths[index]:
                            raise AppError("table_row_width_mismatch", 422,
                                           filename=metas[index]["original_name"])
                        combined.extend(values[:source_widths[index]])
                        combined.extend([None] * max(0, source_widths[index] - len(values)))
                if len(combined) > max_cols:
                    raise AppError("too_many_columns", 422, max=max_cols)
                yield combined
        finally:
            for stream in streams:
                close = getattr(stream, "close", None)
                if close:
                    close()

    rows_factory = rowwise if axis == "rows" else columnwise
    book = Workbook([Sheet("Combined", rows_factory)], rich=False, mode="streaming")
    if any(meta["format"] not in ("csv", "tsv") for meta in metas):
        book.warn("organization_formatting_dropped")
    try:
        details = _write(book, out, fmt)
        result_path = details.pop("_output", out)
        result_fmt = details.pop("_format", fmt)
        warnings = list(book.warnings)
        warnings.extend(details.pop("warnings", []))
        return result_path, _result(result_path, result_fmt, f"organized-table.{result_fmt}",
            sum(int(m["size"]) for m in metas), {**details, "merge_axis": axis, "headers_mismatch": mismatch},
            list(dict.fromkeys(warnings)))
    finally:
        book.close()


def _separate(job: Job, metas: list[dict], fmt: str, out: Path) -> tuple[Path, dict]:
    names: set[str] = set()
    sheet_specs: list[tuple[dict, int, str]] = []
    for meta in metas:
        book = _open(meta, fmt)
        try:
            for index, sheet in enumerate(book.sheets):
                base = f"{safe_stem(meta['original_name'])}-{sheet.name}"
                sheet_specs.append((meta, index, safe_sheet_name(base, names)))
        finally:
            book.close()
    if not sheet_specs:
        raise AppError("invalid_spreadsheet", 422)

    rich = fmt not in ("csv", "tsv") and all(meta["format"] not in ("csv", "tsv") and
               int(meta["size"]) <= get_settings().spreadsheet_stream_mb * 1024 * 1024
               for meta, _, _ in sheet_specs)
    warnings: list[str] = []
    sheets = [Sheet(name, lambda meta=meta, index=index: _rows(meta, fmt, index))
              for meta, index, name in sheet_specs]
    book = Workbook(sheets, rich=rich, mode="full" if rich else "streaming")
    if not rich and any(meta["format"] not in ("csv", "tsv") for meta in metas):
        warnings.append("organization_formatting_dropped")
    job.set_progress(0.2)
    try:
        if fmt not in ("csv", "tsv"):
            details = _write(book, out, fmt)
            result_path = details.pop("_output", out)
            result_fmt = details.pop("_format", fmt)
            job.set_progress(0.9)
            return result_path, _result(result_path, result_fmt, f"organized-tables.{result_fmt}",
                sum(int(m["size"]) for m in metas), details, warnings)

        with zipfile.ZipFile(out.with_suffix(".zip"), "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for index, (sheet, (meta, _, _)) in enumerate(zip(sheets, sheet_specs)):
                part = out.parent / f"organized-sheet-{index + 1}.{fmt}"
                single = Workbook([], rich=False, mode="streaming")

                def csv_rows(source=sheet.rows, owner=single):
                    for row in source():
                        yield _plain(row, owner)

                single.sheets = [Sheet(sheet.name, csv_rows)]
                try:
                    _write(single, part, fmt)
                    warnings.extend(single.warnings)
                    archive.write(part, arcname=f"{sanitize_filename(sheet.name)}.{fmt}")
                finally:
                    single.close()
                    part.unlink(missing_ok=True)
                job.set_progress(0.2 + 0.7 * (index + 1) / len(sheets))
        result_path = out.with_suffix(".zip")
        return result_path, _result(result_path, "zip", "organized-tables.zip", sum(int(m["size"]) for m in metas),
            {"files": len(sheets), "sheets": len(sheets), "output_format": fmt}, warnings)
    finally:
        book.close()


def _separate_files(job: Job, metas: list[dict], fmt: str, out: Path) -> tuple[Path, dict]:
    sheet_specs: list[tuple[dict, int, str]] = []
    for meta in metas:
        book = _open(meta, fmt)
        try:
            for index, sheet in enumerate(book.sheets):
                sheet_specs.append((meta, index, sheet.name))
        finally:
            book.close()
    if not sheet_specs:
        raise AppError("invalid_spreadsheet", 422)

    preserve_styles = fmt not in ("csv", "tsv")
    rich = preserve_styles and all(meta["format"] not in ("csv", "tsv") and
        int(meta["size"]) <= get_settings().spreadsheet_stream_mb * 1024 * 1024
        for meta, _, _ in sheet_specs)
    warnings: set[str] = set()
    if not rich and any(meta["format"] not in ("csv", "tsv") for meta, _, _ in sheet_specs):
        warnings.add("organization_formatting_dropped")

    archive_path = out.with_suffix(".zip")
    used_names: set[str] = set()
    parts: list[tuple[Path, str]] = []
    try:
        for index, (meta, sheet_index, sheet_name) in enumerate(sheet_specs, 1):
            name = sanitize_filename(f"{safe_stem(meta['original_name'])}-{sheet_name}")
            base = name
            suffix = 2
            while name.casefold() in used_names:
                name = f"{base}-{suffix}"
                suffix += 1
            used_names.add(name.casefold())
            part = out.parent / f"organized-sheet-file-{index}.{fmt}"
            if fmt in ("csv", "tsv"):
                book = Workbook([], rich=False, mode="streaming")

                def values(m=meta, i=sheet_index, owner=book):
                    for row in _rows(m, fmt, i):
                        yield _plain(row, owner)

                book.sheets = [Sheet("Data", values)]
            else:
                book = Workbook([Sheet(safe_sheet_name(sheet_name, set()),
                                       lambda m=meta, i=sheet_index: _rows(m, fmt, i))],
                                rich=rich, mode="full" if rich else "streaming")
            try:
                _write(book, part, fmt)
                warnings.update(book.warnings)
            finally:
                book.close()
            parts.append((part, f"{name}.{fmt}"))
            job.set_progress(0.8 * index / len(sheet_specs))

        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for part, arcname in parts:
                archive.write(part, arcname=arcname)
        return archive_path, _result(archive_path, "zip", "organized-sheet-files.zip",
            sum(int(meta["size"]) for meta in metas),
            {"files": len(parts), "sheets": len(parts), "output_format": fmt}, sorted(warnings))
    finally:
        for part, _ in parts:
            part.unlink(missing_ok=True)


def _cell_has_data(cell) -> bool:
    return cell is not None and (cell.value not in (None, "") or cell.formula is not None)


def _detect_regions(meta: dict, fmt: str, sheet_index: int, sheet_name: str):
    """Detect tables split by fully blank rows or columns, using bounded-memory streaming passes."""
    occupied_columns: set[int] = set()
    for row in _rows(meta, fmt, sheet_index):
        occupied_columns.update(index for index, cell in enumerate(row) if _cell_has_data(cell))
    if not occupied_columns:
        return []

    bands: list[tuple[int, int]] = []
    sorted_columns = sorted(occupied_columns)
    start = previous = sorted_columns[0]
    for column in sorted_columns[1:]:
        if column > previous + 1:
            bands.append((start, previous + 1))
            start = column
        previous = column
    bands.append((start, previous + 1))

    regions = []
    for col_start, col_end in bands:
        row_start = None
        row_end = None
        for row_number, row in enumerate(_rows(meta, fmt, sheet_index), 1):
            populated = any(_cell_has_data(cell) for cell in row[col_start:col_end])
            if populated:
                if row_start is None:
                    row_start = row_number
                row_end = row_number
            elif row_start is not None:
                regions.append((meta, sheet_index, sheet_name, row_start, row_end, col_start, col_end))
                row_start = row_end = None
        if row_start is not None:
            regions.append((meta, sheet_index, sheet_name, row_start, row_end, col_start, col_end))
    return regions


def _region_rows(spec, fmt: str, owner: Workbook):
    meta, sheet_index, _, row_start, row_end, col_start, col_end = spec
    for row_number, row in enumerate(_rows(meta, fmt, sheet_index), 1):
        if row_number > row_end:
            break
        if row_number >= row_start:
            yield _plain(row[col_start:col_end], owner)


def _detect_and_separate(job: Job, metas: list[dict], fmt: str, out: Path,
                         output: str) -> tuple[Path, dict]:
    specs = []
    for meta in metas:
        source = _open(meta, fmt)
        try:
            for sheet_index, sheet in enumerate(source.sheets):
                detected = _detect_regions(meta, fmt, sheet_index, sheet.name)
                detected.sort(key=lambda item: (item[3], item[5]))
                specs.extend(detected)
        finally:
            source.close()
        job.set_progress(0.15 * (len(specs) / max(1, len(metas))))
    if not specs:
        raise AppError("no_tables_detected", 422)

    warnings = []
    if any(meta["format"] not in ("csv", "tsv") for meta in metas):
        warnings.append("organization_formatting_dropped")
    make_files = output == "files" or fmt in ("csv", "tsv")
    if not make_files:
        used_names: set[str] = set()
        sheets = []
        for index, spec in enumerate(specs, 1):
            meta, _, sheet_name, _, _, _, _ = spec
            name = safe_sheet_name(f"{safe_stem(meta['original_name'])}-{sheet_name}-Table{index}", used_names)
            sheets.append(Sheet(name, lambda item=spec: _region_rows(item, fmt, book)))
        book = Workbook(sheets, rich=False, mode="streaming")
        try:
            details = _write(book, out, fmt)
            result_path = details.pop("_output", out)
            result_fmt = details.pop("_format", fmt)
            warnings.extend(book.warnings)
            warnings.extend(details.pop("warnings", []))
            return result_path, _result(result_path, result_fmt, f"organized-regions.{result_fmt}",
                sum(int(meta["size"]) for meta in metas),
                {**details, "tables": len(specs), "output_format": fmt,
                 "destination": "sheets" if output == "sheets" else "files"},
                list(dict.fromkeys(warnings)))
        finally:
            book.close()

    archive_path = out.with_suffix(".zip")
    parts = []
    used_names: set[str] = set()
    try:
        for index, spec in enumerate(specs, 1):
            meta, _, sheet_name, _, _, _, _ = spec
            stem = safe_sheet_name(f"{safe_stem(meta['original_name'])}-{sheet_name}-Table{index}", used_names)
            part = out.parent / f"detected-table-{index}.{fmt}"
            single = Workbook([], rich=False, mode="streaming")
            single.sheets = [Sheet("Table", lambda item=spec, owner=single: _region_rows(item, fmt, owner))]
            try:
                _write(single, part, fmt)
                warnings.extend(single.warnings)
            finally:
                single.close()
            parts.append((part, f"{sanitize_filename(stem)}.{fmt}"))
            job.set_progress(0.15 + 0.8 * index / len(specs))
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for part, name in parts:
                archive.write(part, arcname=name)
        return archive_path, _result(archive_path, "zip", "organized-detected-tables.zip",
            sum(int(meta["size"]) for meta in metas),
            {"tables": len(specs), "files": len(parts), "output_format": fmt,
             "destination": "files" if output == "files" else "zip_required_for_flat_format"},
            list(dict.fromkeys(warnings)))
    finally:
        for part, _ in parts:
            part.unlink(missing_ok=True)


def _split(job: Job, meta: dict, fmt: str, ranges: list[tuple[int, int]], has_header: bool,
           out: Path) -> tuple[Path, dict]:
    prev_end = 0
    for start, end in ranges:
        if start <= prev_end:
            raise AppError("invalid_row_ranges", 422)
        prev_end = end

    spool_paths = [out.parent / f"table-split-spool-{i}.csv" for i in range(len(ranges))]
    handles = [open(path, "w", encoding="utf-8-sig", newline="") for path in spool_paths]
    writers = [csv.writer(handle, lineterminator="\r\n") for handle in handles]
    warnings: set[str] = set()
    data_count = 0
    source = iter(_rows(meta, fmt))
    try:
        first = next(source, None)
        if has_header and first is not None:
            values = _row_values(first, warnings)
            for writer in writers:
                writer.writerow(values)
        elif not has_header and first is not None:
            source = itertools.chain((first,), source)

        max_end = ranges[-1][1]
        range_index = 0
        excluded = 0
        for data_count, row in enumerate(source, 1):
            while range_index < len(ranges) and data_count > ranges[range_index][1]:
                range_index += 1
            if range_index < len(ranges) and ranges[range_index][0] <= data_count <= ranges[range_index][1]:
                writers[range_index].writerow(_row_values(row, warnings))
            else:
                excluded += 1
        if data_count < max_end or any(end > data_count for _, end in ranges):
            raise AppError("invalid_row_ranges", 422)
        if excluded:
            warnings.add("rows_outside_ranges")
    finally:
        for handle in handles:
            handle.close()
        close = getattr(source, "close", None)
        if close:
            close()

    if meta["format"] not in ("csv", "tsv"):
        warnings.add("organization_formatting_dropped")
    part_paths: list[tuple[Path, str]] = []
    try:
        for part_no, ((start, end), spool) in enumerate(zip(ranges, spool_paths), 1):
            part = out.parent / f"organized-part-{part_no}.{fmt}"
            if fmt == "csv":
                shutil.copyfile(spool, part)
            else:
                workbook = csvio.read(spool, "csv")
                try:
                    details = _write(workbook, part, fmt)
                    if details.get("_output") or details.get("_format"):
                        raise AppError("invalid_output_format", 422)
                    warnings.update(workbook.warnings)
                    warnings.update(details.get("warnings", []))
                finally:
                    workbook.close()
            part_paths.append((part, f"rows-{start}-{end}.{fmt}"))
            job.set_progress(0.45 + 0.4 * part_no / len(ranges))

        archive_path = out.with_suffix(".zip")
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for part, name in part_paths:
                archive.write(part, arcname=name)
        return archive_path, _result(archive_path, "zip", "organized-table-parts.zip", int(meta["size"]),
            {"files": len(ranges), "rows": data_count, "excluded_rows": excluded,
             "output_format": fmt}, sorted(warnings))
    finally:
        for path in spool_paths:
            path.unlink(missing_ok=True)
        for part, _ in part_paths:
            part.unlink(missing_ok=True)


def _row_values(row: list, warnings: set[str]) -> list[str]:
    values = []
    for cell in row:
        if cell is None:
            values.append("")
        else:
            if cell.formula is not None:
                warnings.add("formulas_dropped")
                if cell.value is None:
                    warnings.add("cached_values_missing")
            values.append(csvio.text_of(cell.value))
    return values


def run(job: Job, metas: list[dict], action: str, output_format: str | None = None,
        has_header: bool = True, row_ranges: list[tuple[int, int]] | None = None,
        merge_axis: str = "rows", blank_separator: bool = False,
        allow_mismatched_headers: bool = False, region_output: str = "sheets") -> tuple[Path, dict]:
    out = storage.dir_for(job.id, create=True) / f"organized-table.{output_format or 'xlsx'}"
    if action == "table_merge":
        if len(metas) < 2:
            raise AppError("organize_multiple_spreadsheets_required", 422)
        return _merge(job, metas, output_format or "xlsx", has_header, out, merge_axis,
                      blank_separator, allow_mismatched_headers)
    if action == "table_sheets":
        return _separate(job, metas, output_format or "xlsx", out)
    if action == "table_sheet_files":
        return _separate_files(job, metas, output_format or "xlsx", out)
    if action == "table_split":
        if len(metas) != 1 or not row_ranges:
            raise AppError("invalid_organize_inputs", 422)
        return _split(job, metas[0], output_format or "xlsx", row_ranges, has_header, out)
    if action == "table_regions":
        return _detect_and_separate(job, metas, output_format or "xlsx", out, region_output)
    raise AppError("invalid_organize_action", 422)
