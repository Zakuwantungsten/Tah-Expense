"""Custom duplicate focus (pick items) + description-variant duplicate matching."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from tahmeed.models.transaction import Transaction
from tahmeed.services.duplicate_review import (
    DuplicateReviewItem,
    dup_desc_is_variant,
    dup_desc_similar,
    filter_by_scope,
    make_duplicate_scope,
    within_table_duplicate_items,
)
from tahmeed.ui.dialogs.duplicate_review_dialog import DuplicateReviewDialog
from tahmeed.ui.dialogs.lookback_overrides_dialog import LookbackOverridesDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _tx(desc: str, *, truck: str = "T103 DVL", item: str = "ELECTRONIC SEAL RENTALS",
        amount: float = 25000.0) -> Transaction:
    return Transaction(
        date=datetime(2026, 12, 7),
        description=desc,
        truck_number=truck,
        amount=amount,
        currency="TZS",
        item=item,
    )


def _pair(row: int, item: str, desc: str = "X") -> DuplicateReviewItem:
    return DuplicateReviewItem(
        row=row,
        row_display=row + 1,
        description=desc,
        truck_number="T1",
        item=item,
        amount=100.0,
        amount_label="TZS 100",
        existing=_tx(desc, item=item, truck="T1", amount=100.0),
        date_label="07 Dec 2026",
    )


# ── Variant rule ─────────────────────────────────────────────────────────────


def test_description_variants_are_similar():
    assert dup_desc_similar("SEAL", "E-SEAL")
    assert dup_desc_similar("eseal", "E SEAL")
    assert dup_desc_similar("E-SEAL", "ESEAL")
    assert dup_desc_similar("SEAL", "ESEAL DAR")
    # Short words must match whole, so TRA does not swallow TRANSPORT.
    assert not dup_desc_similar("TRA", "TRANSPORT")
    assert not dup_desc_similar("DIESEL", "SEAL")


def test_variant_flag_only_when_text_really_differs():
    assert dup_desc_is_variant("SEAL", "E-SEAL")
    assert not dup_desc_is_variant("E-SEAL", "e-seal ")


def test_same_table_twins_catch_seal_variants():
    rows = [
        (0, _tx("SEAL")),
        (1, _tx("E-SEAL", truck="T 103 DVL")),
        (2, _tx("ESEAL")),
        (3, _tx("E SEAL", truck="T200 ABC")),  # other truck
        (4, _tx("TRANSPORT")),  # unrelated text
    ]
    items = within_table_duplicate_items(rows)
    assert sorted(i.row for i in items) == [1, 2]
    assert all(i.similar for i in items)
    assert all(i.existing.description == "SEAL" for i in items)


def test_exact_same_table_twin_is_not_marked_similar():
    items = within_table_duplicate_items([(0, _tx("SEAL")), (1, _tx("seal"))])
    assert len(items) == 1
    assert items[0].similar is False


# ── Scope helpers ────────────────────────────────────────────────────────────


def test_filter_by_scope_keeps_only_picked_items():
    pairs = [_pair(0, "FUEL"), _pair(1, "SEAL"), _pair(2, "")]
    scope = make_duplicate_scope("item", ["seal", "(no item)"])
    assert [p.row for p in filter_by_scope(pairs, scope)] == [1, 2]
    assert filter_by_scope(pairs, None) == pairs


# ── Custom dialog ticks ──────────────────────────────────────────────────────


def _custom_dialog(**kw) -> LookbackOverridesDialog:
    _app()
    return LookbackOverridesDialog(
        [],
        default_days=10,
        item_labels=["FUEL", "SEAL", "TOLL"],
        **kw,
    )


def test_custom_dialog_all_ticked_means_no_scope():
    dlg = _custom_dialog()
    dlg._accept()
    assert dlg.result() == QDialog.Accepted
    assert dlg.scope() is None


def test_custom_dialog_unticking_builds_scope():
    dlg = _custom_dialog()
    dlg._set_all_ticked(False)
    dlg._table.item(1, 1).setCheckState(Qt.Checked)  # SEAL
    dlg._accept()
    scope = dlg.scope()
    assert scope is not None
    assert scope.kind == "item"
    assert scope.labels == frozenset({"seal"})


def test_custom_dialog_refuses_nothing_ticked():
    dlg = _custom_dialog()
    dlg._set_all_ticked(False)
    dlg._accept()
    assert dlg.result() != QDialog.Accepted
    assert "Tick at least one" in dlg._picked_hint.text()


def test_custom_dialog_restores_previous_scope():
    dlg = _custom_dialog(scope=make_duplicate_scope("item", ["toll"]))
    states = {
        dlg._table.item(r, 1).text(): dlg._table.item(r, 1).checkState()
        for r in range(dlg._table.rowCount())
    }
    assert states["TOLL"] == Qt.Checked
    assert states["FUEL"] == Qt.Unchecked
    assert "1 of 3" in dlg._picked_hint.text()


# ── Review dialog in Custom view ─────────────────────────────────────────────


def _review_with_scope():
    _app()
    pairs = [_pair(0, "FUEL"), _pair(1, "SEAL"), _pair(2, "SEAL"), _pair(3, "TOLL")]
    dlg = DuplicateReviewDialog(pairs, dup_days=10)
    dlg._scope = make_duplicate_scope("item", ["seal"])
    dlg._refresh_title_copy()
    dlg._rebuild_filters_and_table()
    return dlg


def test_review_shows_only_scoped_pairs_with_custom_banner():
    dlg = _review_with_scope()
    assert [i.row for i in dlg._visible_items] == [1, 2]
    assert not dlg._scope_banner.isHidden()
    text = dlg._scope_text.text()
    assert "Custom view" in text and "showing 2 of 4" in text
    assert "2 hidden" in text
    assert dlg._title.text().startswith("2 possible duplicates")


def test_hidden_pairs_are_never_saved_from_custom_view():
    dlg = _review_with_scope()
    dlg._checked_by_row.update({0: True, 1: True, 3: True})
    dlg._checks = []  # nothing visible to sync over the map
    dlg._visible_items = []
    dlg._accept_checked()
    assert dlg.save_anyway_rows() == {1}
    assert dlg.deferred_duplicate_rows() == {0, 2, 3}


def test_show_all_leaves_custom_view():
    dlg = _review_with_scope()
    dlg._clear_scope()
    assert dlg.duplicate_scope() is None
    assert dlg._scope_banner.isHidden()
    assert len(dlg._visible_items) == 4


def test_scope_survives_a_rescan_refresh():
    dlg = _review_with_scope()
    fresh = [_pair(0, "FUEL"), _pair(5, "SEAL")]
    dlg.apply_fresh_scan(fresh, dup_days=10)
    assert dlg.duplicate_scope() is not None
    assert [i.row for i in dlg._visible_items] == [5]


def test_similar_pairs_are_labelled_in_review():
    _app()
    pair = _pair(0, "SEAL", desc="SEAL")
    pair.existing = _tx("E-SEAL", item="SEAL", truck="T1", amount=100.0)
    pair.similar = True
    dlg = DuplicateReviewDialog([pair], dup_days=10)
    assert dlg._table.item(1, 1).text() == "Existing · similar"
    assert "differs slightly" in dlg._table.item(1, 4).toolTip()


def test_loading_results_opens_no_stray_top_level_window():
    """The Trucks badge used to be shown before it had a parent, so it popped up
    as a tiny separate window each time the list (re)loaded."""
    from PySide6.QtWidgets import QLabel

    app = _app()
    before = {id(w) for w in app.topLevelWidgets()}
    shown: list = []
    real_set_visible = QLabel.setVisible

    def spy(self, visible):
        if visible and self.parent() is None:
            shown.append(self.text())
        return real_set_visible(self, visible)

    QLabel.setVisible = spy
    try:
        dlg = DuplicateReviewDialog([_pair(0, "FUEL"), _pair(1, "SEAL")], dup_days=10)
        dlg.apply_fresh_scan([_pair(0, "FUEL")], dup_days=10)  # rescan refresh
    finally:
        QLabel.setVisible = real_set_visible
    assert shown == []
    stray = [
        w for w in app.topLevelWidgets()
        if id(w) not in before and isinstance(w, QLabel) and w.isVisible()
    ]
    assert stray == []
