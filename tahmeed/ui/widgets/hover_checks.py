"""Windows 11 File Explorer "item check boxes" for a QTableWidget.

The box lives in a gutter at the left of column 0:

* hidden until the mouse is over the row,
* ticked (and kept visible) on selected rows,
* shown on every row while two or more rows are selected,
* clicking it toggles just that row, like Ctrl+click, so folders and files
  can be bulk-selected with the mouse alone.

The tick *is* the row selection, so every existing "selected rows" code path
keeps working unchanged.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QItemSelectionModel, QModelIndex, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
)

_BOX = 15
_PAD = 7
GUTTER = _PAD * 2 + _BOX
_ACCENT = QColor("#0077C5")
_EDGE = QColor("#8A8F98")


class HoverCheckDelegate(QStyledItemDelegate):
    def __init__(self, table: QTableWidget, column: int = 0) -> None:
        super().__init__(table)
        self._table = table
        self._column = column
        self._hover = -1
        table.setMouseTracking(True)
        table.viewport().installEventFilter(self)
        table.itemSelectionChanged.connect(table.viewport().update)
        table.setItemDelegateForColumn(column, self)

    # ── state ─────────────────────────────────────────────────────────────

    @property
    def hovered_row(self) -> int:
        return self._hover

    def _selected_rows(self) -> set[int]:
        model = self._table.selectionModel()
        if model is None:
            return set()
        return {ix.row() for ix in model.selectedRows()} or {
            ix.row() for ix in model.selectedIndexes()
        }

    def box_visible(self, row: int) -> bool:
        rows = self._selected_rows()
        return row in rows or row == self._hover or len(rows) > 1

    @staticmethod
    def box_rect(cell: QRect) -> QRect:
        return QRect(cell.left() + _PAD, cell.center().y() - _BOX // 2 + 1, _BOX, _BOX)

    def toggle_row(self, row: int) -> None:
        model = self._table.selectionModel()
        index = self._table.model().index(row, self._column)
        model.select(
            index,
            QItemSelectionModel.SelectionFlag.Toggle
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        model.setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)

    # ── events ────────────────────────────────────────────────────────────

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.MouseMove:
            row = self._table.rowAt(int(event.position().y()))
            if row != self._hover:
                self._hover = row
                self._table.viewport().update()
        elif kind == QEvent.Type.Leave:
            if self._hover != -1:
                self._hover = -1
                self._table.viewport().update()
        return False

    def editorEvent(self, event, model, option, index: QModelIndex) -> bool:  # noqa: N802
        kind = event.type()
        if kind not in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.MouseButtonDblClick,
        ):
            return super().editorEvent(event, model, option, index)
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        hit = self.box_rect(option.rect).adjusted(-4, -4, 4, 4)
        if not hit.contains(event.position().toPoint()):
            return False
        if kind == QEvent.Type.MouseButtonPress:
            self.toggle_row(index.row())
        return True  # the box click never also re-selects / opens the row

    # ── painting ──────────────────────────────────────────────────────────

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget or self._table
        style = widget.style()
        # 1) Row background / selection over the whole cell (gutter included)
        bg = QStyleOptionViewItem(opt)
        bg.text = ""
        bg.icon = QIcon()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, bg, painter, widget)
        # 2) Icon + text shifted right of the gutter
        body = QStyleOptionViewItem(opt)
        body.rect = opt.rect.adjusted(GUTTER - _PAD, 0, 0, 0)
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, body, painter, widget)
        # 3) The check box
        row = index.row()
        if not self.box_visible(row):
            return
        checked = row in self._selected_rows()
        r = self.box_rect(opt.rect)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(r.adjusted(0, 0, -1, -1), 3, 3)
        if checked:
            painter.fillPath(path, _ACCENT)
            pen = QPen(QColor("#FFFFFF"))
            pen.setWidthF(1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            x, y, w, h = r.x(), r.y(), r.width(), r.height()
            tick = QPainterPath(QPointF(x + w * 0.24, y + h * 0.52))
            tick.lineTo(QPointF(x + w * 0.43, y + h * 0.70))
            tick.lineTo(QPointF(x + w * 0.76, y + h * 0.32))
            painter.drawPath(tick)
        else:
            painter.fillPath(path, QColor("#FFFFFF"))
            pen = QPen(_EDGE)
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.drawPath(path)
        painter.restore()

    def sizeHint(self, option, index):  # noqa: N802
        size = super().sizeHint(option, index)
        size.setWidth(size.width() + GUTTER)
        return size


def install_hover_checks(table: QTableWidget, column: int = 0) -> HoverCheckDelegate:
    """Add Windows 11 hover check boxes to *table* (selection = ticks)."""
    return HoverCheckDelegate(table, column)
