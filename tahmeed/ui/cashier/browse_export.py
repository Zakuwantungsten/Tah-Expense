"""Browse → Excel: Advanced / Smart Search results as a real .xlsx file."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable, Sequence

ADVANCED_HEADERS = [
    "Date", "Item", "Description", "Truck No.", "Memo", "Ref Float", "TZS", "USD",
    "Receipt", "Ownership", "APR BY", "Cashier", "Edited by",
]
SMART_HEADERS = [
    "Date", "Item", "Description", "Payee", "Truck No.", "Memo", "Ref Float", "TZS", "USD",
    "Receipt", "Cashier",
]
_MONEY = {"TZS": "#,##0;(#,##0)", "USD": "#,##0.00;(#,##0.00)"}


def _day(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else (str(value) if value else "")


def advanced_row(tx: Any, names: dict) -> list[Any]:
    tzs, usd = tx.money_parts()
    return [
        _day(tx.date), tx.item or tx.category_name or "", tx.description or "",
        tx.truck_number or "", tx.memo or "", "REFUND TO FLOAT" if tx.notes_flag else "",
        tzs or None, usd or None, (tx.receipt_status or "").capitalize(), tx.ownership or "",
        tx.approver or "", names.get(tx.cashier_id, "") if tx.cashier_id else "",
        names.get(tx.last_edited_by, "") if tx.last_edited_by else "",
    ]


def smart_row(tx: Any, names: dict) -> list[Any]:
    tzs, usd = tx.money_parts()
    return [
        _day(tx.date), tx.item or tx.category_name or "", tx.description or "", tx.payee or "",
        tx.truck_number or "", tx.memo or "", "REFUND TO FLOAT" if tx.notes_flag else "",
        tzs or None, usd or None, (tx.receipt_status or "").capitalize(),
        names.get(tx.cashier_id, "") if tx.cashier_id else "",
    ]


def write_xlsx(path: str, *, sheet: str, title: str, headers: Sequence[str],
               rows: Iterable[Sequence[Any]]) -> int:
    """Write a titled sheet with a header, the rows and a TOTAL line. Returns rows written."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet[:31]
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([])
    ws.append(list(headers))
    head_fill = PatternFill("solid", fgColor="E8F1FA")
    thin = Side(style="thin", color="C9D3DD")
    for c in ws[3]:
        c.font = Font(bold=True)
        c.fill = head_fill
        c.border = Border(bottom=thin)
        c.alignment = Alignment(vertical="center")
    money = {i + 1: _MONEY[h] for i, h in enumerate(headers) if h in _MONEY}
    widths = [len(h) for h in headers]
    n = 0
    for row in rows:
        ws.append(list(row))
        n += 1
        r = ws.max_row
        ws.cell(r, 1).number_format = "dd/mm/yyyy"
        for col, fmt in money.items():
            ws.cell(r, col).number_format = fmt
        for i, v in enumerate(row):
            widths[i] = max(widths[i], min(len(str(v if v is not None else "")), 60))
    if n:
        total = ["TOTAL"] + [""] * (len(headers) - 1)
        ws.append(total)
        r = ws.max_row
        for col, fmt in money.items():
            letter = get_column_letter(col)
            ws.cell(r, col).value = f"=SUBTOTAL(9,{letter}4:{letter}{r - 1})"
            ws.cell(r, col).number_format = fmt
        for c in ws[r]:
            c.font = Font(bold=True)
            c.border = Border(top=thin)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(10, w + 2)
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(headers))}{3 + n}"
    wb.save(path)
    return n
