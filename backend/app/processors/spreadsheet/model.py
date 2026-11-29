"""Format-neutral workbook model shared by every spreadsheet reader/writer.

Column widths use Excel "character" units, row heights use points, colours are RRGGBB strings,
number formats use Excel format strings. Rows are produced lazily so very large files can stream.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Callable, Iterator

Border = tuple[str, str | None]  # (style: thin|medium|thick|dashed|dotted|double|hair, RRGGBB or None)


@dataclass(frozen=True)
class Style:
    bold: bool = False
    italic: bool = False
    underline: bool = False
    color: str | None = None
    size: float | None = None
    font: str | None = None
    fill: str | None = None
    halign: str | None = None  # left | center | right | justify
    valign: str | None = None  # top | center | bottom
    wrap: bool = False
    left: Border | None = None
    right: Border | None = None
    top: Border | None = None
    bottom: Border | None = None
    number_format: str | None = None

    @property
    def borders(self) -> tuple[Border | None, ...]:
        return (self.left, self.right, self.top, self.bottom)

    def is_plain(self) -> bool:
        return self == PLAIN


PLAIN = Style()


class XlError(str):
    """A spreadsheet error value such as #DIV/0!."""


class Cell:
    __slots__ = ("value", "formula", "style")

    def __init__(self, value=None, formula: str | None = None, style: Style | None = None):
        self.value = value
        self.formula = formula
        self.style = style

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Cell({self.value!r}, {self.formula!r})"


Row = list  # list[Cell | None], index 0 == column A


@dataclass
class Sheet:
    name: str
    rows: Callable[[], Iterator[Row]]
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)  # (r1, c1, r2, c2) 1-based inclusive
    col_widths: dict[int, float] = field(default_factory=dict)  # 1-based column -> characters
    row_heights: dict[int, float] = field(default_factory=dict)  # 1-based row -> points


@dataclass
class Workbook:
    sheets: list[Sheet]
    rich: bool = False  # True when cells carry styles / merges worth preserving
    mode: str = "full"  # "full" or "streaming"
    warnings: list[str] = field(default_factory=list)
    closers: list[Callable[[], None]] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    def warn(self, code: str) -> None:
        if code not in self.warnings:
            self.warnings.append(code)

    def close(self) -> None:
        for fn in self.closers:
            try:
                fn()
            except Exception:
                pass
        self.closers.clear()


def is_blank(row: Row) -> bool:
    return all(c is None or (c.value in (None, "") and c.formula is None) for c in row)


def date_default_format(value) -> str | None:
    if isinstance(value, dt.datetime):
        return "yyyy-mm-dd hh:mm:ss"
    if isinstance(value, dt.date):
        return "yyyy-mm-dd"
    if isinstance(value, dt.time):
        return "hh:mm:ss"
    if isinstance(value, dt.timedelta):
        return "[h]:mm:ss"
    return None


def safe_sheet_name(name: str, used: set[str], limit: int = 31) -> str:
    """Excel/ODS-safe, unique sheet name (case-insensitive)."""
    bad = '[]:*?/\\'
    clean = "".join("_" if ch in bad else ch for ch in (name or "Sheet")).strip("'") or "Sheet"
    clean = clean[:limit]
    base, n = clean, 2
    while clean.lower() in used:
        suffix = f"_{n}"
        clean = base[: limit - len(suffix)] + suffix
        n += 1
    used.add(clean.lower())
    return clean
