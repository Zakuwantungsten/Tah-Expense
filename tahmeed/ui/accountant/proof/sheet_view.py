"""In-app look at a spreadsheet sent in the chat (.xlsx / .xlsm / .csv).

Read only and capped (``MAX_ROWS`` × ``MAX_COLS`` per sheet): enough to see
what the file says next to the conversation; Open opens the whole file in the
system app (Excel). Old ``.xls`` files are not read here (openpyxl cannot):
those open in the system app only.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QTabBar, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from tahmeed.ui.accountant.proof import style as S

SHEET_EXT = {".xlsx", ".xlsm", ".csv"}
MAX_ROWS = 300
MAX_COLS = 30


def is_sheet(name: str) -> bool:
    return Path(name or "").suffix.lower() in SHEET_EXT


def _text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%d %b %Y %H:%M") if (v.hour or v.minute) else v.strftime("%d %b %Y")
    if isinstance(v, date):
        return v.strftime("%d %b %Y")
    if isinstance(v, float):
        return f"{v:,.0f}" if v.is_integer() else f"{v:,.2f}"
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:,}" if abs(v) >= 10000 else str(v)
    return str(v).strip()


def _trim(rows: list[list[str]]) -> list[list[str]]:
    """Drop empty rows at the end and empty columns at the right."""
    while rows and not any(rows[-1]):
        rows.pop()
    width = max((max((i + 1 for i, c in enumerate(r) if c), default=0) for r in rows), default=0)
    return [r[:width] + [""] * (width - len(r[:width])) for r in rows]


def read_sheets(data: bytes, name: str) -> tuple[list[tuple[str, list[list[str]]]], bool]:
    """``([(sheet name, rows)], cut)``: the cells as text; ``cut`` when capped."""
    cut = False
    if Path(name).suffix.lower() == ".csv":
        text = data.decode("utf-8-sig", errors="replace")
        rows = []
        for i, r in enumerate(csv.reader(io.StringIO(text))):
            if i >= MAX_ROWS:
                cut = True
                break
            cut = cut or len(r) > MAX_COLS
            rows.append([c.strip() for c in r[:MAX_COLS]])
        return [(Path(name).stem or "Sheet", _trim(rows))], cut
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        out = []
        for ws in wb.worksheets:
            rows = []
            for i, r in enumerate(ws.iter_rows(values_only=True)):
                if i >= MAX_ROWS:
                    cut = True
                    break
                cut = cut or (len(r) > MAX_COLS and any(v is not None for v in r[MAX_COLS:]))
                rows.append([_text(v) for v in r[:MAX_COLS]])
            out.append((ws.title, _trim(rows)))
        return out, cut
    finally:
        wb.close()


def _col_name(i: int) -> str:
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


class SheetView(QWidget):
    """Sheet tabs over a plain read-only grid (A, B, C… / 1, 2, 3…)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.tabs = QTabBar()
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.setStyleSheet(
            f"QTabBar::tab {{ font:11px {S.FONT}; padding:3px 10px; color:{S.TEXT_3};"
            f" border:1px solid {S.BORDER}; border-bottom:none; background:{S.HEAD_BG}; }}"
            f"QTabBar::tab:selected {{ background:#fff; color:{S.TEXT}; font-weight:600; }}"
        )
        self.grid = QTableWidget(0, 0)
        self.grid.setEditTriggers(QTableWidget.NoEditTriggers)
        self.grid.setWordWrap(False)
        self.grid.setStyleSheet(
            f"QTableWidget {{ font:11px {S.FONT}; gridline-color:#E5E7EB; border:1px solid {S.BORDER}; }}"
            f"QHeaderView::section {{ font:10px {S.FONT}; color:{S.TEXT_3}; background:{S.HEAD_BG};"
            f" border:none; border-right:1px solid #E5E7EB; border-bottom:1px solid #E5E7EB; padding:1px 4px; }}"
        )
        self.grid.verticalHeader().setDefaultSectionSize(20)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        lay.addWidget(self.tabs)
        lay.addWidget(self.grid, 1)
        self._sheets: list[tuple[str, list[list[str]]]] = []
        self.tabs.currentChanged.connect(self._show)

    def set_sheets(self, sheets: list[tuple[str, list[list[str]]]]) -> None:
        self._sheets = sheets
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        for title, _rows in sheets:
            self.tabs.addTab(title)
        self.tabs.blockSignals(False)
        self.tabs.setVisible(len(sheets) > 1)
        self._show(0)

    def _show(self, index: int) -> None:
        rows = self._sheets[index][1] if 0 <= index < len(self._sheets) else []
        width = max((len(r) for r in rows), default=0)
        g = self.grid
        g.setUpdatesEnabled(False)
        g.clear()
        g.setRowCount(len(rows))
        g.setColumnCount(width)
        g.setHorizontalHeaderLabels([_col_name(c) for c in range(width)])
        for i, r in enumerate(rows):
            for c, v in enumerate(r):
                if v:
                    it = QTableWidgetItem(v)
                    if v.replace(",", "").replace(".", "", 1).lstrip("-").isdigit():
                        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    g.setItem(i, c, it)
        g.resizeColumnsToContents()
        for c in range(width):
            g.setColumnWidth(c, min(g.columnWidth(c), 220))
        g.setUpdatesEnabled(True)
