"""Payment Proof on the accountant's register (accountant only, D13).

The register stays the register: no proof column, no Table | Proof switch.
Around it this adds only:

* a **Proof** button in the ribbon (DAY group) that opens the Proof page on
  the register's day;
* a **red dot** in the row-number gutter on each saved entry with no chat
  payment behind it yet (shown once that day's chat exports are uploaded);
* right-click › *View proof* and Ctrl+Shift+P on a row (full context).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QMenu, QWidget

from tahmeed.services import proof_service
from tahmeed.ui.accountant.proof import style as S
from tahmeed.ui.accountant.proof.proof_page import short_ref

# Row statuses that still need proof: no payment, or a bill with no payment yet.
UNPROVEN = ("none", "waiting")


def proof_cell(row: dict[str, Any] | None, pays: dict[str, dict[str, Any]],
               bills: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """(dot colour, text) describing one analysis row's proof."""
    if row is None:
        return "", ""
    st = row.get("status") or "none"
    refs = row.get("payment_refs") or []
    pay = pays.get(refs[0]) if refs else None
    if st == "none":
        return S.DOT["none"], "No payment found"
    if st == "outside":
        note = (row.get("note") or "").strip()
        return S.DOT["outside"], f"Outside group · {note}" if note else "Outside group"
    if st == "waiting" or pay is None:
        bill = bills.get(row.get("bill_id") or "")
        if bill and "confirm" in (bill.get("text") or "").lower():
            return S.DOT["waiting"], "“Confirm payment” only"
        return S.DOT["waiting"], f"Bill only · {bill.get('time')}" if bill else "Waiting"
    ref = short_ref(pay["ref"])
    if st == "group" and int(row.get("group_size") or 0) > 1:
        return S.DOT["group"], f"{ref} · {row.get('group_index') or 1} of {row['group_size']}"
    n = int(row.get("files") or 0)
    if n:
        return S.DOT.get(st, S.GREEN), f"{ref} · {n} file{'s' if n != 1 else ''}"
    return S.DOT.get(st, S.GREEN), f"{ref} · {pay.get('time') or ''}"


class RegisterProof(QWidget):
    """Loads the register day's analysis; owns the ribbon button and gutter dots."""

    high_checks_changed = Signal(int)

    def __init__(self, register: Any, *, open_proof: Callable[[date], None],
                 open_context: Callable[[str], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hide()  # a controller, not a visible widget
        self._register = register
        self._open_proof = open_proof
        self._open_context = open_context
        self._analysis: dict[str, Any] | None = None
        self._rows: dict[str, dict[str, Any]] = {}
        self._unproven: set[str] = set()
        self._day: date | None = None
        self._token = 0
        self._table = None
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(400)
        self._debounce.timeout.connect(self._load)
        # Follow the active grid (My / Parked / Merged swap tables).
        self._watcher = QTimer(self)
        self._watcher.setInterval(250)
        self._watcher.timeout.connect(self._watch)
        self._watcher.start()
        register.stats_updated.connect(self._on_stats)
        register.add_context_menu_extender(self._extend_menu)
        from tahmeed.ui.accountant.proof.events import proof_events

        proof_events.changed.connect(self._on_changed)
        self._watch()

    def install(self, page: QWidget) -> None:
        """Show the ribbon's Proof button and add Ctrl+Shift+P on the page."""
        ribbon = getattr(page, "_qb_toolbar", None)
        if ribbon is not None and hasattr(ribbon, "set_proof_enabled"):
            ribbon.set_proof_enabled(True)
            ribbon.proof_clicked.connect(self.open_day)
        sc = QShortcut(QKeySequence("Ctrl+Shift+P"), page)
        sc.setContext(Qt.WidgetWithChildrenShortcut)
        sc.activated.connect(self._shortcut)

    def open_day(self) -> None:
        self._open_proof(self._register.current_date() or date.today())

    # ── gutter dots

    def _watch(self) -> None:
        table = self._register.active_table()
        if table is self._table:
            return
        old = self._table
        self._table = table
        if old is not None:
            self._set_marker(old, None)
        self._set_marker(table, self._marker)

    @staticmethod
    def _set_marker(table: Any, fn: Callable[[int], str | None] | None) -> None:
        try:
            vh = table.verticalHeader()
        except RuntimeError:  # table already deleted
            return
        if hasattr(vh, "set_row_marker"):
            vh.set_row_marker(fn)

    def _marker(self, row: int) -> str | None:
        """Red for a saved entry with no chat payment behind it yet."""
        tx = self._register.saved_tx_id(row)
        return S.RED if tx and tx in self._unproven else None

    def is_unproven(self, tx_id: str) -> bool:
        return tx_id in self._unproven

    def _repaint(self) -> None:
        if self._table is not None:
            try:
                self._table.verticalHeader().viewport().update()
            except RuntimeError:
                pass

    # ── data

    def _on_stats(self, count, total, *_rest) -> None:
        d = _rest[2] if len(_rest) >= 3 else self._register.current_date()
        d = d if isinstance(d, date) else self._register.current_date()
        if d != self._day:
            self._day = d
            self._analysis = None
            self._unproven = set()
            self._repaint()
        self._debounce.start()

    def refresh(self) -> None:
        proof_service.invalidate(self._day, self._day)
        self._debounce.start()

    def _load(self) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        if self._day is not None:
            schedule_coro(self._fetch(self._day))

    async def _fetch(self, d: date) -> None:
        self._token += 1
        token = self._token
        try:
            analysis = await proof_service.get_analysis(d, d)
        except Exception:  # noqa: BLE001 — the register works without proof
            return
        if token != self._token or d != self._day:
            return
        self.apply(analysis)

    def apply(self, analysis: dict[str, Any]) -> None:
        self._analysis = analysis
        self._rows = {r["id"]: r for r in analysis.get("rows") or []}
        # Before the day's chat is uploaded nothing can be proven: no dots then.
        has_chat = bool(analysis.get("payments"))
        self._unproven = {rid for rid, r in self._rows.items()
                          if has_chat and (r.get("status") or "none") in UNPROVEN}
        self._repaint()
        high = int(((analysis.get("check_counts") or {}).get("by_severity") or {}).get("high", 0) or 0)
        self.high_checks_changed.emit(high if has_chat else 0)

    # ── menu / shortcut

    def _extend_menu(self, menu: QMenu, row: int) -> None:
        tx = self._register.saved_tx_id(row) if row >= 0 else None
        act = menu.addAction("View proof\tCtrl+Shift+P")
        act.setEnabled(bool(tx))
        if tx:
            act.triggered.connect(lambda: self._open_context(tx))
        menu.addSeparator()

    def _on_changed(self, day_from: Any, day_to: Any) -> None:
        if self._day is None:
            return
        try:
            a = date.fromisoformat(str(day_from)) if day_from else None
            b = date.fromisoformat(str(day_to)) if day_to else a
        except ValueError:
            a = b = None
        if a is None or a <= self._day <= (b or a):
            self.refresh()

    def _shortcut(self) -> None:
        t = self._register.active_table()
        tx = self._register.saved_tx_id(t.currentRow())
        if tx:
            self._open_context(tx)


__all__ = ["RegisterProof", "UNPROVEN", "proof_cell"]
