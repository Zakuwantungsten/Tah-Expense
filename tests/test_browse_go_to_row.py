"""Browse → double-click a row opens its register day and selects that row."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from bson import ObjectId

pytest.importorskip("PySide6")

from tests.test_register_view_draft import _tx, qapp, register  # noqa: F401


def _browse_tx(**kw):
    from tahmeed.models.transaction import Transaction

    base = dict(
        _id=ObjectId(),
        date=datetime(2026, 8, 3),
        description="DIESEL",
        truck_number="YARD",
        amount=1000.0,
        register_status="submitted",
    )
    base.update(kw)
    return Transaction(**base)


def _emitted(tx, term="DIESEL"):
    from tahmeed.ui.cashier.transactions_table import TransactionBrowser

    fake = MagicMock()
    TransactionBrowser._emit_go_to_tx(fake, tx, term)
    assert fake.go_to_tx.emit.call_count == 1
    return fake.go_to_tx.emit.call_args.args


def test_go_to_uses_register_day_not_excel_date():
    """Row typed 03 Aug but filed on the 08 Aug register opens 08 Aug."""
    tx = _browse_tx(import_primary_date=datetime(2026, 8, 8))
    d, term, tx_id, view = _emitted(tx)
    assert d == date(2026, 8, 8)
    assert term == "DIESEL"
    assert tx_id == str(tx._id)
    assert view == "merged"


def test_go_to_manual_row_without_primary_uses_excel_date():
    tx = _browse_tx()
    d, _term, _tx_id, view = _emitted(tx)
    assert d == date(2026, 8, 3)
    assert view == "merged"


def test_go_to_parked_row_opens_parked_view():
    """Merged hides parked rows, so a parked result opens on Parked."""
    tx = _browse_tx(register_status="parked", import_primary_date=datetime(2026, 8, 8))
    d, _term, _tx_id, view = _emitted(tx)
    assert d == date(2026, 8, 8)
    assert view == "parked"


def test_date_cell_tooltip_names_register_day_when_different(qapp):
    from tahmeed.ui.cashier.transactions_table import _date_cell

    moved = _date_cell(
        _browse_tx(import_primary_date=datetime(2026, 8, 8)), "#ffffff"
    )
    assert moved.text() == "03/08/2026"
    assert "08/08/2026" in moved.toolTip()

    same = _date_cell(
        _browse_tx(import_primary_date=datetime(2026, 8, 3)), "#ffffff"
    )
    assert same.toolTip() == ""


def test_highlight_selects_exact_row_not_first_text_match(register):
    """Two DIESEL rows: the clicked id wins over the first text match."""
    from tahmeed.ui.cashier.register_delegates import COL_DESC

    first = _tx(register, desc="DIESEL")
    second = _tx(register, desc="DIESEL")
    register._populate([first, second])

    register.scroll_and_highlight("DIESEL", tx_id=str(second._id))
    assert register._table.currentRow() == 1
    assert register._table.item(1, COL_DESC).text() == "DIESEL"


def test_highlight_falls_back_to_text_when_id_not_shown(register):
    first = _tx(register, desc="DIESEL")
    other = _tx(register, desc="TOLLS")
    register._populate([first, other])

    register.scroll_and_highlight("TOLLS", tx_id=str(ObjectId()))
    assert register._table.currentRow() == 1


def test_navigate_with_tx_id_queues_exact_row_highlight(register, monkeypatch):
    """Same-day jump with only an id must still reload and highlight."""
    calls: list = []
    monkeypatch.setattr(register, "_load_date", lambda d: calls.append(d))
    monkeypatch.setattr(
        "tahmeed.ui.cashier.excel_grid.asyncio.ensure_future", lambda c: c
    )
    tx_id = str(ObjectId())

    assert register.navigate_to_date(
        register._current_date, highlight_term="", highlight_tx_id=tx_id,
        view_mode="merged",
    )
    assert calls == [register._current_date]
    assert register._view_mode == "merged"
    assert register._pending_highlight_tx_id == tx_id


def test_navigate_from_skipped_clears_skipped_mode(register, monkeypatch):
    """Browse jump while Skipped is showing must not paint an empty Merged."""
    monkeypatch.setattr(register, "_load_date", lambda d: None)
    monkeypatch.setattr(
        "tahmeed.ui.cashier.excel_grid.asyncio.ensure_future", lambda c: c
    )
    register._local_skipped = [{
        "client_row_id": "skip-1",
        "cells": {"1": "SKIP ME", "5": "500"},
        "pending_meta": {"skipped": True, "client_row_id": "skip-1"},
    }]
    register._day_tx_stale = False
    register._day_tx_cache = []
    register._day_tx_cache_key = register._make_day_cache_key(
        register._current_date, merged=False, upload_id=""
    )
    register.set_view_mode("skipped")
    assert register._skipped_mode
    # Skipped rows are local follow-ups; leaving the tab must not prompt here.
    monkeypatch.setattr(register, "_prompt_unsaved_work", lambda _m: "discard")

    register.navigate_to_date(
        register._current_date + timedelta(days=1),
        highlight_tx_id=str(ObjectId()),
        view_mode="merged",
    )
    assert register._view_mode == "merged"
    assert register._merged_mode
    assert not register._skipped_mode
    assert [e["client_row_id"] for e in register._local_skipped] == ["skip-1"]


def test_parked_switch_keeps_pending_highlight(register):
    """Blank Parked paint before the load must not eat the Browse highlight."""
    register._pending_highlight = "DIESEL"
    register._pending_highlight_tx_id = "abc"
    register._apply_navigate_view_mode("parked")
    assert register._pending_highlight == "DIESEL"
    assert register._pending_highlight_tx_id == "abc"
