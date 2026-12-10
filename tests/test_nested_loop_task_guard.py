"""A modal / nested Qt loop inside one Task must not break other Tasks' wakeups.

Under Python 3.12+ qasync used to step a second Task inside the first one's
nested loop → ``RuntimeError: Cannot enter into task`` → the wakeup was lost
(in-flight HTTP reads failed as ``ReadError`` → false "Cannot reach the API").
"""
from __future__ import annotations

import asyncio
import sys

import pytest


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    return app


def _run_scenario(loop) -> tuple[list, list]:
    from PySide6.QtCore import QEventLoop, QTimer

    errors: list = []
    order: list = []
    loop.set_exception_handler(lambda _l, ctx: errors.append(ctx.get("exception")))

    async def background() -> None:
        await asyncio.sleep(0.01)  # wakes while the "modal" below is open
        order.append("background")

    async def with_modal() -> None:
        await asyncio.sleep(0)
        nested = QEventLoop()
        QTimer.singleShot(150, nested.quit)
        nested.exec()  # what dialog.exec() / QMessageBox do
        order.append("modal closed")
        await asyncio.sleep(0.05)

    async def main() -> None:
        bg = loop.create_task(background())
        await with_modal()
        await asyncio.wait_for(bg, 1.0)

    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(main())
    finally:
        asyncio.set_event_loop(None)
        loop.close()
    return errors, order


def test_nesting_safe_loop_defers_wakeup_until_modal_closes(qapp):
    from tahmeed.ui.async_utils import make_event_loop

    errors, order = _run_scenario(make_event_loop(qapp))

    assert [e for e in errors if isinstance(e, RuntimeError)] == []
    assert order == ["modal closed", "background"]


def test_single_transport_failure_while_paused_is_not_red():
    from tahmeed.services.connectivity_service import (
        ConnectivityStatus,
        connectivity_monitor,
    )
    from tahmeed.signals import app_signals

    mon = connectivity_monitor
    mon.stop()
    mon._started = True
    mon.pause()
    published: list[ConnectivityStatus] = []
    app_signals.connectivity_changed.connect(published.append)
    try:
        mon.report_transport_failure(detail="connection_error")
        assert published == []
        mon.report_transport_failure(detail="connection_error")
        assert len(published) == 1 and not published[0].online
        mon.report_transport_success()
        assert published[-1].online
    finally:
        app_signals.connectivity_changed.disconnect(published.append)
        mon.stop()
