"""MATUMIZI report Excel as the register side of an analysis.

The desk may compare the chat with a cashier's report file instead of (or
before) the rows entered in the app. The sheet is read the way the desktop
daily import reads it (same header aliases, the same classic column
positions when the header is not recognised, TOTAL lines skipped); expenses
are negative amounts, as in the register.

The file is kept under ``chat_evidence/reports/`` and its rows in
``proof_reports``, so a report analysed today can be opened again later.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from ..excel_dates import parse_excel_date
from .register_match import Row

_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "serial": ("s/no", "sno", "s no", "serial", "#"),
    "date": ("date",),
    "description": ("description", "desc"),
    "truck": ("truck no", "truck", "truck number"),
    "memo": ("memo",),
    "notes": ("notes", "ref_float", "ref float"),
    "tzs": ("tzs",),
    "usd": ("usd", "us$", "dollar"),
    "approver": ("apr by", "approver", "apr"),
}
# Classic MATUMIZI sheets whose header row is not recognised.
_CLASSIC_COLS = {
    "serial": 0, "date": 1, "description": 3, "truck": 4, "memo": 9, "notes": 10,
    "tzs": 11, "usd": 12, "approver": 15,
}
_HEADER_SEARCH_ROWS = 10
MAX_REPORT_ROWS = 5000
# 2: a line with no date takes the date of the line above (it used to be dropped);
# lines with no date or no description are listed as problems to fix or skip.
READER_VERSION = 2
MISSING_DATE = "missing_date"
EMPTY_DESCRIPTION = "empty_description"


class ReportError(ValueError):
    def __init__(self, message: str, code: str = "bad_report") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ReportParse:
    sheet: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    skipped: int = 0
    no_date: int = 0  # lines without a date of their own (dated as the line above)
    dropped_no_date: int = 0  # before any dated line: nothing to take the date from
    # Lines to fix or skip (the upload shows them): no date (``day`` is the
    # date of the line above, or None) or an amount with no description.
    problems: list[dict[str, Any]] = field(default_factory=list)


def _cell(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _norm_header(value: Any) -> str:
    return " ".join(_cell(value).lower().replace(".", " ").split())


def _map_headers(header: list[Any]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(header):
        h = _norm_header(cell)
        if not h:
            continue
        for key, aliases in _HEADER_ALIASES.items():
            if key not in mapping and any(h == a or h.startswith(a) for a in aliases):
                mapping[key] = idx
                break
    return mapping


def _looks_classic(header: list[Any]) -> bool:
    cells = [_norm_header(c) for c in header]
    return (
        len(cells) > 3
        and cells[1].startswith("date")
        and (cells[3] in ("description", "desc") or "description" in cells[3])
    )


def parse_amount(value: Any) -> float | None:
    """Excel number or text amount; ``(1,000)`` and ``-1,000`` are negative."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or s.upper() in {"NONE", "N/A", "-", "—"} or s.startswith("="):
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(",", "").replace(" ", "")
    s = re.sub(r"(?i)tzs|usd|tsh", "", s)
    if s.startswith("-"):
        negative, s = True, s[1:]
    s = re.sub(r"[^\d.]", "", s.lstrip("+"))
    if not s or s.count(".") > 1:
        return None
    return -float(s) if negative else float(s)


def _serial(value: Any) -> int | None:
    try:
        return int(float(value)) if _cell(value) else None
    except (TypeError, ValueError):
        return None


def parse_report(content: bytes, filename: str = "") -> ReportParse:
    """Rows of the first sheet that looks like a MATUMIZI register."""
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover - the scan extra installs it
        raise ReportError("Excel reading is not installed on the server", "no_excel") from exc
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise ReportError(f"'{filename or 'file'}' is not an Excel workbook") from exc
    try:
        for ws in wb.worksheets:
            parsed = _parse_sheet(ws)
            if parsed is not None:
                return parsed
    finally:
        wb.close()
    raise ReportError(
        "No sheet looks like a MATUMIZI register (needs Date and Description columns)"
    )


