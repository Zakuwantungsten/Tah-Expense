"""Paid sheet dialog: the Excel (or pasted list) a payment paid.

One WhatsApp message often holds several confirmations, each paying one
block of an Excel the requester posted ("PKG AND CNL 15-12-26.xlsx"), and
the phone export often drops that file. Here the desk gives the sheet back:

* choose the Excel, or paste its lines (copied from Excel, or typed as
  ``T605 EDD 10,000``), and the server reads it into blocks;
* check and correct the lines in the table (add or remove lines, fix a
  truck or an amount, a block's title or phone);
* save: the analysis ties each block to the confirmation that paid it
  (phone and amount) and each line to its register row (truck and amount),
  and raises the lines the register is missing.

Sheets already kept for these days are listed, and can be removed.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services import proof_service
from tahmeed.ui.accountant.proof import style as S

COLS = ("Block", "Phone", "Truck", "Amount")


def _amount(text: str) -> float | None:
    raw = (text or "").replace(",", "").strip().lower()
    if not raw:
        return None
    k = raw.endswith("k")
    try:
        v = float(raw[:-1] if k else raw)
    except ValueError:
        return None
    return v * 1000 if k else v


def blocks_from_table(table: QTableWidget, totals: dict[tuple[str, str], float | None]) -> list[dict[str, Any]]:
    """The table's lines grouped into blocks (by block title and phone, in order)."""
    blocks: list[dict[str, Any]] = []
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for r in range(table.rowCount()):
        cell = [(table.item(r, c).text().strip() if table.item(r, c) else "") for c in range(len(COLS))]
        title, phone, truck, amount = cell
        if not truck:
            continue
        key = (title, phone)
        if key not in index:
            index[key] = {"title": title or f"Block {len(blocks) + 1}", "phone": phone or None,
                          "total": totals.get(key), "lines": []}
            blocks.append(index[key])
        index[key]["lines"].append({"truck": truck, "label": truck, "amount": _amount(amount)})
    for b in blocks:
        # A written total stands only while the lines still add up to it.
        lines = sum(x["amount"] or 0 for x in b["lines"])
        if b["total"] is not None and abs(lines - b["total"]) >= 1:
            b["total"] = None
    return blocks


