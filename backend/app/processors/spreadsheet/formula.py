"""Translate formulas between Excel syntax (A1, comma separators) and OpenDocument "of:" syntax."""
import re

_STRING = re.compile(r'"(?:[^"]|"")*"')
_SHEET = r"(?:(?:'(?:[^']|'')+'|[A-Za-z_][\w\.]*)!)?"
_CELL = r"\$?[A-Za-z]{1,3}\$?\d+"
_XL_REF = re.compile(rf"(?<![\w\.]){_SHEET}{_CELL}(?::{_CELL})?(?![\w\(])")
_ODS_REF = re.compile(r"\[(\$?(?:'(?:[^']|'')+'|[^\.\]\s']+))?\.(\$?[A-Za-z]{1,3}\$?\d+)(?::\.?(\$?[A-Za-z]{1,3}\$?\d+))?\]")


def _pieces(formula: str):
    """Yield (is_string_literal, text) so string literals are never rewritten."""
    pos = 0
    for m in _STRING.finditer(formula):
        if m.start() > pos:
            yield False, formula[pos : m.start()]
        yield True, m.group(0)
        pos = m.end()
    if pos < len(formula):
        yield False, formula[pos:]


def _ods_sheet(name: str) -> str:
    if name.startswith("'"):
        return "$" + name
    return "$" + (f"'{name}'" if re.search(r"[^\w]", name) else name)


def _xl_sheet(name: str) -> str:
    name = name.lstrip("$")
    if name.startswith("'"):
        return name
    return f"'{name}'" if re.search(r"[^\w]", name) else name


def excel_to_ods(formula: str) -> str:
    """'=SUM(A1:B2, Sheet2!C3)' -> 'of:=SUM([.A1:.B2];[$Sheet2.C3])'"""
    body = formula[1:] if formula.startswith("=") else formula
    body = body.replace("_xlfn.", "").replace("_xlws.", "")
    out = []
    for is_str, text in _pieces(body):
        if is_str:
            out.append(text)
            continue

        def ref(m: re.Match) -> str:
            raw = m.group(0)
            sheet = ""
            if "!" in raw:
                sheet_part, raw = raw.rsplit("!", 1)
                sheet = _ods_sheet(sheet_part)
            if ":" in raw:
                a, b = raw.split(":")
                return f"[{sheet}.{a}:.{b}]"
            return f"[{sheet}.{raw}]"

        out.append(_XL_REF.sub(ref, text).replace(",", ";"))
    return "of:=" + "".join(out)


def ods_to_excel(formula: str) -> str | None:
    """'of:=SUM([.A1:.B2];[$Sheet2.C3])' -> '=SUM(A1:B2,Sheet2!C3)'. None if not an OpenFormula."""
    if not formula.startswith("of:="):
        return None
    body = formula[4:]
    out = []
    for is_str, text in _pieces(body):
        if is_str:
            out.append(text)
            continue

        def ref(m: re.Match) -> str:
            sheet, a, b = m.group(1), m.group(2), m.group(3)
            prefix = f"{_xl_sheet(sheet)}!" if sheet else ""
            return f"{prefix}{a}:{b}" if b else f"{prefix}{a}"

        out.append(_ODS_REF.sub(ref, text).replace(";", ","))
    return "=" + "".join(out)