def _parse_sheet(ws: Any) -> ReportParse | None:
    rows = ws.iter_rows(values_only=True)
    cols: dict[str, int] | None = None
    header_at = 0
    for _ in range(_HEADER_SEARCH_ROWS):
        header_at += 1
        try:
            header = list(next(rows) or [])
        except StopIteration:
            return None
        found = _map_headers(header)
        if "date" in found and "description" in found and "tzs" in found:
            cols = found
            break
        if _looks_classic(header):
            cols = dict(_CLASSIC_COLS)
            break
    if cols is None:
        return None

    def col(row: list[Any], key: str) -> Any:
        i = cols.get(key)
        return row[i] if i is not None and i < len(row) else None

    out = ReportParse(sheet=ws.title)
    last_when = None
    for n, raw in enumerate(rows):
        if len(out.rows) >= MAX_REPORT_ROWS:
            raise ReportError(f"More than {MAX_REPORT_ROWS} rows: is this a register?", "too_many_rows")
        row = list(raw or [])
        desc = _cell(col(row, "description")).upper()
        tzs = parse_amount(col(row, "tzs"))
        usd = parse_amount(col(row, "usd"))
        if desc.startswith("TOTAL") or _cell(col(row, "serial")).upper() == "TOTAL" \
                or (tzs is None and usd is None):
            out.skipped += 1
            continue
        when = parse_excel_date(col(row, "date"))
        above = last_when
        if when is not None:
            last_when = when

        def problem(reason: str, day: Any) -> dict[str, Any]:
            return {
                "line": n + 1, "excel_row": header_at + n + 1, "reason": reason,
                "serial": _serial(col(row, "serial")), "description": desc,
                "truck": _cell(col(row, "truck")).upper(), "tzs": tzs, "usd": usd,
                "notes": _cell(col(row, "notes")), "approver": _cell(col(row, "approver")).upper(),
                "day": (day.date() if isinstance(day, datetime) else day).isoformat() if day else None,
            }

        if not desc:  # an amount with no description: kept only when fixed
            out.problems.append(problem(EMPTY_DESCRIPTION, when or above))
            out.skipped += 1
            continue
        dated_above = False
        if when is None:
            # A blank date in a MATUMIZI sheet is the same day as the line above.
            out.problems.append(problem(MISSING_DATE, above))
            if above is None:
                out.dropped_no_date += 1
                continue
            when, dated_above = above, True
            out.no_date += 1
        out.rows.append({
            "line": n + 1,
            "serial": _serial(col(row, "serial")),
            "day": (when.date() if isinstance(when, datetime) else when).isoformat(),
            "description": desc,
            "truck": _cell(col(row, "truck")).upper(),
            "tzs": tzs,
            "usd": usd,
            "notes": _cell(col(row, "notes")),
            "approver": _cell(col(row, "approver")).upper(),
            **({"dated_above": True} if dated_above else {}),
        })
    return out


def apply_fixes(parsed: ReportParse, fixes: list[dict[str, Any]]) -> ReportParse:
    """The desk's choices on the problem lines: ``skip``, or keep with a
    ``description`` and ``day`` (a line not named keeps the reader's choice)."""
    by_line = {int(f["line"]): f for f in fixes or [] if f.get("line") is not None}
    problems = {int(p["line"]): p for p in parsed.problems}
    rows = {int(r["line"]): r for r in parsed.rows}
    for line, fix in by_line.items():
        prob = problems.get(line)
        if prob is None:
            continue
        if fix.get("skip"):
            rows.pop(line, None)
            continue
        desc = str(fix.get("description") or prob["description"] or "").strip().upper()
        day = str(fix.get("day") or prob["day"] or "")
        if not desc or not day:
            continue  # still not usable: left as the reader had it
        rows[line] = {
            "line": line, "serial": prob["serial"], "day": day, "description": desc,
            "truck": prob["truck"], "tzs": prob["tzs"], "usd": prob["usd"],
            "notes": prob["notes"], "approver": prob["approver"], "fixed": True,
        }
    parsed.rows = [rows[k] for k in sorted(rows)]
    return parsed