class PaidSheetDialog(QDialog):
    """``defer=True``: do not save, keep the result in ``result`` (the upload
    dialog saves it after the exports are imported)."""

    def __init__(self, start: date, end: date, *, payment_refs: list[str] | None = None,
                 message_id: str | None = None, heading: str = "", defer: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Paid sheet")
        self.setModal(True)
        self.resize(720, 640)
        self._start, self._end = start, end
        self._refs = list(payment_refs or [])
        self._message_id = message_id
        self._defer = defer
        self._path = ""
        self._totals: dict[tuple[str, str], float | None] = {}
        self._token = 0
        self._busy = False
        self.result: dict[str, Any] | None = None
        self._build(heading)
        self._read_timer = QTimer(self)
        self._read_timer.setSingleShot(True)
        self._read_timer.setInterval(600)
        self._read_timer.timeout.connect(self._read_text)
        if not defer:
            from tahmeed.ui.async_utils import schedule_coro

            schedule_coro(self._load_kept())

    # ── build

    def _build(self, heading: str) -> None:
        self.setStyleSheet("QDialog { background:#fff; }")
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        root.addWidget(S.label("Paid sheet", size=16, weight=700))
        sub = heading or "The Excel a payment paid: each line is matched to its register row."
        root.addWidget(S.label(sub, color=S.MUTED, wrap=True))

        self.kept = QVBoxLayout()
        self.kept.setSpacing(4)
        root.addLayout(self.kept)

        src = QHBoxLayout()
        src.setSpacing(8)
        self.file_btn = S.ghost_button("Choose Excel…", size=12, pad="6px 12px")
        self.file_btn.clicked.connect(self._choose_file)
        src.addWidget(self.file_btn)
        self.file_label = S.label("or paste the lines below", color=S.MUTED)
        src.addWidget(self.file_label, 1)
        root.addLayout(src)

        self.paste = QPlainTextEdit()
        self.paste.setPlaceholderText(
            "Paste from Excel, or type one truck per line, e.g.\n"
            "MUCUBA COUNCIL\nT605 EDD 10,000\nT702 EHJ 10,000\nTOTAL 20,000\nPHONE 0622643096")
        self.paste.setFixedHeight(110)
        self.paste.setStyleSheet(
            f"QPlainTextEdit {{ font:12px {S.FONT}; border:1px solid {S.INPUT_BORDER}; border-radius:6px; padding:4px; }}")
        self.paste.textChanged.connect(self._text_changed)
        root.addWidget(self.paste)

        self.status = S.label("", color=S.MUTED, wrap=True)
        root.addWidget(self.status)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(list(COLS))
        S.style_table(self.table)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(lambda _it: self._summarise())
        root.addWidget(self.table, 1)

        edit = QHBoxLayout()
        edit.setSpacing(6)
        add = S.ghost_button("+ Line", size=12, pad="5px 10px")
        add.clicked.connect(self._add_line)
        rm = S.ghost_button("Remove line", size=12, pad="5px 10px")
        rm.clicked.connect(self._remove_lines)
        edit.addWidget(add)
        edit.addWidget(rm)
        edit.addStretch()
        root.addLayout(edit)

        self.summary = S.label("", color=S.TEXT_3, wrap=True)
        self.summary.setTextFormat(Qt.RichText)
        root.addWidget(self.summary)

        foot = QHBoxLayout()
        foot.addStretch()
        cancel = S.ghost_button("Cancel", pad="7px 14px")
        cancel.clicked.connect(self.reject)
        self.save_btn = S.primary_button("Add sheet" if self._defer else "Save && match", pad="7px 16px")
        self.save_btn.clicked.connect(self._save)
        self.save_btn.setEnabled(False)
        foot.addWidget(cancel)
        foot.addWidget(self.save_btn)
        root.addLayout(foot)

    # ── sheets already kept

    async def _load_kept(self) -> None:
        try:
            items = await proof_service.list_paid_sheets(self._start, self._end)
        except Exception:  # noqa: BLE001 — the list is a convenience
            return
        self._show_kept(items)

    def _show_kept(self, items: list[dict[str, Any]]) -> None:
        while self.kept.count():
            w = self.kept.takeAt(0).widget()
            if w is not None:
                S.drop(w)
        if not items:
            return
        self.kept.addWidget(S.label("Kept for these days", size=11, weight=600, color=S.MUTED))
        for sh in items:
            row = QFrame()
            row.setObjectName("kept")
            row.setStyleSheet(f"QFrame#kept {{ background:{S.HEAD_BG}; border:1px solid {S.BORDER}; border-radius:6px; }}")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(8, 4, 6, 4)
            blocks = sh.get("blocks") or []
            lines = sum(len(b.get("lines") or []) for b in blocks)
            lay.addWidget(S.label(f"{sh.get('name') or 'Paid sheet'} · {len(blocks)} block"
                                  f"{'s' if len(blocks) != 1 else ''} · {lines} lines"
                                  f" · {sh.get('created_by_name') or ''}", size=12), 1)
            rm = S.danger_button("Remove", size=11, pad="3px 8px")
            rm.clicked.connect(lambda _=False, sid=sh["_id"], n=sh.get("name") or "": self._remove_kept(sid, n))
            lay.addWidget(rm)
            self.kept.addWidget(row)

    def _remove_kept(self, sheet_id: str, name: str) -> None:
        if QMessageBox.question(self, "Remove paid sheet",
                                f"Remove “{name}”? Its lines are matched again without it.") != QMessageBox.Yes:
            return
        from tahmeed.ui.async_utils import schedule_coro

        async def go() -> None:
            try:
                await proof_service.delete_paid_sheet(sheet_id)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Paid sheet", f"Could not remove it: {exc}")
                return
            await self._load_kept()

        schedule_coro(go())

    # ── read

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Paid Excel", str(Path.home() / "Downloads"), "Excel (*.xlsx *.xlsm);;All files (*)")
        if not path:
            return
        self._path = path
        self.file_label.setText(Path(path).name)
        self.paste.blockSignals(True)
        self.paste.clear()
        self.paste.blockSignals(False)
        self._read(path=path)

    def _text_changed(self) -> None:
        if self.paste.toPlainText().strip():
            self._path = ""
            self.file_label.setText("or paste the lines below")
            self._read_timer.start()

    def _read_text(self) -> None:
        text = self.paste.toPlainText()
        if text.strip():
            self._read(text=text)

    def _read(self, *, path: str | None = None, text: str | None = None) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        self._token += 1
        token = self._token
        self.status.setText("Reading…")

        async def go() -> None:
            try:
                blocks = await proof_service.read_paid_sheet(path=path, text=text)
            except Exception as exc:  # noqa: BLE001
                if token == self._token:
                    self.status.setText(f"Could not read it: {exc}")
                return
            if token == self._token:
                self.set_blocks(blocks)

        schedule_coro(go())

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self._totals = {}
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for b in blocks:
            phone = f"0{b['phone']}" if b.get("phone") else ""
            self._totals[(b.get("title") or "", phone)] = b.get("total")
            for x in b.get("lines") or []:
                self._append(b.get("title") or "", phone, x.get("label") or x.get("truck") or "",
                             "" if x.get("amount") is None else f"{float(x['amount']):,.0f}")
        self.table.blockSignals(False)
        n = sum(len(b.get("lines") or []) for b in blocks)
        self.status.setText(f"{len(blocks)} block{'s' if len(blocks) != 1 else ''}, {n} lines read. "
                            "Check them; any cell can be corrected." if blocks
                            else "No truck lines found: each line needs a truck number.")
        self._summarise()

    def _append(self, *cells: str) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, v in enumerate(cells):
            it = QTableWidgetItem(v)
            if c == 3:
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(r, c, it)

    def _add_line(self) -> None:
        r = self.table.currentRow()
        prev = [(self.table.item(r, c).text() if r >= 0 and self.table.item(r, c) else "") for c in (0, 1)]
        if r < 0 and self.table.rowCount():
            last = self.table.rowCount() - 1
            prev = [self.table.item(last, c).text() if self.table.item(last, c) else "" for c in (0, 1)]
        self._append(prev[0], prev[1], "", "")
        self.table.setCurrentCell(self.table.rowCount() - 1, 2)
        self.table.editItem(self.table.item(self.table.rowCount() - 1, 2))

    def _remove_lines(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)
        self._summarise()

    def blocks(self) -> list[dict[str, Any]]:
        return blocks_from_table(self.table, self._totals)

    def _summarise(self) -> None:
        blocks = self.blocks()
        parts = []
        for b in blocks:
            lines = sum(x["amount"] or 0 for x in b["lines"])
            no_amount = sum(1 for x in b["lines"] if x["amount"] is None)
            phone = f" · {b['phone']}" if b.get("phone") else ""
            warn = f" · <span style='color:{S.RED}'>{no_amount} without amount</span>" if no_amount else ""
            parts.append(f"<b>{b['title']}</b>{phone} · {len(b['lines'])} lines · "
                         f"<b>{S.money(lines)}</b>{warn}")
        self.summary.setText("<br>".join(parts))
        self.save_btn.setEnabled(bool(blocks) and not self._busy)

    # ── save

    def _save(self) -> None:
        blocks = self.blocks()
        if not blocks:
            return
        name = Path(self._path).name if self._path else "Pasted list"
        if self._defer:
            self.result = {"name": name, "path": self._path or None, "blocks": blocks,
                           "text": None if self._path else self.paste.toPlainText()}
            self.accept()
            return
        from tahmeed.ui.async_utils import schedule_coro

        self._busy = True
        self.save_btn.setEnabled(False)
        self.status.setText("Saving and matching…")

        async def go() -> None:
            try:
                await proof_service.create_paid_sheet(
                    self._start, self._end, path=self._path or None,
                    text=None if self._path else self.paste.toPlainText(), blocks=blocks,
                    payment_refs=self._refs, message_id=self._message_id, name=name)
            except Exception as exc:  # noqa: BLE001
                self._busy = False
                self.status.setText(f"Not saved: {exc}")
                self._summarise()
                return
            self.accept()

        schedule_coro(go())


__all__ = ["PaidSheetDialog", "blocks_from_table"]
