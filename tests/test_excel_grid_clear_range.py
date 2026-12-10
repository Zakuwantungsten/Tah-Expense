"""Delete / Backspace clears a whole cell range (Excel-style), incl. saved rows in Edit mode."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    return app


@pytest.fixture
def register(qapp, monkeypatch):
    monkeypatch.setattr(
        "tahmeed.ui.cashier.excel_grid.asyncio.ensure_future",
        lambda *_a, **_k: None,
    )
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QTableWidgetItem

    from tahmeed.ui.cashier.excel_grid import DailyRegister
    from tahmeed.ui.cashier.register_delegates import (
        COL_CASHIER,
        COL_DESC,
        COL_ITEM,
        COL_USD,
    )

    user = MagicMock()
    user._id = "cashier-1"
    reg = DailyRegister(user, [])
    reg._merged_mode = True
    reg._edit_mode = False
    reg._table.setRowCount(6)
    reg._saved_count = 3
    reg._saved_ids = {r: f"tx-{r}" for r in range(3)}
    reg._saved_txs = {
        r: SimpleNamespace(
            _id=f"tx-{r}", cashier_id="c-a", register_status="draft", verified=False
        )
        for r in range(3)
    }

    def _put(row, col, text, readonly=False):
        it = QTableWidgetItem(text)
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if not readonly:
            flags |= Qt.ItemIsEditable
        it.setFlags(flags)
        reg._table.setItem(row, col, it)

    for r in range(3):
        _put(r, COL_ITEM, "TRANSPORT CHARGES")
        _put(r, COL_DESC, "POSHO")
        _put(r, COL_USD, "-5,000.00")
        _put(r, COL_CASHIER, "Tungsten", readonly=True)
    reg._init_editable_rows(3, 6)
    return reg


def _select_column_range(reg, col, top, bottom):
    from PySide6.QtWidgets import QTableWidgetSelectionRange

    reg._table.clearSelection()
    reg._table.setRangeSelected(QTableWidgetSelectionRange(top, col, bottom, col), True)


def _press(reg, key):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    reg._table_key_press(QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))


@pytest.mark.parametrize("key_name", ["Key_Delete", "Key_Backspace"])
def test_delete_clears_whole_range_on_saved_rows_in_edit_mode(register, key_name):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_DESC, COL_USD

    register._edit_mode = True
    _select_column_range(register, COL_USD, 0, 2)
    _press(register, getattr(Qt, key_name))

    for r in range(3):
        assert register._table.item(r, COL_USD).text() == ""
        # Only the selected column is touched.
        assert register._table.item(r, COL_DESC).text() == "POSHO"
    assert register._dirty_rows == {0, 1, 2}


def test_delete_leaves_saved_rows_alone_outside_edit_mode(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_USD

    _select_column_range(register, COL_USD, 0, 2)
    _press(register, Qt.Key_Delete)

    for r in range(3):
        assert register._table.item(r, COL_USD).text() == "-5,000.00"
    assert register._dirty_rows == set()


def test_delete_skips_readonly_cashier_column(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_CASHIER

    register._edit_mode = True
    _select_column_range(register, COL_CASHIER, 0, 2)
    _press(register, Qt.Key_Delete)

    for r in range(3):
        assert register._table.item(r, COL_CASHIER).text() == "Tungsten"


def test_undo_restores_a_cleared_range(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_USD

    register._edit_mode = True
    _select_column_range(register, COL_USD, 0, 2)
    _press(register, Qt.Key_Delete)
    register._undo()

    for r in range(3):
        assert register._table.item(r, COL_USD).text() == "-5,000.00"