# A date carrying at least this share of the busiest date's lines is a sheet
# (reconciled) day of the report; the rest are back-dated lines on a sheet.
SHEET_DAY_SHARE = 0.2


def sheet_days(rows: list[dict[str, Any]]) -> dict[int, str]:
    """Reconciled day of each report line (by ``line``).

    A MATUMIZI sheet is one reconciled day whose lines may carry older dates
    (back-dated), like the daily import's ``import_primary_date``. Dates
    with a real share of the lines are sheet days and keep their lines; a
    line on another date belongs to the next sheet day after it (the last
    one when none follows)."""
    counts = Counter(r["day"] for r in rows)
    if not counts:
        return {}
    floor = max(counts.values()) * SHEET_DAY_SHARE
    sheets = sorted(d for d, n in counts.items() if n >= floor)

    def on(day: str) -> str:
        if day in sheets:
            return day
        return next((d for d in sheets if d > day), sheets[-1])

    return {int(r["line"]): on(r["day"]) for r in rows}


def report_rows(report: dict[str, Any], start: date, end: date) -> list[Row]:
    """The report's payments (negative TZS lines) on reconciled days
    ``start..end``, back-dated lines included."""
    lines = report.get("rows") or []
    days = sheet_days(lines)
    out = []
    for r in lines:
        tzs = r.get("tzs")
        sheet = days[int(r["line"])]
        if tzs is None or tzs >= 0 or not start.isoformat() <= sheet <= end.isoformat():
            continue
        out.append(Row(
            id=f"{report['_id']}:{r['line']}",
            day=r["day"],
            sheet=sheet,
            description=r["description"],
            truck=r["truck"],
            amount=-float(tzs),
            payee="",
            approver=r.get("approver") or "",
            serial=r.get("serial") if r.get("serial") is not None else r["line"],
        ))
    out.sort(key=lambda x: (x.sheet, x.serial or 0))
    return out


def report_money_in(report: dict[str, Any], start: date, end: date) -> list[dict[str, Any]]:
    """The report's money-in lines (positive TZS) on reconciled days ``start..end``."""
    from .money_in import line

    lines = report.get("rows") or []
    days = sheet_days(lines)
    out = []
    for r in lines:
        tzs = r.get("tzs")
        sheet = days[int(r["line"])]
        if tzs is None or tzs <= 0 or not start.isoformat() <= sheet <= end.isoformat():
            continue
        out.append(line(
            id=f"{report['_id']}:{r['line']}", day=r["day"], sheet=sheet,
            serial=r.get("serial") if r.get("serial") is not None else r["line"],
            truck=r.get("truck") or "", description=r.get("description") or "",
            amount=float(tzs), approver=r.get("approver") or "",
        ))
    out.sort(key=lambda x: (x["sheet"], x["serial"] or 0))
    return out


def summarise(parsed: ReportParse, start: date, end: date) -> dict[str, Any]:
    days = sorted({r["day"] for r in parsed.rows})
    on = sheet_days(parsed.rows)
    in_range = [r for r in parsed.rows if start.isoformat() <= on[int(r["line"])] <= end.isoformat()]
    paid = [r for r in in_range if r["tzs"] is not None and r["tzs"] < 0]
    return {
        "sheet": parsed.sheet,
        "rows": len(parsed.rows),
        "rows_in_range": len(in_range),
        "back_dated": sum(1 for r in in_range if on[int(r["line"])] != r["day"]),
        "payments_in_range": len(paid),
        "paid_total": round(-sum(r["tzs"] for r in paid), 2),
        "usd_rows": sum(1 for r in in_range if r["usd"] is not None and r["tzs"] is None),
        "days": days,
        "skipped": parsed.skipped,
        "no_date": parsed.no_date,
        "dropped_no_date": parsed.dropped_no_date,
    }


__all__ = ["EMPTY_DESCRIPTION", "MISSING_DATE", "READER_VERSION", "ReportError", "apply_fixes", "ReportParse", "parse_report", "report_money_in", "report_rows", "sheet_days",
           "summarise"]
