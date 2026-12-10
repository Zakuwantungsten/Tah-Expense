"""Range fills on saved rows in Edit mode: Ctrl+Enter, Ctrl+D, Ctrl+R, fill handle."""
from __future__ import annotations

import pytest

from tests.test_excel_grid_clear_range import qapp, register  # noqa: F401  (fixtures)


def _select(reg, top, left, bottom, right, current=None):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QTableWidgetSelectionRange

    reg._table.clearSelection()
    if current is not None:
        reg._table.setCurrentCell(*current, QItemSelectionModel.NoUpdate)
    reg._table.setRangeSelected(QTableWidgetSelectionRange(top, left, bottom, right), True)


def _press(reg, key, mods=None):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    reg._table_key_press(
        QKeyEvent(QEvent.KeyPress, key, mods if mods is not None else Qt.ControlModifier)
    )


def _usd(reg, r):
    from tahmeed.ui.cashier.register_delegates import COL_USD

    return reg._table.item(r, COL_USD).text()


def test_ctrl_enter_spreads_current_value_over_saved_range(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_USD

    register._edit_mode = True
    register._table.item(0, COL_USD).setText("-7,500.00")
    _select(register, 0, COL_USD, 2, COL_USD, current=(0, COL_USD))
    _press(register, Qt.Key_Return)

    assert [_usd(register, r) for r in range(3)] == ["-7,500.00"] * 3
    assert register._dirty_rows == {0, 1, 2}  # row 0: the value typed in


def test_ctrl_enter_leaves_saved_rows_alone_outside_edit_mode(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_USD

    register._table.item(0, COL_USD).setText("-7,500.00")
    _select(register, 0, COL_USD, 2, COL_USD, current=(0, COL_USD))
    _press(register, Qt.Key_Return)

    assert [_usd(register, r) for r in (1, 2)] == ["-5,000.00"] * 2
    assert register._dirty_rows == set()


def test_ctrl_d_fills_down_saved_rows_in_edit_mode(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_USD

    register._edit_mode = True
    register._table.item(0, COL_USD).setText("-1,200.00")
    _select(register, 0, COL_USD, 2, COL_USD)
    _press(register, Qt.Key_D)

    assert [_usd(register, r) for r in range(3)] == ["-1,200.00"] * 3
    assert register._dirty_rows == {0, 1, 2}  # row 0: the value typed in


def test_ctrl_d_leaves_saved_rows_alone_outside_edit_mode(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_USD

    register._table.item(0, COL_USD).setText("-1,200.00")
    _select(register, 0, COL_USD, 2, COL_USD)
    _press(register, Qt.Key_D)

    assert [_usd(register, r) for r in (1, 2)] == ["-5,000.00"] * 2
    assert register._dirty_rows == set()


def test_ctrl_r_fills_right_on_saved_rows_in_edit_mode(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_DESC, COL_ITEM

    register._edit_mode = True
    lo, hi = sorted((COL_ITEM, COL_DESC))
    _select(register, 0, lo, 0, hi)
    _press(register, Qt.Key_R)

    src = register._table.item(0, lo).text()
    assert register._table.item(0, hi).text() == src
    assert register._dirty_rows == {0}


def test_fill_handle_drag_fills_saved_rows_in_edit_mode(register):
    from tahmeed.ui.cashier.register_delegates import COL_USD

    register._edit_mode = True
    register._table.item(0, COL_USD).setText("-3,000.00")
    register._apply_fill_drag((0, COL_USD, 0, COL_USD), (2, COL_USD))

    assert [_usd(register, r) for r in range(3)] == ["-3,000.00"] * 3
    assert register._dirty_rows == {0, 1, 2}  # row 0: the value typed in


def test_undo_reverts_a_fill_down(register):
    from PySide6.QtCore import Qt

    from tahmeed.ui.cashier.register_delegates import COL_USD

    register._edit_mode = True
    register._table.item(0, COL_USD).setText("-1,200.00")
    _select(register, 0, COL_USD, 2, COL_USD)
    _press(register, Qt.Key_D)
    register._undo()

    assert [_usd(register, r) for r in (1, 2)] == ["-5,000.00"] * 2
