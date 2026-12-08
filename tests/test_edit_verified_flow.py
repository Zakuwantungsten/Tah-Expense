"""Editing submitted / verified rows: status routing, parked follow-up, outbox ACK."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from bson import ObjectId

pytest.importorskip("PySide6")

from tests.test_register_view_draft import _tx, qapp, register  # noqa: F401


def _status(orig, new="draft"):
    from tahmeed.ui.cashier.excel_grid import DailyRegister

    return DailyRegister._edit_save_status(orig, {"register_status": new})


# ── Status an edited saved row is written back with ─────────────────────────


def test_verified_edit_goes_straight_to_verify(register):
    tx = _tx(register)
    tx.register_status = "submitted"
    tx.verified = True
    assert _status(tx) == "submitted"


def test_re_editing_pending_clone_stays_in_verify(register):
    """Second edit of the same row hits the clone; it must not fall to Drafts."""
    clone = _tx(register)
    clone.register_status = "submitted"
    clone.original_transaction_id = ObjectId()
    clone.edited_after_verification = True
    assert _status(clone) == "submitted"


def test_submitted_unverified_edit_stays_submitted(register):
    tx = _tx(register)
    tx.register_status = "submitted"
    assert _status(tx) == "submitted"


def test_draft_and_plain_parked_stay_drafts(register):
    assert _status(_tx(register)) == "draft"
    assert _status(_tx(register, parked=True)) == "draft"


def test_bad_truck_parks_even_a_verified_edit(register):
    tx = _tx(register)
    tx.register_status = "submitted"
    tx.verified = True
    assert _status(tx, "parked") == "parked"


def test_parked_clone_goes_to_verify_once_truck_fixed(register):
    clone = _tx(register, parked=True)
    clone.original_transaction_id = ObjectId()
    clone.edited_after_verification = True
    assert _status(clone, "parked") == "parked"  # truck still bad → stays parked
    assert _status(clone) == "submitted"         # fixed → Verify, not Drafts


@pytest.mark.asyncio
async def test_unpark_fixed_clone_submits_and_bumps_verify(register, monkeypatch):
    """Fix trucks on a parked edit of a verified row → straight to Verify."""
    clone = _tx(register, parked=True, desc="OIL")
    clone.original_transaction_id = ObjectId()
    clone.edited_after_verification = True
    plain = _tx(register, parked=True, desc="TOLLS")
    register._day_tx_cache = [clone, plain]
    register._day_tx_cache_key = register._make_day_cache_key(
        register._current_date, merged=False, upload_id=""
    )
    register.set_view_mode("parked")
    assert register._saved_count == 2

    sent: list = []

    async def fake_bulk(pairs):
        sent.extend(pairs)
        return len(pairs)

    async def _noop(*_a, **_k):
        return None

    released: list = []
    monkeypatch.setattr(
        "tahmeed.services.cashier_service.bulk_update_transactions", fake_bulk
    )
    monkeypatch.setattr(register, "_scan_duplicates_for_tx_ids", _noop)
    monkeypatch.setattr(
        register, "_release_saved_parked_rows", lambda p: released.extend(p)
    )
    bumps: list = []
    register.verify_queue_bumped.connect(bumps.append)

    await register._unpark_saved_rows([clone._id, plain._id])

    status = {str(tx_id): body["register_status"] for tx_id, body in sent}
    assert status[str(clone._id)] == "submitted"
    assert status[str(plain._id)] == "draft"
    assert bumps == [1]


# ── Fix-trucks Cancel keeps a saved row's truck ─────────────────────────────


def test_truck_dialog_cancel_restores_saved_truck(register, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from tahmeed.ui.cashier.register_delegates import COL_TRUCK
    from tahmeed.ui.dialogs.truck_correction_dialog import TruckIssue

    saved = _tx(register)
    saved.register_status = "submitted"
    saved.truck_number = "YARD"
    register._populate([saved])
    register._set_truck_cell(0, "BAD 1")

    class _CancelDlg:
        def __init__(self, issues, fleet, **kwargs):
            self.issues = []
            self.pending_registry_adds = []
            self.new_labels = []

        def exec(self):
            return QDialog.Rejected

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(
        "tahmeed.ui.cashier.excel_grid.TruckCorrectionDialog", _CancelDlg
    )
    monkeypatch.setattr(register, "_load_fleet_numbers", _noop)
    monkeypatch.setattr(
        register, "_resolve_truck_text", lambda *_a, **_k: ("unknown", "")
    )

    register._show_truck_correction(
        [TruckIssue(row=0, original="BAD 1", kind="not_in_registry")]
    )
    assert register._table.item(0, COL_TRUCK).text() == "YARD"


def test_saved_truck_for_unsaved_row_is_blank(register):
    assert register._saved_truck_for_row(register._saved_count) == ""


# ── Outbox ACK finds rows by client_row_id ──────────────────────────────────


def _typed_row(register, row, desc):
    from tahmeed.ui.cashier.register_delegates import COL_DESC

    register._put(row, COL_DESC, desc)
    return register._ensure_row_client_id(row)


def _desc(register, row):
    from tahmeed.ui.cashier.register_delegates import COL_DESC

    it = register._table.item(row, COL_DESC)
    return it.text() if it else ""


def test_ack_clears_synced_row_after_rows_shift(register):
    """A row inserted above during sync must not be wiped by the ACK."""
    rid = _typed_row(register, 0, "SYNCED")
    to_save = [(0, SimpleNamespace(client_row_id=rid))]

    # User inserts a new row at the top while the request is in flight.
    register._table.insertRow(0)
    register._shift_row_maps_on_insert(0)
    register._init_editable_rows(0, 1)
    _typed_row(register, 0, "TYPED DURING SYNC")

    register._apply_outbox_ack_marks(to_save, [0])

    assert _desc(register, 0) == "TYPED DURING SYNC"
    assert _desc(register, 1) == ""


def test_ack_skips_row_deleted_during_sync(register):
    rid = _typed_row(register, 0, "SYNCED")
    _typed_row(register, 1, "KEEP ME")
    to_save = [(0, SimpleNamespace(client_row_id=rid))]

    register._shift_row_maps_on_remove(0)
    register._table.removeRow(0)

    register._apply_outbox_ack_marks(to_save, [0])
    assert _desc(register, 0) == "KEEP ME"


def test_edit_during_sync_is_carried_onto_saved_row(register):
    """Edits typed while a row syncs become a dirty edit of the saved row."""
    from tahmeed.ui.cashier.register_delegates import COL_DESC

    rid = _typed_row(register, 0, "OLD")
    register._outbox_sent_texts[rid] = register._editable_row_texts(0)
    to_save = [(0, SimpleNamespace(client_row_id=rid))]

    register._table.item(0, COL_DESC).setText("NEW")
    carried = register._apply_outbox_ack_marks(to_save, [0])
    assert carried == {rid: {COL_DESC: "NEW"}}

    saved = _tx(register, desc="OLD")
    saved.client_row_id = rid
    register._append_saved_transactions([saved])
    register._carry_in_flight_edits(carried, [saved])

    assert _desc(register, 0) == "NEW"
    assert 0 in register._dirty_rows


def test_unchanged_row_carries_nothing(register):
    rid = _typed_row(register, 0, "SAME")
    register._outbox_sent_texts[rid] = register._editable_row_texts(0)
    carried = register._apply_outbox_ack_marks(
        [(0, SimpleNamespace(client_row_id=rid))], [0]
    )
    assert carried == {}
    assert _desc(register, 0) == ""
