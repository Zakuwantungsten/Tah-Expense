"""Truck / Fuel Overview filter bar: Source list stays open, wheel can't flip filters."""

from __future__ import annotations

import sys

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


@pytest.fixture
def page(monkeypatch):
    app = QApplication.instance() or QApplication(sys.argv)
    from tahmeed.ui.accountant import truck_overview as to

    monkeypatch.setattr(to.TruckOverviewWidget, "_reset_and_load", lambda self: None)
    w = to.TruckOverviewWidget()
    w.resize(1600, 900)
    w.show()
    QTest.qWait(50)
    yield w
    w.close()
    app.processEvents()


def _wheel_down(widget) -> None:
    pos = QPointF(widget.width() / 2, widget.height() / 2)
    ev = QWheelEvent(
        pos, widget.mapToGlobal(pos), QPoint(0, 0), QPoint(0, -120),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )
    QApplication.sendEvent(widget, ev)


def test_wheel_over_month_does_not_switch_to_january(page):
    """Scrolling across the bar used to turn All Months into January."""
    page._truck_edit.setFocus()
    before = (page._from_date.date(), page._to_date.date())
    _wheel_down(page._month_cb)
    _wheel_down(page._year_cb)
    _wheel_down(page._from_date)
    assert page._month_cb.currentIndex() == 0
    assert (page._from_date.date(), page._to_date.date()) == before


def test_wheel_still_works_on_a_focused_box(page):
    page._month_cb.setFocus()
    QTest.qWait(20)
    if not page._month_cb.hasFocus():
        pytest.skip("platform did not give focus")
    _wheel_down(page._month_cb)
    assert page._month_cb.currentIndex() == 1


def _release(widget) -> None:
    ev = QMouseEvent(
        QEvent.MouseButtonRelease, QPointF(2, 2), QPointF(widget.mapToGlobal(QPoint(2, 2))),
        Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
    )
    QApplication.sendEvent(widget, ev)


def test_source_list_ignores_release_of_opening_click(page):
    cb = page._source_cb
    cb.showPopup()
    cb._swallow_open_release = True  # as when opened by a real mouse press
    QTest.qWait(250)                 # past the old 0.2 s guard
    _release(cb.view().parentWidget())
    assert cb.view().isVisible(), "opening release closed the Source list"
    cb.hidePopup()


def test_source_list_opening_release_over_item_does_not_toggle(page):
    cb = page._source_cb
    cb.showPopup()
    cb._swallow_open_release = True
    QTest.qWait(50)
    vp = cb.view().viewport()
    rect = cb.view().visualRect(cb.model().index(1, 0))
    ev = QMouseEvent(
        QEvent.MouseButtonRelease, QPointF(rect.center()),
        QPointF(vp.mapToGlobal(rect.center())),
        Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
    )
    QApplication.sendEvent(vp, ev)
    assert cb.selected_keys() == []  # still All Sources
    cb.hidePopup()
