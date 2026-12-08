"""Master Expenses reloads: years once, stale loads cancelled, no scroll count."""

from __future__ import annotations

import asyncio
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import tahmeed.services.accountant_service as svc
from tahmeed.services.accountant_service import MasterPage


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


class _Boot:
    totals = {"tzs": 0, "usd": 0, "refund": 0}
    trucks = []
    categories = []
    month_totals = {}


def _patch(monkeypatch, *, page_delay: float = 0.0) -> dict:
    calls = {"years": 0, "pages": [], "cancelled": 0}

    async def years():
        calls["years"] += 1
        return [2026]

    async def page(**kw):
        calls["pages"].append(kw)
        try:
            await asyncio.sleep(page_delay)
        except asyncio.CancelledError:
            calls["cancelled"] += 1
            raise
        return MasterPage(items=[], total=0, cashier_names={})

    async def boot(**_kw):
        return _Boot()

    monkeypatch.setattr(svc, "get_master_available_years", years)
    monkeypatch.setattr(svc, "get_master_page", page)
    monkeypatch.setattr(svc, "get_master_bootstrap", boot)
    return calls


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)
    finally:
        asyncio.set_event_loop(None)
        loop.close()


async def _settle(widget) -> None:
    for _ in range(20):
        await asyncio.sleep(0)
    for task in (widget._load_task, widget._bg_task):
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass


def test_years_fetched_once_across_filter_reloads(monkeypatch) -> None:
    _app()
    calls = _patch(monkeypatch)
    from tahmeed.ui.accountant.master_expenses import MasterExpensesWidget

    w = MasterExpensesWidget()

    async def go():
        for _ in range(3):  # e.g. three search debounces
            w._reset_and_load()
            await _settle(w)
        w.refresh()  # explicit Refresh re-reads years
        await _settle(w)

    _run(go())
    assert calls["years"] == 2
    assert len(calls["pages"]) == 4
    w.deleteLater()


def test_new_reload_cancels_superseded_page_request(monkeypatch) -> None:
    _app()
    calls = _patch(monkeypatch, page_delay=0.2)
    from tahmeed.ui.accountant.master_expenses import MasterExpensesWidget

    w = MasterExpensesWidget()

    async def go():
        w._reset_and_load()
        for _ in range(10):
            await asyncio.sleep(0)
        assert calls["pages"], "first page request should be in flight"
        w._reset_and_load()  # user typed more / applied another filter
        await _settle(w)

    _run(go())
    assert calls["cancelled"] == 1
    assert len(calls["pages"]) == 2
    w.deleteLater()


def test_scroll_page_requests_no_total(monkeypatch) -> None:
    _app()
    calls = _patch(monkeypatch)
    from tahmeed.ui.accountant.master_expenses import MasterExpensesWidget

    w = MasterExpensesWidget()
    w._loaded, w._total = 50, 500
    _run(w._load_more())
    assert calls["pages"][-1]["include_total"] is False
    assert calls["pages"][-1]["skip"] == 50
    assert w._total == 500
    w.deleteLater()
