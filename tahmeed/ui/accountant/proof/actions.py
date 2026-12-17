"""Running a manual proof action from any view (Phase 5).

Every action is recorded on the server with the user's name. When rows are
verified their proof is frozen (D8): the server answers ``proof_frozen`` and
the accountant may reopen them (logged, for a few hours) and try again.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from PySide6.QtWidgets import QInputDialog, QMessageBox, QWidget

from tahmeed.services import proof_service
from tahmeed.services.api_client import ApiError


def ask_reason(parent: QWidget, title: str, prompt: str, text: str = "") -> str | None:
    value, ok = QInputDialog.getText(parent, title, prompt, text=text)
    value = (value or "").strip()
    return value if ok and value else None


async def run_action(
    parent: QWidget,
    make: Callable[[], Awaitable[dict[str, Any]]],
    *,
    reopen_rows: list[str] | None = None,
) -> dict[str, Any] | None:
    """``await make()``; on a frozen answer offer a reopen, then retry once."""
    try:
        return await make()
    except ApiError as exc:
        if exc.code == "proof_frozen" and reopen_rows:
            reason = ask_reason(
                parent, "Verified rows",
                "These rows are verified, so their proof is frozen.\n"
                "Reopen them for 2 hours to change it? The reopen is logged.\n\nReason:",
            )
            if reason is None:
                return None
            try:
                await proof_service.reopen(reopen_rows, reason)
                return await make()
            except ApiError as again:
                QMessageBox.warning(parent, "Proof", str(again))
                return None
        QMessageBox.warning(parent, "Proof", str(exc))
        return None
    except Exception as exc:  # noqa: BLE001 — network and the like
        QMessageBox.warning(parent, "Proof", str(exc))
        return None


def confirm_difference(parent: QWidget, rows_total: float, paid_total: float) -> bool:
    """Linking amounts that differ: say so, link only on OK (the link keeps the difference)."""
    from tahmeed.ui.accountant.proof import style as S

    diff = round(paid_total - rows_total, 2)
    if abs(diff) < 0.5:
        return True
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle("Amounts differ")
    box.setText(f"Entries {S.money(rows_total)} · payments {S.money(paid_total)}\n"
                f"{'Short' if diff > 0 else 'Over'} by {S.money(abs(diff))}.")
    box.setInformativeText("Link anyway? The difference is kept on the link and flagged in the checks.")
    ok = box.addButton("Link anyway", QMessageBox.AcceptRole)
    box.addButton("Cancel", QMessageBox.RejectRole)
    box.exec()
    return box.clickedButton() is ok


async def quick_link(parent: QWidget, row_ids: list[str], refs: list[str], *,
                     rows_total: float, paid_total: float) -> dict[str, Any] | None:
    """Link highlighted entries and payments straight away (many to one, either side)."""
    if not row_ids or not refs or not confirm_difference(parent, rows_total, paid_total):
        return None
    return await run_action(parent, lambda: proof_service.create_link(row_ids, refs), reopen_rows=row_ids)


async def unlink_with_reason(parent: QWidget, *, link_id: str, row_ids: list[str],
                             refs: list[str]) -> dict[str, Any] | None:
    reason = ask_reason(parent, "Unlink", "Why unlink? (kept in history)")
    if reason is None:
        return None
    return await run_action(
        parent, lambda: proof_service.unlink(link_id, row_ids, refs, reason), reopen_rows=row_ids,
    )


def open_link_dialog(parent: QWidget, payments: list[dict[str, Any]], *,
                     preselect: list[str] | None = None, current: dict[str, Any] | None = None,
                     on_context: Callable[[dict[str, Any]], None] | None = None,
                     report_id: str | None = None, sheet: Any = None) -> dict[str, Any] | None:
    """The Link dialog for one (or several) chat payments (report lines when ``report_id``)."""
    from tahmeed.ui.accountant.proof.link_dialog import LinkDialog

    if not payments:
        return None
    dlg = LinkDialog(payments, preselect=preselect, current=current, report_id=report_id, sheet=sheet,
                     parent=parent)
    if on_context is not None:
        dlg.open_context.connect(on_context)
    dlg.exec()
    return dlg.result_payload


async def mark_outside(parent: QWidget, row_ids: list[str], *, clear: bool = False) -> dict[str, Any] | None:
    if clear:
        return await run_action(parent, lambda: proof_service.set_status("row", row_ids, "clear"),
                                reopen_rows=row_ids)
    note = ask_reason(parent, "Paid outside group",
                      "How was it paid? (cash, another group, bank…) — kept in history")
    if note is None:
        return None
    return await run_action(parent, lambda: proof_service.set_status("row", row_ids, "outside", note=note),
                            reopen_rows=row_ids)


MONEY_IN_KINDS = {"deposit": "Deposit", "refund": "Refund", "deduct": "Deduct"}


async def mark_money_in(parent: QWidget, row_ids: list[str], kind: str) -> dict[str, Any] | None:
    """Mark money-in lines as deposit / refund / deduct (``clear``: back to the guess)."""
    return await run_action(parent, lambda: proof_service.set_status("row", row_ids, kind),
                            reopen_rows=row_ids)


async def clear_payment_status(parent: QWidget, refs: list[str]) -> dict[str, Any] | None:
    return await run_action(parent, lambda: proof_service.set_status("payment", refs, "clear"))


def link_context(analysis: dict[str, Any] | None, *, row_ids: list[str] | None = None,
                 ref: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The payments and the current link around a row group or a payment."""
    a = analysis or {}
    pays = {p["ref"]: p for p in a.get("payments") or []}
    links = a.get("links") or []
    link = None
    if ref:
        link = next((lk for lk in links if ref in (lk.get("payment_refs") or [])), None)
    elif row_ids:
        want = set(row_ids)
        link = next((lk for lk in links if want & set(lk.get("row_ids") or [])), None)
    refs = list((link or {}).get("payment_refs") or ([ref] if ref else []))
    return [pays[r] for r in refs if r in pays], link


__all__ = ["MONEY_IN_KINDS", "ask_reason", "clear_payment_status", "confirm_difference", "link_context",
           "mark_money_in", "mark_outside",
           "open_link_dialog", "quick_link",
           "run_action", "unlink_with_reason"]
