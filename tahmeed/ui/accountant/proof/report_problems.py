"""Problem lines of a report Excel (no date / no description), fixed or
skipped before the report is kept.

Reuses the daily import's "Fix import rows" dialog: only the problem lines
are listed; a line with no date starts with the date of the line above.
"""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from tahmeed.services.daily_import_service import (
    REASON_EMPTY_DESCRIPTION,
    REASON_MISSING_DATE,
    DailyImportProblemRow,
)

_REASONS = {"missing_date": REASON_MISSING_DATE, "empty_description": REASON_EMPTY_DESCRIPTION}


def problem_rows(problems: list[dict[str, Any]]) -> list[DailyImportProblemRow]:
    """The server's problem lines as the import dialog's rows (``line`` kept)."""
    out = []
    for p in problems:
        tzs, usd = p.get("tzs"), p.get("usd")
        day = p.get("day")
        row = DailyImportProblemRow(
            excel_row=int(p.get("excel_row") or p.get("line") or 0),
            reason=_REASONS.get(p.get("reason") or "", p.get("reason") or ""),
            description=p.get("description") or "",
            truck_number=p.get("truck") or "",
            notes=p.get("notes") or "",
            amount=abs(float(tzs if tzs is not None else usd or 0)),
            currency="TZS" if tzs is not None else "USD",
            approver=p.get("approver") or "",
            serial=p.get("serial"),
            date=datetime.fromisoformat(day) if day else None,  # the line above's date
        )
        row.line = int(p["line"])  # type: ignore[attr-defined]
        out.append(row)
    return out


def fixes_from(rows: list[DailyImportProblemRow]) -> list[dict[str, Any]]:
    """The desk's choices, as the server takes them."""
    out = []
    for r in rows:
        line = getattr(r, "line", None)
        if line is None:
            continue
        if r.skipped:
            out.append({"line": line, "skip": True})
            continue
        out.append({"line": line, "description": (r.description or "").strip().upper(),
                    "day": r.date.date().isoformat() if r.date else None})
    return out


async def review_problems(problems: list[dict[str, Any]], sheet_day: date,
                          parent=None) -> list[dict[str, Any]] | None:
    """Show the problem lines; the fixes to send, ``[]`` when there are none,
    ``None`` when the import is cancelled."""
    if not problems:
        return []
    from tahmeed.ui.async_utils import pause_background_polls
    from tahmeed.ui.dialogs.import_problem_rows_dialog import ImportProblemRowsDialog
    from tahmeed.ui.widgets.export_runner import await_ui

    rows = problem_rows(problems)
    preview = SimpleNamespace(problem_rows=rows, primary_date=sheet_day)

    def _show() -> bool:
        dlg = ImportProblemRowsDialog(preview, parent=parent)
        dlg.setWindowTitle("Report Excel: lines to check")
        return dlg.exec() == ImportProblemRowsDialog.Accepted

    with pause_background_polls(parent):
        accepted = await await_ui(_show)
    return fixes_from(rows) if accepted else None


__all__ = ["fixes_from", "problem_rows", "review_problems"]
