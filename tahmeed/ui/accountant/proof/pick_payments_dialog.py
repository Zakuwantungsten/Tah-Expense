"""Many to many: tick the chat payments that paid the highlighted entries.

The other side of the link dialog (which starts from payments and ticks
entries). Entries already linked may be relinked: their old manual link is
replaced, an automatic one gives way.

The chat sits beside the list, always open (the conversation of the full
context view): clicking a payment row scrolls it to that confirmation, and
clicking a confirmation highlights its row in the list (ticking stays a
choice made in the list).
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tahmeed.ui.accountant.proof import style as S
from tahmeed.ui.accountant.proof.proof_page import PercentTable

STATUS_TEXT = {"linked": "Linked", "not_linked": "Not linked"}


class PickPaymentsDialog(QDialog):
    """``rows``: the highlighted entries; ``payments``: the analysis payments;
    ``preselect``: refs ticked to start with. ``picked`` holds the ticked refs
    after Link."""

    def __init__(self, rows: list[dict[str, Any]], payments: list[dict[str, Any]], *,
                 preselect: list[str] | None = None, analysis: dict[str, Any] | None = None,
                 chat: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Link entries to payments")
        self.resize(1280 if chat else 760, 640 if chat else 520)
        self._analysis = analysis or {"payments": payments}
        self._rows = rows
        self._want = round(sum(float(r.get("amount") or 0) for r in rows), 2)
        self._pays = [p for p in payments if p.get("ref") and p.get("override") != "not_ours"]
        self._pays.sort(key=lambda p: (p.get("status") == "linked", p.get("day") or "", p.get("time") or ""))
        self._ticked: set[str] = set(preselect or [])
        self.picked: list[str] = []
        self._shown: list[dict[str, Any]] = []
        self._filling = False

        split = QHBoxLayout(self)
        split.setSpacing(12)
        left = QWidget()
        root = QVBoxLayout(left)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        split.addWidget(left, 5)
        self.chat = None
        if chat:
            from tahmeed.ui.accountant.proof.context_view import ContextView

            self.chat = ContextView(compact=True)
            self.chat.setMinimumWidth(440)
            self.chat.payment_clicked.connect(self.highlight_refs)
            split.addWidget(self.chat, 4)
        n = len(rows)
        root.addWidget(S.label(f"Link {n} entr{'y' if n == 1 else 'ies'} · TZS {S.money(self._want)} "
                               "to the payments ticked below", size=14, weight=700, wrap=True))
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search ref, paid to, amount")
        self.search.setClearButtonEnabled(True)
        # compact, like the search on the Proof page
        self.search.setMinimumWidth(170)
        self.search.setMaximumWidth(300)
        self.search.setFixedHeight(S.HEAD_H)
        self.search.setStyleSheet(
            f"QLineEdit {{ font:13px {S.FONT}; padding:0 10px; border:1px solid {S.INPUT_BORDER};"
            f" border-radius:6px; background:#fff; color:{S.TEXT}; }}")
        self.search.textChanged.connect(self._fill)
        bar.addWidget(self.search)
        bar.addStretch(1)
        self.show_linked = QCheckBox("Show linked too")
        self.show_linked.toggled.connect(self._fill)
        bar.addWidget(self.show_linked)
        root.addLayout(bar)
        self.table = PercentTable(["", "Day", "Time", "Ref", "Paid to", "TZS", "Status"],
                                  [5, 10, 8, 16, 37, 13, 11], [28, 50, 44, 90, 120, 70, 60], flex=4)
        # Rows can be highlighted (a confirmation clicked in the chat); ticking is the box.
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.itemChanged.connect(self._item_changed)
        self.table.cellClicked.connect(self._row_clicked)
        root.addWidget(self.table, 1)
        self.sum_text = S.label("", size=12, weight=600, wrap=True)
        root.addWidget(self.sum_text)
        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = S.ghost_button("Cancel", pad="6px 12px")
        cancel.clicked.connect(self.reject)
        self.ok = S.primary_button("Link", pad="6px 14px")
        self.ok.clicked.connect(self._accept)
        foot.addWidget(cancel)
        foot.addWidget(self.ok)
        root.addLayout(foot)
        if any(p.get("status") == "linked" and p["ref"] in self._ticked for p in self._pays):
            self.show_linked.setChecked(True)
        self._fill()
        if self.chat is not None and self._shown:
            self.chat.show_payment(self._shown[0], self._analysis)  # the closest amount first

    # ── the chat beside

    def _row_clicked(self, row: int, col: int) -> None:
        """A payment row clicked: the chat goes to its confirmation; in the tick cell it also ticks."""
        if col == 0 and 0 <= row < len(self._shown):
            it = self.table.item(row, 0)
            if it is not None:
                it.setCheckState(Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)
        if self.chat is not None and 0 <= row < len(self._shown):
            self.chat.show_payment(self._shown[row], self._analysis)

    def highlight_refs(self, refs: list[str]) -> None:
        """A confirmation clicked in the chat: its row(s) highlighted (not ticked)."""
        want = set(refs)
        if not any(p["ref"] in want for p in self._shown) and \
                any(p["ref"] in want and p.get("status") == "linked" for p in self._pays):
            self.show_linked.setChecked(True)  # it is linked already: show it
        if self.search.text() and not any(p["ref"] in want for p in self._shown):
            self.search.clear()
        t = self.table
        t.clearSelection()
        first = None
        for i, p in enumerate(self._shown):
            if p["ref"] in want:
                t.selectionModel().select(t.model().index(i, 0),
                                          QItemSelectionModel.Select | QItemSelectionModel.Rows)
                first = i if first is None else first
        if first is not None:
            t.scrollToItem(t.item(first, 0))

    def highlighted_refs(self) -> list[str]:
        idx = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [self._shown[i]["ref"] for i in idx if 0 <= i < len(self._shown)]

    def visible_payments(self) -> list[dict[str, Any]]:
        q = self.search.text().strip().lower().replace(",", "")
        out = []
        for p in self._pays:
            if p.get("status") == "linked" and not self.show_linked.isChecked() and p["ref"] not in self._ticked:
                continue
            hay = " ".join(str(p.get(k) or "") for k in ("ref", "payee", "acct", "phone", "amount")).lower()
            if q and q not in hay.replace(",", ""):
                continue
            out.append(p)
        if not q:  # the closest amounts to the entries first
            out.sort(key=lambda p: (p["ref"] not in self._ticked, p.get("status") == "linked",
                                    abs(float(p.get("amount") or 0) - self._want)))
        return out

    def _fill(self) -> None:
        self._filling = True
        self._shown = self.visible_payments()
        t = self.table
        t.setRowCount(len(self._shown))
        for i, p in enumerate(self._shown):
            tick = QTableWidgetItem()
            # Not ItemIsUserCheckable: Qt's hit area misses the drawn box; _row_clicked ticks.
            tick.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            tick.setCheckState(Qt.Checked if p["ref"] in self._ticked else Qt.Unchecked)
            t.setItem(i, 0, tick)
            cells = [p.get("day") or "", p.get("time") or "", p["ref"], p.get("payee") or "—",
                     S.money(p.get("amount")), STATUS_TEXT.get(p.get("status") or "", p.get("status") or "")]
            for c, text in enumerate(cells, start=1):
                it = QTableWidgetItem(str(text))
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                if c == 5:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(i, c, it)
        self._filling = False
        self._refresh()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 0 or item.row() >= len(self._shown):
            return
        ref = self._shown[item.row()]["ref"]
        if item.checkState() == Qt.Checked:
            self._ticked.add(ref)
        else:
            self._ticked.discard(ref)
        self._refresh()

    def ticked_total(self) -> float:
        by_ref = {p["ref"]: p for p in self._pays}
        return round(sum(float(by_ref[r].get("amount") or 0) for r in self._ticked if r in by_ref), 2)

    def _refresh(self) -> None:
        paid = self.ticked_total()
        n = len(self._ticked)
        diff = round(paid - self._want, 2)
        state = "matches" if abs(diff) < 0.5 else f"differs by {S.money(abs(diff))}"
        self.sum_text.setText(f"{n} payment{'' if n == 1 else 's'} · TZS {S.money(paid)} against entries "
                              f"TZS {S.money(self._want)} · {state}" if n else "Tick the payments")
        self.ok.setEnabled(bool(n))

    def _accept(self) -> None:
        self.picked = [p["ref"] for p in self._pays if p["ref"] in self._ticked]
        self.accept()


__all__ = ["PickPaymentsDialog"]
