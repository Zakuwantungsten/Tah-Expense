"""Browse Advanced / Smart Search → Excel file."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from openpyxl import load_workbook

from tahmeed.ui.cashier import browse_export as bx


def _tx(desc: str, amount: float) -> SimpleNamespace:
    return SimpleNamespace(
        date=datetime(2026, 12, 15), item="FUEL", category_name="", description=desc,
        payee="SAID", truck_number="T200 EQL", memo="", notes_flag=True, receipt_status="no receipt",
        ownership="", approver="AHMED", cashier_id="c1", last_edited_by=None,
        money_parts=lambda: (amount, 0.0),
    )


def test_smart_export_writes_rows_and_total(tmp_path) -> None:
    path = str(tmp_path / "smart.xlsx")
    lines = [bx.smart_row(_tx("DIESEL 100LTRS", -420000), {"c1": "Asha"}),
             bx.smart_row(_tx("DIESEL 80LTRS", -323680), {"c1": "Asha"})]
    n = bx.write_xlsx(path, sheet="Smart Search", title="t", headers=bx.SMART_HEADERS, rows=lines)
    assert n == 2
    ws = load_workbook(path).active
    assert [c.value for c in ws[3]] == bx.SMART_HEADERS
    assert ws["C4"].value == "DIESEL 100LTRS"
    assert ws["H4"].value == -420000
    assert ws["K4"].value == "Asha"
    assert ws["A6"].value == "TOTAL"
    assert ws["H6"].value == "=SUBTOTAL(9,H4:H5)"


def test_advanced_row_shape() -> None:
    row = bx.advanced_row(_tx("TOLL", -5000), {})
    assert len(row) == len(bx.ADVANCED_HEADERS)
    assert row[5] == "REFUND TO FLOAT"
