"""Manual link: tick the day entries a chat payment paid for.

Compact on purpose: the payment, a search, the entries not linked yet (best
matches first; "Show linked too" for the rest), and one line saying whether
the ticked entries add up to the payment. A difference does not block the
link: it is flagged here, kept on the link and listed by the checks.
Not ours is under More.

Rows can be highlighted like in Excel (click, Shift/Ctrl+click, Ctrl+A):
right-click ticks or unticks them (Space too), and the footer counts and
sums the highlighted rows beside the ticked ones. Rows on this PC's unsaved
register draft can be ticked as well: the link follows them once saved.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QSizePolicy,
    QCheckBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services import proof_service
from tahmeed.ui.accountant.proof import style as S
from tahmeed.ui.accountant.proof.actions import run_action
from tahmeed.ui.accountant.proof.proof_page import PercentTable

SUGGEST_SCORE = 50  # "Suggested" from here
MAX_VISIBLE = 10  # rows before the table scrolls
TICKED_BG = "#E3F4E8"  # ticked rows (the highlight is the table's selection colour)


def score_tone(score: int) -> str:
    return "green" if score >= 80 else ("amber" if score >= 50 else "grey")


def short_day(day: str) -> str:
    try:
        d = date.fromisoformat(day)
    except (TypeError, ValueError):
        return day or ""
    return f"{d.day} {d:%b}"


def is_open(row: dict[str, Any]) -> bool:
    """Not linked to any payment yet (and not paid outside the group)."""
    return not row.get("payment_refs") and row.get("status") not in ("outside",)


def diff_text(paid: float, rows: float) -> tuple[str, str]:
    """(text, tone) of the ticked entries against the payment."""
    diff = round(paid - rows, 2)
    if abs(diff) < 0.5:
        return "Equals the payment", "green"
    return (f"{'Short' if diff > 0 else 'Over'} {S.money(abs(diff))} — linked anyway, flagged as a difference",
            "amber")


class LinkDialog(QDialog):
    open_context = Signal(object)  # the payment doc

    def __init__(self, payments: list[dict[str, Any]], *, preselect: list[str] | None = None,
                 current: dict[str, Any] | None = None, report_id: str | None = None,
                 sheet: Any = None, draft_rows: list[dict[str, Any]] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        assert payments, "a payment is needed"
        self.setModal(True)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._payments = payments
        self._pay_total = round(sum(float(p.get("amount") or 0) for p in payments), 2)
        self._preselect = set(preselect or [])
        self._current = current or {}  # the link being changed (rows, refs)
        self._report_id = report_id
        self._sheet = sheet  # reconciled day: its rows, back-dated ones too
        # This PC's unsaved register rows: linkable too; the link follows the
        # row when the register is saved.
        self._drafts = [{**r, "draft": True} for r in draft_rows or []]
        self._rows: list[dict[str, Any]] = []
        self._shown: list[dict[str, Any]] = []
        self._checked: set[str] = set(self._preselect)
        self._busy = False
        self.result_payload: dict[str, Any] | None = None
        self._build()
        self._refresh_selection()
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._load())

    # ── build

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setFixedWidth(680)
        panel.setStyleSheet("QFrame#panel { background:#fff; border-radius:10px; }")
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(40)
        shadow.setOffset(0, 14)
        shadow.setColor(QColor(0, 0, 0, 60))
        panel.setGraphicsEffect(shadow)
        outer.addWidget(panel)
        root = QVBoxLayout(panel)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(6)

        # payment: one line, its words under it
        p = self._payments[0]
        top = QHBoxLayout()
        top.setSpacing(8)
        more = f" +{len(self._payments) - 1} more" if len(self._payments) > 1 else ""
        self.title = S.label(
            f"Link {p['ref']}{more} · TZS {S.money(self._pay_total)} → {p.get('payee') or '—'}",
            size=14, weight=700, wrap=True)
        top.addWidget(self.title, 1)
        ctx = QPushButton("Context")
        ctx.setCursor(Qt.PointingHandCursor)
        ctx.setToolTip("Open the full context of this payment")
        ctx.setStyleSheet(f"QPushButton {{ border:none; background:none; color:#0063A6; font:12px {S.FONT}; }}"
                          "QPushButton:hover { text-decoration:underline; }")
        ctx.clicked.connect(lambda: (self.open_context.emit(self._payments[0]), self.reject()))
        top.addWidget(ctx, 0, Qt.AlignTop)
        close = QPushButton("×")
        close.setFixedSize(26, 26)
        close.setCursor(Qt.PointingHandCursor)
        close.setStyleSheet(f"QPushButton {{ font:16px {S.FONT}; border:none; background:none; color:{S.MUTED}; }}")
        close.clicked.connect(self.reject)
        top.addWidget(close, 0, Qt.AlignTop)
        root.addLayout(top)
        when = f"{short_day(p.get('day') or '')} {p.get('time') or ''}".strip()
        self.sub = S.label(" · ".join(x for x in (p.get("posted_by") or "", when) if x), size=11, color=S.MUTED)
        root.addWidget(self.sub)
        self.quote = S.label("", size=11, color=S.TEXT_2, wrap=True)
        self.quote.hide()
        root.addWidget(self.quote)
        for lab in (self.title, self.sub, self.quote):
            lab.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        root.addSpacing(4)

        # search + show linked
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search entries: truck, description, amount")
        self.search.setClearButtonEnabled(True)
        self.search.setStyleSheet(
            f"QLineEdit {{ font:12px {S.FONT}; padding:5px 8px; border:1px solid {S.INPUT_BORDER};"
            f" border-radius:6px; color:{S.TEXT}; background:#fff; }}")
        self.search.textChanged.connect(self._fill)
        bar.addWidget(self.search, 1)
        self.show_linked = QCheckBox("Show linked too")
        self.show_linked.setStyleSheet(f"QCheckBox {{ font:12px {S.FONT}; color:{S.TEXT_2}; }}")
        self.show_linked.toggled.connect(self._fill)
        bar.addWidget(self.show_linked)
        root.addLayout(bar)

        self.table = PercentTable(["", "S/N", "Date", "Truck", "Description", "TZS", ""],
                                  [5, 7, 10, 15, 39, 12, 12], [28, 40, 64, 84, 120, 76, 70], flex=4, chip_col=6)
        self.table.setItemDelegateForColumn(6, S.ChipDelegate(self.table))
        # Highlight (select) rows like Excel; tick with the box, a double-click,
        # Space, or right-click → Tick highlighted.
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_menu)
        self.table.itemSelectionChanged.connect(self._refresh_selection)
        self.table.installEventFilter(self)
        self.table.setFocusPolicy(Qt.StrongFocus)  # Space ticks the highlighted rows
        self.table.horizontalHeaderItem(5).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.itemChanged.connect(self._item_changed)
        self.table.cellDoubleClicked.connect(self._cell_clicked)
        self.table.cellClicked.connect(self._tick_cell)
        root.addWidget(self.table)
        self.empty = S.label("", size=12, color=S.MUTED, wrap=True)
        self.empty.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.empty.hide()
        root.addWidget(self.empty)

        # the ticked entries against the payment
        sums = QHBoxLayout()
        sums.setSpacing(8)
        self.sum_text = S.label("", size=12, weight=600)
        sums.addWidget(self.sum_text)
        self.flag = S.label("", size=12)
        sums.addWidget(self.flag, 1)
        self.hl_text = S.label("", size=12, weight=600, color="#0B4F86")  # the highlighted rows
        sums.addWidget(self.hl_text)
        root.addLayout(sums)
        root.addStretch(1)  # spare height here, not between the texts

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.more = S.ghost_button("More ▾", size=12, pad="5px 10px")
        menu = QMenu(self.more)
        menu.addAction("Not ours / ignore…", lambda: self._mark("not_ours"))
        self.more.setMenu(menu)
        foot.addWidget(self.more)
        self.status_note = S.label("", size=11, color=S.MUTED, wrap=True)
        foot.addWidget(self.status_note, 1)
        cancel = S.ghost_button("Cancel", pad="6px 12px")
        cancel.clicked.connect(self.reject)
        self.ok = S.primary_button("Link", pad="6px 14px")
        self.ok.clicked.connect(self._submit)
        foot.addWidget(cancel)
        foot.addWidget(self.ok)
        root.addLayout(foot)

    # ── data

    async def _load(self) -> None:
        self.empty.setText("Loading entries…")
        self.empty.show()
        try:
            data = await proof_service.candidates(self._payments[0]["ref"], report_id=self._report_id,
                                                  sheet=self._sheet)
        except Exception as exc:  # noqa: BLE001
            self.empty.setText(f"Could not load the entries: {exc}")
            return
        self._rows = list(data.get("rows") or []) + self._drafts
        self._pay_day = (data.get("payment") or {}).get("day") or self._payments[0].get("day")
        bill = (data.get("bill") or {}).get("text") or ""
        words = (bill.strip() or (data.get("message") or "").strip()).splitlines()
        shown = " · ".join(x.strip() for x in words[:3] if x.strip())[:160]
        self.quote.setText(f"“{shown}”" if shown else "")
        self.quote.setVisible(bool(shown))
        self._fill()

    def visible_rows(self) -> list[dict[str, Any]]:
        rows = [r for r in self._rows
                if self.show_linked.isChecked() or is_open(r) or r["id"] in self._checked
                or r["id"] in set(self._current.get("row_ids") or [])]
        words = [w for w in self.search.text().lower().replace(",", "").split() if w]
        if words:
            def hay(r: dict[str, Any]) -> str:
                amt = f"{float(r.get('amount') or 0):.0f}"
                return f"{r.get('truck') or ''} {(r.get('truck') or '').replace(' ', '')} " \
                       f"{r.get('description') or ''} {amt} {r.get('serial') or ''}".lower()
            rows = [r for r in rows if all(w in hay(r) for w in words) or r["id"] in self._checked]
        pay_day = getattr(self, "_pay_day", None)
        rows.sort(key=lambda r: (r["id"] not in self._checked, not is_open(r),
                                 -int(r.get("score") or 0),
                                 r.get("day") != pay_day, r.get("day") or "", r.get("serial") or 0))
        return rows

    def _fill(self) -> None:
        rows = self.visible_rows()
        self._shown = rows
        t = self.table
        t.blockSignals(True)
        t.clearContents()
        t.setRowCount(len(rows))
        for i, r in enumerate(rows):
            box = QTableWidgetItem("")
            # Not ItemIsUserCheckable: with the cell padding Qt's own hit area misses the
            # drawn box. A click anywhere in the cell ticks instead (_tick_cell).
            box.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            box.setCheckState(Qt.Checked if r["id"] in self._checked else Qt.Unchecked)
            t.setItem(i, 0, box)
            t.setItem(i, 1, QTableWidgetItem(str(r.get("serial") or "")))
            t.setItem(i, 2, QTableWidgetItem(short_day(r.get("day") or "")))
            t.setItem(i, 3, QTableWidgetItem(r.get("truck") or "—"))
            desc = QTableWidgetItem(r.get("description") or "")
            desc.setToolTip(r.get("description") or "")
            t.setItem(i, 4, desc)
            amt = QTableWidgetItem(S.money(r.get("amount")))
            amt.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            t.setItem(i, 5, amt)
            if r.get("draft"):
                tag, tone = ("Not saved", "amber")
            elif not is_open(r):
                tag, tone = (r.get("status_label") or "Linked", "grey")
            elif int(r.get("score") or 0) >= SUGGEST_SCORE:
                tag, tone = ("Suggested", score_tone(int(r["score"])))
            else:
                tag, tone = ("", None)
            chip = QTableWidgetItem(tag)
            if tone:
                chip.setData(S.ROLE_TONE, tone)
            reasons = "+".join(r.get("reasons") or [])
            chip.setToolTip("On this PC's register draft: the link follows it when the register is saved"
                            if r.get("draft") else (f"Matches on {reasons}" if reasons else ""))
            t.setItem(i, 6, chip)
        t.blockSignals(False)
        self._paint_ticked()
        self._fit_table()
        if self._rows and not rows:
            self.empty.setText("No entries left to link here. Tick “Show linked too” to see the others.")
            self.empty.show()
        elif not self._rows:
            self.empty.setText("No register entries within 3 days of this payment.")
            self.empty.show()
        else:
            self.empty.hide()
        self._refresh_selection()

    def _fit_table(self) -> None:
        t = self.table
        n = max(1, min(MAX_VISIBLE, t.rowCount()))
        t.setFixedHeight(t.horizontalHeader().height() + n * t.verticalHeader().defaultSectionSize() + 2)
        t.setVisible(t.rowCount() > 0)
        self.adjustSize()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0 or not 0 <= item.row() < len(self._shown):
            return
        rid = self._shown[item.row()]["id"]
        if item.checkState() == Qt.Checked:
            self._checked.add(rid)
        else:
            self._checked.discard(rid)
        self._paint_ticked()
        self._refresh_selection()

    def _paint_ticked(self) -> None:
        """Ticked rows are tinted green; the highlight (selection) is apart from it."""
        t = self.table
        on, off = QBrush(QColor(TICKED_BG)), QBrush()
        t.blockSignals(True)
        for i, r in enumerate(self._shown):
            brush = on if r["id"] in self._checked else off
            for c in range(t.columnCount()):
                it = t.item(i, c)
                if it is not None:
                    it.setBackground(brush)
        t.blockSignals(False)

    def _tick_cell(self, row: int, col: int) -> None:
        """One click anywhere in the tick cell ticks / unticks the row."""
        if col != 0 or not 0 <= row < len(self._shown):
            return
        it = self.table.item(row, 0)
        if it is not None:
            it.setCheckState(Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)

    def _cell_clicked(self, row: int, col: int) -> None:
        """Double-click: tick / untick the row."""
        if col == 0 or not 0 <= row < len(self._shown):
            return
        it = self.table.item(row, 0)
        if it is not None:
            it.setCheckState(Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)

    # ── highlight & tick (Excel-like)

    def highlighted(self) -> list[dict[str, Any]]:
        idx = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [self._shown[i] for i in idx if 0 <= i < len(self._shown)]

    def set_ticks(self, rows: list[dict[str, Any]], on: bool) -> None:
        for r in rows:
            (self._checked.add if on else self._checked.discard)(r["id"])
        t = self.table
        t.blockSignals(True)
        for i, r in enumerate(self._shown):
            it = t.item(i, 0)
            if it is not None:
                it.setCheckState(Qt.Checked if r["id"] in self._checked else Qt.Unchecked)
        t.blockSignals(False)
        self._paint_ticked()
        self._refresh_selection()

    def build_menu(self) -> QMenu:
        menu = QMenu(self)
        hl = self.highlighted()
        n_on = sum(1 for r in hl if r["id"] in self._checked)
        if hl:
            menu.addAction(f"Tick highlighted ({len(hl)})\tSpace", lambda: self.set_ticks(hl, True)) \
                .setEnabled(n_on < len(hl))
            menu.addAction(f"Untick highlighted ({n_on})", lambda: self.set_ticks(hl, False)).setEnabled(n_on > 0)
            menu.addSeparator()
        menu.addAction(f"Tick all shown ({len(self._shown)})", lambda: self.set_ticks(list(self._shown), True)) \
            .setEnabled(bool(self._shown))
        menu.addAction(f"Clear all ticks ({len(self._checked)})", self.clear_ticks).setEnabled(bool(self._checked))
        menu.addSeparator()
        menu.addAction("Highlight all\tCtrl+A", self.table.selectAll)
        return menu

    def clear_ticks(self) -> None:
        by_id = {r["id"]: r for r in self._rows}
        self.set_ticks([by_id[i] for i in list(self._checked) if i in by_id], False)
        self._checked.clear()
        self._refresh_selection()

    def _show_menu(self, pos) -> None:
        self.build_menu().exec(self.table.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if obj is self.table and e.type() == QEvent.KeyPress and e.key() == Qt.Key_Space:
            hl = self.highlighted()
            if hl:  # Space: tick the highlighted rows (untick when all are ticked)
                self.set_ticks(hl, not all(r["id"] in self._checked for r in hl))
                return True
        return super().eventFilter(obj, e)

    def selected_total(self) -> float:
        by_id = {r["id"]: r for r in self._rows}
        return round(sum(float(by_id[i]["amount"]) for i in self._checked if i in by_id), 2)

    def _refresh_selection(self) -> None:
        hl = self.highlighted() if hasattr(self, "table") else []
        if len(hl) >= 2:  # like Excel's status bar
            self.hl_text.setText(f"Highlighted {len(hl)} · TZS {S.money(sum(float(r.get('amount') or 0) for r in hl))}")
        else:
            self.hl_text.setText("")
        n = len(self._checked)
        total = self.selected_total()
        if n:
            self.sum_text.setText(f"Ticked {n} entr{'ies' if n != 1 else 'y'} · TZS {S.money(total)}")
            text, tone = diff_text(self._pay_total, total)
            color = "#14632F" if tone == "green" else "#8A4B08"
            self.flag.setText(("✓ " if tone == "green" else "⚠ ") + text)
            self.flag.setStyleSheet(f"color:{color}; font:12px {S.FONT}; background:transparent;")
        else:
            self.sum_text.setText("Tick the entries this payment paid for")
            self.flag.setText("")
        self.ok.setText(f"Link {n} entr{'ies' if n != 1 else 'y'}" if n else "Link")
        self.ok.setEnabled(n > 0 and not self._busy)

    # ── submit

    def _submit(self) -> None:
        if self._busy or not self._checked:
            return
        from tahmeed.ui.async_utils import schedule_coro

        self._busy = True
        self.ok.setEnabled(False)
        self.ok.setText("Linking…")  # the page's toast may sit behind this dialog
        schedule_coro(self._do_submit())

    async def _do_submit(self) -> None:
        refs = [p["ref"] for p in self._payments]
        rows = sorted(self._checked)
        current_rows = set(self._current.get("row_ids") or [])
        accepted = bool(current_rows) and current_rows == set(rows) and \
            set(self._current.get("payment_refs") or []) == set(refs)
        result = await run_action(
            self,
            lambda: proof_service.create_link(rows, refs, diff_reason=None, note="", accepted=accepted),
            reopen_rows=rows + sorted(current_rows - set(rows)),
            busy="Linking", done="Linked",
        )
        self._busy = False
        if result is None:
            self._refresh_selection()
            return
        self.result_payload = result
        self.accept()

    def _mark(self, status: str, note: str | None = None) -> None:
        """More → Not ours (a short note is asked, kept in history)."""
        if note is None:
            title = "Not ours"
            value, ok = QInputDialog.getText(self, title, "Note (optional, kept in history):")
            if not ok:
                return
            note = (value or "").strip()
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._do_mark(status, note))

    async def _do_mark(self, status: str, note: str) -> None:
        refs = [p["ref"] for p in self._payments]
        result = await run_action(
            self, lambda: proof_service.set_status("payment", refs, status, note=note),
            reopen_rows=list(self._current.get("row_ids") or []),
            busy="Saving", done="Marked not ours" if status == "not_ours" else "Saved",
        )
        if result is None:
            return
        self.result_payload = result
        self.accept()


__all__ = ["LinkDialog", "diff_text", "is_open", "score_tone"]
