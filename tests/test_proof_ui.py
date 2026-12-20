"""Payment Proof desktop UI (Phase 4, read-only) — offscreen, no server."""

from __future__ import annotations

import asyncio
import os
import zipfile
from datetime import date
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from tahmeed.services import proof_preview, proof_service  # noqa: E402
from tahmeed.ui.accountant.proof import style as S  # noqa: E402
from tahmeed.ui.accountant.proof.proof_page import ProofMain, short_ref  # noqa: E402
from tahmeed.ui.accountant.proof.register_proof import proof_cell  # noqa: E402
from tahmeed.ui.widgets.excel_column_filter import ExcelFilterHeaderView  # noqa: E402

DAY = "2026-12-15"



def _submenu(action):
    """The submenu an action opens, or None.

    Not ``QAction.menu()``: under PySide 6.11 the wrapper it returns can own
    the submenu, so dropping it deletes the submenu and its actions (the
    "Internal C++ object already deleted" errors). A submenu's own action
    belongs to the submenu, so its parent is the menu we want.
    """
    from PySide6.QtWidgets import QMenu

    parent = action.parent()
    if isinstance(parent, QMenu) and parent.menuAction() is action:
        return parent
    return None

def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def fake_analysis() -> dict:
    rows = [
        {"id": "r1", "day": DAY, "serial": 1, "truck": "T194 EQL", "description": "MILEAGE MBALA TO CONGO",
         "amount": 300000.0, "payee": "", "approver": "BS AHMED", "status": "exact", "status_label": "Exact",
         "link_id": "L1",
         "payment_refs": ["121515JH2U"], "bill_id": "m1", "why": ["reply", "truck", "amount"],
         "group_size": 1, "group_index": 1, "files": 0},
        {"id": "r2", "day": DAY, "serial": 2, "truck": "", "description": "CARBON PERMIT", "amount": 1000.0,
         "payee": "", "status": "group", "status_label": "Group", "link_id": "L2",
         "payment_refs": ["121515LBRF"], "bill_id": None, "why": ["bill trucks"], "group_size": 2,
         "group_index": 1, "files": 1},
        {"id": "r3", "day": DAY, "serial": 3, "truck": "", "description": "CARBON PERMIT", "amount": 2000.0,
         "payee": "", "status": "group", "status_label": "Group", "link_id": "L2",
         "payment_refs": ["121515LBRF"], "bill_id": None, "why": ["bill trucks"], "group_size": 2,
         "group_index": 2, "files": 1},
        {"id": "r4", "day": DAY, "serial": 4, "truck": "T734 EQL", "description": "FINAL MILEAGE + CONVOY",
         "amount": 750000.0, "payee": "", "status": "none", "status_label": "No payment", "link_id": None,
         "payment_refs": [], "bill_id": None, "why": [], "group_size": 0, "group_index": 0, "files": 0},
    ]
    payments = [
        {"ref": "121515JH2U", "day": DAY, "time": "09:15", "posted_by": "Suada", "payee": "RAHMA",
         "amount": 300000.0, "fee": 0, "commission": 0, "control_no": None,
         "status": "linked", "link_label": "T194 EQL", "row_count": 1, "link_ids": ["L1"],
         "bill_id": "m1", "bill_link": "reply-quote", "why": [], "reposted": False,
         "message_ids": ["m2"], "selcom_seq": 105, "selcom_seq_of": 150, "channel": "Airtel", "phone": "0662"},
        {"ref": "121515LBRF", "day": DAY, "time": "15:01", "posted_by": "Suada", "payee": "TAHMEED",
         "amount": 3000.0, "fee": 0, "commission": 0, "control_no": "9943",
         "status": "linked", "link_label": "2 rows", "row_count": 2, "link_ids": ["L2"],
         "bill_id": None, "bill_link": "", "why": [], "reposted": True, "message_ids": ["m3"]},
        {"ref": "121615QAV1", "day": DAY, "time": "09:35", "posted_by": "Suada", "payee": "SUNDAY",
         "amount": 100000.0, "fee": 0, "commission": 0, "control_no": None,
         "status": "not_linked", "link_label": "Not linked", "row_count": 0, "link_ids": [],
         "bill_id": None, "bill_link": "", "why": [], "reposted": False, "message_ids": ["m4"]},
    ]
    return {
        "range_from": DAY, "range_to": DAY, "register_source": "register",
        "totals": {
            "register_total": 1053000.0, "register_rows": 4, "chat_paid": 403000.0, "confirmations": 3,
            "difference": 650000.0, "charges": 28321.0, "fees": 2975.0, "cash_out": 25346.0,
            "coverage": 0.2878, "rows_not_linked": 1, "rows_not_linked_amount": 750000.0,
            "payments_not_linked": 1, "payments_not_linked_amount": 100000.0, "unexplained": 2021710.0,
        },
        "rows": rows,
        "payments": payments,
        "bills": [{"id": "m1", "day": DAY, "time": "09:10", "requester": "Innocent", "amount": 300000.0,
                   "text": "T194 EQL\nMILEAGE 300,000"}],
        "links": [
            {"id": "L1", "kind": "exact", "row_ids": ["r1"], "payment_refs": ["121515JH2U"], "bill_id": "m1",
             "rows_total": 300000.0, "paid_total": 300000.0, "difference": 0.0, "diff_reason": None, "why": []},
            {"id": "L2", "kind": "group", "row_ids": ["r2", "r3"], "payment_refs": ["121515LBRF"], "bill_id": None,
             "rows_total": 3000.0, "paid_total": 3000.0, "difference": 0.0, "diff_reason": None, "why": []},
        ],
        "checks": [
            {"severity": "high", "type": "row_no_payment", "label": "Row, no payment", "detail": "T734 no payment",
             "row_ids": ["r4"], "payment_refs": []},
            {"severity": "medium", "type": "payment_no_bill", "label": "Paid, no register row", "detail": "x",
             "row_ids": [], "payment_refs": ["121615QAV1"]},
        ],
        "check_counts": {
            "by_severity": {"high": 1, "medium": 1, "review": 0},
            "by_type": [{"type": "row_no_payment", "label": "Row, no payment", "count": 1},
                        {"type": "payment_no_bill", "label": "Paid, no register row", "count": 1}],
        },
    }


def test_page_kpis_equal_api_totals() -> None:
    _app()
    page = ProofMain()
    highs: list[int] = []
    page.high_checks_changed.connect(highs.append)
    a = fake_analysis()
    page.apply(a, [])
    t = a["totals"]
    assert page.k_register.value.text() == S.money(t["register_total"]) == "1,053,000"
    assert page.k_register.sub.text() == "4 payments entered"
    assert page.k_chat.value.text() == "403,000"
    assert page.k_chat.sub.text() == "3 confirmations"
    assert page.k_diff.value.text() == "650,000"
    assert page.k_charges.value.text() == "28,321"
    assert page.k_charges.sub.text() == "fees 2,975 · cash-out 25,346"
    assert page.k_cover.value.text() == "29%"
    assert page.k_open.value.text() == "1 row · 1 pay"
    assert page.k_open.sub.text() == "2,021,710 unexplained"
    assert highs == [1]


def test_tabs_lines_and_balance() -> None:
    _app()
    page = ProofMain()
    a = fake_analysis()
    a["payments"][0]["fee"] = 1500.0
    a["totals"]["payments_not_ours"] = 0
    page.apply(a, [])
    # Matched: one line per day entry; the group payment repeats on each row.
    m = page.matched
    assert m.rowCount() == 3
    assert [m.item(i, 0).text() for i in range(3)] == ["1", "2", "3"]  # S/N = register serial
    assert m.horizontalHeaderItem(0).text() == "S/N"
    assert [m.item(i, 2).text() for i in range(3)] == ["MILEAGE MBALA TO CONGO", "CARBON PERMIT", "CARBON PERMIT"]
    assert [m.item(i, 4).text() for i in range(3)] == ["121515JH2U", "121515LBRF", "121515LBRF"]
    assert m.item(0, 5).text() == "300,000" and m.item(0, 6).text() == "1,500"  # paid, mresho (fee)
    assert m.item(1, 5).text() == "3,000" and m.item(2, 3).text() == "2,000"
    assert m.item(2, 7).text() == "Group · 2 of 2" and m.item(2, 7).data(S.ROLE_TONE) == "blue"
    # Unlinked entries / unlinked chat
    assert page.entries.rowCount() == 1 and page.entries.item(0, 1).text() == "T734 EQL"
    assert page.entries.item(0, 0).text() == "4" and page.chat.item(0, 0).text() == "1"
    assert page.chat.rowCount() == 1 and page.chat.item(0, 3).text() == "121615QAV1"
    assert page.chat.item(0, 2).text() == "Suada"  # the sender
    # All transactions: nature = channel, mresho = fee; balance vs day entries
    t = page.all_tx
    assert t.rowCount() == 3
    first = [t.item(i, 3).text() for i in range(3)].index("121515JH2U")
    assert t.item(first, 5).text() == "Airtel" and t.item(first, 7).text() == "1,500"
    assert "Transactions total <b" in page.bal_text.text() and "403,000" in page.bal_text.text()
    assert "1,053,000" in page.bal_text.text() and "650,000" in page.bal_text.text()
    assert page.bal_chip.text() == "Not balanced"
    assert page.tabs.buttons["matched"].text() == "Matched  3"
    assert page.tabs.buttons["chat"].text() == "Unlinked chat  1"
    assert not hasattr(page, "checks")  # no Checks chip row
    # Balanced when the totals agree.
    a["totals"].update(chat_paid=1053000.0)
    page.apply(a, [])
    assert page.bal_chip.text() == "Balanced"


def test_all_entries_tab_lists_every_entry_with_totals() -> None:
    _app()
    page = ProofMain()
    page.apply(fake_analysis(), [])
    t = page.entries_all
    assert page.tabs.buttons["entries_all"].text() == "All entries  4"
    assert t.rowCount() == 4
    assert [t.item(i, 0).text() for i in range(4)] == ["1", "2", "3", "4"]
    assert t.item(0, 5).text() == "121515JH2U" and t.item(3, 5).text() == "—"
    assert t.item(2, 6).text() == "Group · 2 of 2" and t.item(3, 6).data(S.ROLE_TONE) == S.ROW_TONE["none"]
    text = page.ent_text.text()
    assert "1,053,000" in text and "4 rows" in text
    assert "with a transaction 303,000 (3)" in text and "without 750,000 (1)" in text
    # it is a day-entries tab: right-click offers the row actions
    page.tabs.set_current("entries_all")
    t.selectRow(3)
    texts = [a.text() for a in page.build_menu("entries_all").actions() if a.text()]
    assert texts[0] == "Link 1 entry (750,000) to payment"


def test_column_filters_sort_and_bulk_select() -> None:
    _app()
    page = ProofMain()
    page.apply(fake_analysis(), [])
    page.tabs.set_current("entries_all")
    t = page.entries_all
    hdr = t.horizontalHeader()
    assert isinstance(hdr, ExcelFilterHeaderView)
    # Link column values are the status alone ("Group · 1 of 2" → "Group")
    assert page._filter_values("entries_all", 6) == {"Exact", "Group", "No payment"}
    hdr.sync_active({6: {"Group"}})
    page._apply_filters("entries_all")
    shown = page.shown_lines("entries_all")
    assert [x["id"] for x in shown] == ["r2", "r3"]
    assert "Showing <b>2</b> of 4" in page.filter_note.text() and "3,000" in page.filter_note.text()
    assert not page.clear_filters_btn.isHidden()
    # other columns offer only values left by the filter (cascade)
    assert page._filter_values("entries_all", 2) == {"CARBON PERMIT"}
    # select all = the shown rows only; bulk actions use them
    t.selectAll()
    assert [x["id"] for x in page._selected_lines("entries_all")] == ["r2", "r3"]
    # filters stay on when the page reloads
    page.apply(fake_analysis(), [])
    assert [x["id"] for x in page.shown_lines("entries_all")] == ["r2", "r3"]
    page.clear_filters("entries_all")
    assert len(page.shown_lines("entries_all")) == 4 and page.clear_filters_btn.isHidden()
    # sort by TZS, biggest first; lines and cells stay in step
    page.sort_by("entries_all", 4, "desc")
    assert [t.item(i, 4).text() for i in range(4)] == ["750,000", "300,000", "2,000", "1,000"]
    assert [x["id"] for x in page._lines["entries_all"]] == ["r4", "r1", "r3", "r2"]
    t.clearSelection()
    t.selectRow(0)
    assert page._selected_row["id"] == "r4"


def test_search_box_filters_every_table(monkeypatch) -> None:
    _app()
    page = ProofMain()
    page.apply(fake_analysis(), [])
    asked: list = []
    monkeypatch.setattr(proof_service, "search", lambda q, **k: asked.append(q))
    page.search.edit.setText("t734")  # typing filters; no chat search yet
    assert asked == [] and page.search.popup.isHidden()
    assert [x["id"] for x in page.shown_lines("entries_all")] == ["r4"]
    assert page.shown_lines("matched") == [] and page.tabs.buttons["entries_all"].text() == "All entries  1"
    page.search.edit.setText("300000")  # amounts without the comma
    assert [x["id"] for x in page.shown_lines("matched")] == ["r1"]
    assert [x["ref"] for x in page.shown_lines("all")] == ["121515JH2U"]
    page.search.edit.setText("rahma")  # the payee, not shown in the Matched columns
    assert [x["id"] for x in page.shown_lines("matched")] == []
    assert [x["ref"] for x in page.shown_lines("all")] == ["121515JH2U"]
    page.search.edit.setText("121515lbrf")  # a full ref, on the rows it covers
    assert [x["id"] for x in page.shown_lines("entries_all")] == ["r2", "r3"]
    page.tabs.set_current("entries_all")
    assert "Showing <b>2</b> of 4" in page.filter_note.text()
    page.clear_filters("entries_all")  # also clears the search text
    assert page.search.edit.text() == "" and len(page.shown_lines("entries_all")) == 4
    assert page.tabs.buttons["entries_all"].text() == "All entries  4"


def test_range_is_kept_and_start_again_resets_the_view(monkeypatch) -> None:
    _app()
    page = ProofMain()
    assert page.range_chosen is False  # first open follows the register's day
    loads: list = []
    monkeypatch.setattr(page, "refresh", lambda **kw: loads.append(kw))
    page.set_range(date(2026, 12, 15))
    assert page.range_chosen is True
    page._report_id = "rep-1"
    page.apply(fake_analysis(), [])
    page.tabs.set_current("entries_all")
    page.entries_all.horizontalHeader().sync_active({6: {"Group"}})
    page._apply_filters("entries_all")
    page.entries_all.selectRow(1)
    page.default_day = lambda: date(2026, 12, 17)
    ranges: list = []
    page.range_changed.connect(lambda a, b: ranges.append((a, b)))
    page.start_again()
    assert page.current_range() == (date(2026, 12, 17), date(2026, 12, 17))
    assert ranges == [(date(2026, 12, 17), date(2026, 12, 17))]
    assert page._report_id is None and page.tabs.current == "matched"
    assert page.entries_all.horizontalHeader().active_filters() == {}
    assert page._selected_lines("entries_all") == [] and len(loads) == 2
    assert page.reset_btn.text() == "Clear && start again"


def test_page_uses_kept_report_when_register_is_empty(monkeypatch) -> None:
    import asyncio as aio

    _app()
    page = ProofMain()
    page.set_range(date.fromisoformat(DAY), load=False)
    empty = fake_analysis()
    empty["totals"]["register_rows"] = 0
    asked: list = []

    async def fake_analysis_call(a, b, *, report_id=None, fresh=False, sheet=None, unsaved=None):
        asked.append(report_id)
        return empty if report_id is None else {**fake_analysis(), "register_source": "report"}

    async def fake_reports(a, b):
        return [{"_id": "older", "range_from": "2026-12-14", "range_to": "2026-12-15"},
                {"_id": "part", "range_from": "2026-12-15", "range_to": "2026-12-16"}][::-1]

    async def no_batches(a, b):
        return []

    monkeypatch.setattr(proof_service, "get_analysis", fake_analysis_call)
    monkeypatch.setattr(proof_service, "list_reports", fake_reports)
    monkeypatch.setattr(proof_service, "list_batches", no_batches)
    aio.run(page._load())
    assert asked == [None, "part"]  # the newest report covering the day
    assert page._report_id == "part" and page.entries_all.rowCount() == 4


def test_drawer_and_right_click_menus() -> None:
    _app()
    page = ProofMain()
    page.apply(fake_analysis(), [])
    assert page.pack_btn.isEnabled()
    assert not hasattr(page, "link_btn")  # the bottom selection bar is gone
    # Matched row → drawer shows it with its payment; menu offers change / unlink.
    page.matched.selectRow(0)
    assert page.drawer.context_btn.isEnabled()
    assert page.drawer.change_btn.isEnabled() and page.drawer.unlink_btn.isEnabled()
    texts = [a.text() for a in page.build_menu("matched").actions() if a.text()]
    assert texts == ["Change link…", "Unlink…", "Go to linked payment", "Open full context",
                     "Select all shown (3)\tCtrl+A"]
    # Unlinked entry → Link to payment (closest amount first) + outside.
    page.tabs.set_current("entries")
    page.entries.selectRow(0)
    menu = page.build_menu("entries")
    texts = [a.text() for a in menu.actions() if a.text()]
    assert texts == ["Link 1 entry (750,000) to payment", "Mark paid outside group…", "Open full context"]
    sub = _submenu(menu.actions()[0])
    assert [a.text() for a in sub.actions() if a.text()] == ["09:35 · 100,000 · SUNDAY · 121615QAV1",
                                                             "Choose payments…"]
    # Highlighted payment in Unlinked chat is offered first.
    page.chat.selectRow(0)
    sub = _submenu(page.build_menu("entries").actions()[0])
    assert sub.actions()[0].text() == "The 1 highlighted payment · 100,000"
    # Unlinked chat payment → Link to entry ▸ (highlighted entry first), or Choose entries…
    page.tabs.set_current("chat")
    assert page.drawer.change_btn.text() == "Link…"
    texts = [a.text() for a in page.build_menu("chat").actions() if a.text()]
    assert texts == ["Link 1 payment (100,000) to entry", "Choose entries…\tCtrl+L", "Check against paid list…",
                     "Open full context", "Copy transaction ID"]
    sub = _submenu(page.build_menu("chat").actions()[0])
    assert sub.actions()[0].text() == "The 1 highlighted entry · 750,000"
    # Switching tabs shows that tab's selection in the drawer.
    page.tabs.set_current("all")
    assert page._selected_pay is None and not page.drawer.context_btn.isEnabled()


def test_proof_cell_texts() -> None:
    a = fake_analysis()
    pays = {p["ref"]: p for p in a["payments"]}
    bills = {b["id"]: b for b in a["bills"]}
    rows = {r["id"]: r for r in a["rows"]}
    assert proof_cell(rows["r1"], pays, bills) == (S.DOT["exact"], "121515JH2U · 09:15")
    assert proof_cell(rows["r3"], pays, bills) == (S.DOT["group"], "121515LBRF · 2 of 2")
    assert proof_cell(rows["r4"], pays, bills) == (S.DOT["none"], "No payment found")
    assert short_ref("2610507123456357") == "2610507…357"


def test_sidebar_has_proof_with_badge() -> None:
    _app()
    from tahmeed.ui.accountant.sidebar import _SECTIONS

    keys = [k for _, items in _SECTIONS for k, *_ in items]
    assert keys.index("proof") == keys.index("day_issues") + 1


def test_preview_web_and_phone(tmp_path) -> None:
    web = tmp_path / "chat.md"
    web.write_text(
        "# WhatsApp Chat Export: Petty Cash\n\n## 14 December 2026\n\n[8:00] **A:** old\n\n"
        "## 15 December 2026\n\n[8:30] **A:** T194 EQL\n300,000\n\n"
        "[9:15] **B:** 121515JH2U Confirmed\n> _A: T194 EQL_\n\n[9:20] **B:** ok\n",
        encoding="utf-8",
    )
    pv = proof_preview.preview_export(web, date(2026, 12, 15), date(2026, 12, 15))
    assert (pv.kind, pv.messages_in_range, pv.replies_in_range) == ("web", 3, 1)
    assert pv.covers() == "14 Dec–15 Dec"

    z = tmp_path / "WhatsApp Chat with Petty Cash.zip"
    txt = (
        "10/22/26, 5:40 PM - Messages and calls are end-to-end encrypted.\n"
        "3/17/23, 10:12 AM - Group creator created group \"Petty Cash\"\n"
        "12/14/26, 9:00 AM - A: IMG-1.jpg (file attached)\n"
        "12/15/26, 9:00 AM - A: IMG-2.jpg (file attached)\n"
        "12/15/26, 9:05 AM - B: paid\n"
    )
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("WhatsApp Chat with Petty Cash.txt", txt)
        zf.writestr("IMG-1.jpg", b"x")
        zf.writestr("IMG-2.jpg", b"y")
    pv = proof_preview.preview_export(z, date(2026, 12, 15), date(2026, 12, 15))
    assert pv.kind == "phone"
    assert pv.covers() == "14 Dec–15 Dec"  # system notices do not count
    assert pv.messages_in_range == 2
    assert pv.files_in_range == ["IMG-2.jpg"] and pv.files_total == 2
    assert pv.file_kinds() == "1 img"


def test_upload_dialog_builds_with_d15_options(tmp_path) -> None:
    _app()
    from PySide6.QtWidgets import QCheckBox

    from tahmeed.ui.accountant.proof.upload_dialog import UploadDialog

    dlg = UploadDialog(date(2026, 12, 15), date(2026, 12, 15), register_rows=(60, 21562309.0))
    texts = {c.text(): c for c in dlg.findChildren(QCheckBox)}
    assert "Scan images && PDFs (on the server, Tesseract)" in texts  # "&&" shows one &
    assert not any("voice notes" in t for t in texts)
    assert not texts["Read attached Excel (rows × unit, totals)"].isEnabled()
    assert "(60 rows · 21,562,309)" in dlg.r_register.text()
    assert not dlg.import_btn.isEnabled()  # nothing chosen yet
    dlg.d_to.setDate(dlg.d_to.date().addDays(4))  # 5 days
    assert not dlg._range_ok()


def _phone_zip(path, lines: list[str], files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("WhatsApp Chat with Petty Cash.txt", "\n".join(lines) + "\n")
        for name, data in files.items():
            zf.writestr(name, data)


def test_trim_phone_export_keeps_only_the_chosen_days(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(proof_preview, "TRIM_MIN_BYTES", 0)
    src = tmp_path / "WhatsApp Chat with Petty Cash.zip"
    lines = [f"12/{d}/26, 9:00 AM - A: IMG-{d}.jpg (file attached)" for d in (12, 13, 14, 15)]
    _phone_zip(src, lines, {f"IMG-{d}.jpg": b"x" * 1000 for d in (12, 13, 14, 15)})
    out = tmp_path / "trimmed.zip"
    # 15 Dec with a look-back day: 14 + 15 kept, the chat text whole
    assert proof_preview.trim_phone_export(src, date(2026, 12, 15), date(2026, 12, 15), out) == (2, 4)
    with zipfile.ZipFile(out) as zf:
        names = sorted(zf.namelist())
        assert names == ["IMG-14.jpg", "IMG-15.jpg", "WhatsApp Chat with Petty Cash.txt"]
        assert zf.read("WhatsApp Chat with Petty Cash.txt").decode().count("file attached") == 4
    # no look-back: 15 only; nothing to leave out: not trimmed
    assert proof_preview.trim_phone_export(src, date(2026, 12, 15), date(2026, 12, 15), out,
                                           lookback_days=0) == (1, 4)
    assert proof_preview.trim_phone_export(src, date(2026, 12, 12), date(2026, 12, 15), out) is None
    monkeypatch.setattr(proof_preview, "TRIM_MIN_BYTES", 10**9)  # small zips go up as they are
    assert proof_preview.trim_phone_export(src, date(2026, 12, 15), date(2026, 12, 15), out) is None


def test_upload_dialog_warns_when_exports_end_before_the_range(tmp_path) -> None:
    _app()
    from tahmeed.ui.accountant.proof.upload_dialog import UploadDialog

    z = tmp_path / "WhatsApp Chat with Petty Cash.zip"
    _phone_zip(z, ["12/15/26, 9:00 AM - A: hi", "12/16/26, 11:12 AM - B: paid"], {})
    dlg = UploadDialog(date(2026, 12, 17), date(2026, 12, 17))
    dlg._phone = (str(z), proof_preview.preview_export(z, date(2026, 12, 17), date(2026, 12, 17)))
    dlg._refresh_all()
    assert not dlg.warn.isHidden()
    assert "end on 16 Dec: nothing on 17 Dec" in dlg.warn_text.text()
    assert dlg.warn_btn.text() == "Use 16 Dec"
    dlg.warn_btn.click()
    assert dlg.range() == (date(2026, 12, 16), date(2026, 12, 16))
    assert dlg.warn.isHidden() and dlg._phone[1].messages_in_range == 1
    # part of the range after the export's end
    dlg.d_to.setDate(dlg.d_to.date().addDays(1))
    assert not dlg.warn.isHidden() and dlg.warn_btn.isHidden()
    assert "17 Dec is not in them yet" in dlg.warn_text.text()


def test_refused_report_stops_the_import(tmp_path, monkeypatch) -> None:
    import asyncio as aio

    _app()
    from tahmeed.services import chunked_transfer
    from tahmeed.ui.accountant.proof.upload_dialog import UploadDialog

    excel = tmp_path / "MATUMIZI YA 16-12-2026.xlsx"
    excel.write_bytes(b"x")
    dlg = UploadDialog(date(2026, 12, 17), date(2026, 12, 17))
    dlg._excel = str(excel)
    dlg._fill_compare()
    dlg.r_report.setChecked(True)
    batches: list = []

    async def fake_stage(paths, **_kw):
        return ["up-1"], None

    async def refuse(*_a, **_k):
        raise RuntimeError("The report has no lines between 2026-12-17 and 2026-12-17 (it covers 2026-12-15)")

    async def fake_batch(*a, **k):
        batches.append(a)
        return {}

    monkeypatch.setattr(chunked_transfer, "stage_files", fake_stage)
    monkeypatch.setattr(proof_service, "preview_report", refuse)  # read before it is kept
    monkeypatch.setattr(proof_service, "create_report", refuse)
    monkeypatch.setattr(proof_service, "create_batch", fake_batch)
    dlg._busy = True
    aio.run(dlg._send([str(excel)], date(2026, 12, 17), date(2026, 12, 17)))
    assert batches == []  # the chat export was not imported
    assert "it covers 2026-12-15" in dlg.note.text() and "Nothing was imported" in dlg.note.text()
    assert not dlg._busy and dlg.result() == 0  # still open, not accepted

    # problem lines shown and the review cancelled: nothing kept, nothing imported
    from tahmeed.ui.accountant.proof import report_problems

    kept: list = []

    async def preview(*_a, **_k):
        return {"problems": [{"line": 1, "reason": "missing_date", "description": "HUB", "day": None}]}

    async def cancel(problems, day, parent=None):
        assert problems[0]["description"] == "HUB"
        return None

    async def keep(*a, **k):
        kept.append(k)
        return {"_id": "r1"}

    monkeypatch.setattr(proof_service, "preview_report", preview)
    monkeypatch.setattr(report_problems, "review_problems", cancel)
    monkeypatch.setattr(proof_service, "create_report", keep)
    dlg._busy = True
    aio.run(dlg._send([str(excel)], date(2026, 12, 17), date(2026, 12, 17)))
    assert kept == [] and batches == [] and "cancelled" in dlg.note.text()


def test_page_follows_background_scan_then_rematches(monkeypatch) -> None:
    import asyncio as aio

    _app()
    page = ProofMain()
    progress = {"total": 5, "scanned": 2, "pending": 3, "matched": 1, "needs_you": 0}
    batch = {"_id": "b1", "sources": [], "scan_progress": dict(progress), "scanner": {"available": True}}
    page.apply(fake_analysis(), [batch])
    assert "Scanned 2/5" in page._scan_chip.text() and page._scan_chip.text().endswith("scanning…")

    async def fake_get_batch(_id):
        return {"_id": _id, "scan_progress": dict(progress)}

    refreshed: list = []
    monkeypatch.setattr(proof_service, "get_batch", fake_get_batch)
    monkeypatch.setattr(page, "refresh", lambda **kw: refreshed.append(kw))
    progress.update(scanned=4, pending=1, matched=3)
    aio.run(page._poll_scan(page._load_token, ["b1"]))
    assert page._scan_chip.text().startswith("Scanned 4/5 · 3 matched") and refreshed == []
    progress.update(scanned=5, pending=0)
    aio.run(page._poll_scan(page._load_token, ["b1"]))
    assert refreshed == [{"fresh": True}]
    # a reload (new range) stops the old follow-up
    refreshed.clear()
    stale = page._load_token
    page._load_token += 1
    aio.run(page._poll_scan(stale, ["b1"]))
    assert refreshed == []


def test_context_view_modes(monkeypatch) -> None:
    _app()
    from tahmeed.ui.accountant.proof.context_view import ContextView

    day = [{"id": f"m{i}", "ts": f"2026-12-15T08:{i:02d}:00Z", "day": DAY, "time": f"08:{i:02d}",
            "sender": "A", "body": f"msg {i}", "files": [], "payments": [], "quote": None}
           for i in range(1, 20)]

    async def fake_context(mid, *, around=5, whole_day=False):
        return {"messages": day if whole_day else [m for m in day if m["id"] == mid]}

    monkeypatch.setattr(proof_service, "get_context", fake_context)
    view = ContextView()
    a = fake_analysis()
    proof = {"day": DAY, "register": {"description": "MILEAGE", "amount": 300000.0}, "row": a["rows"][0],
             "link": a["links"][0], "payments": [a["payments"][0]], "bill": a["bills"][0]}
    view._token = 1
    asyncio.run(view._show(proof, 1))
    assert view.title.text() == "Mileage · TZS 300,000"
    view._set_mode("linked")
    assert [m["id"] for m in view.visible_messages()] == ["m1", "m2"]
    view._set_mode("around")
    assert [m["id"] for m in view.visible_messages()] == [f"m{i}" for i in range(1, 8)]  # m2 ± 5
    view._set_mode("day")
    assert len(view.visible_messages()) == 19


def test_app_by_and_sender_columns() -> None:
    _app()
    page = ProofMain()
    page.apply(fake_analysis(), [])
    hdr = [page.entries_all.horizontalHeaderItem(c).text() for c in range(page.entries_all.columnCount())]
    assert "App by" in hdr and "Payee" not in hdr
    assert page.entries_all.item(0, 3).text() == "BS AHMED" and page.entries_all.item(3, 3).text() == "—"
    assert page.entries.horizontalHeaderItem(3).text() == "App by"
    assert [page.all_tx.horizontalHeaderItem(c).text() for c in range(3)] == ["S/N", "Time", "Sender"]
    assert page.all_tx.item(0, 2).text() == "Suada"
    page.search.edit.setText("bs ahmed")  # App by is searchable too
    assert [x["id"] for x in page.shown_lines("entries_all")] == ["r1"]


def test_columns_fit_their_content() -> None:
    _app()
    from tahmeed.ui.accountant.proof.proof_page import PercentTable, _item

    t = PercentTable(["S/N", "Truck", "Description", "TZS", "Link"], [10, 20, 40, 15, 15],
                     [40, 60, 90, 60, 70], 2, chip_col=4)
    t.setRowCount(2)
    for i, (truck, desc, link) in enumerate([("T194 EQL", "MILEAGE", "Exact"),
                                             ("T734 EQL / T211 ELV", "PERMIT " * 12, "Group · 1 of 2")]):
        for c, v in enumerate([str(i + 1), truck, desc, "1,000,000", link]):
            t.setItem(i, c, _item(v))
    t.resize(900, 300)
    t.show()
    t.fit()
    fm = t.fontMetrics()
    widths = [t.columnWidth(c) for c in range(4)]
    # short columns no wider than they need; nothing cut that fits
    assert widths[0] < 80
    assert widths[1] >= fm.horizontalAdvance("T734 EQL / T211 ELV") + 10
    assert widths[3] >= fm.horizontalAdvance("1,000,000") + 10
    # the description takes what is left: the columns fill the table
    assert widths[2] == max(widths)
    assert abs(sum(widths) + t.columnWidth(4) - t.viewport().width()) <= 2
    # narrow: the description gives way first, never below its minimum
    t.resize(420, 300)
    t.fit()
    assert t.columnWidth(2) >= 90


def test_sheet_read_in_place(tmp_path) -> None:
    import io

    import openpyxl

    from tahmeed.ui.accountant.proof.sheet_view import SheetView, is_sheet, read_sheets

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Parking"
    ws.append(["TRUCK", "AMOUNT", None])
    ws.append(["T194 EQL", 7000, None])
    ws.append([None, None, None])
    wb.create_sheet("Notes").append(["paid by Suada"])
    buf = io.BytesIO()
    wb.save(buf)
    sheets, cut = read_sheets(buf.getvalue(), "PARKING_KURASINI_14_DEC.xlsx")
    assert not cut
    assert sheets == [("Parking", [["TRUCK", "AMOUNT"], ["T194 EQL", "7000"]]), ("Notes", [["paid by Suada"]])]
    csv_sheets, _ = read_sheets(b"a,b\n1,2\n", "x.csv")
    assert csv_sheets[0][1] == [["a", "b"], ["1", "2"]]
    assert is_sheet("A.XLSX") and not is_sheet("old.xls") and not is_sheet("bill.pdf")
    _app()
    v = SheetView()
    v.set_sheets(sheets)
    assert v.tabs.count() == 2 and v.grid.item(1, 0).text() == "T194 EQL"
    v.tabs.setCurrentIndex(1)
    assert v.grid.item(0, 0).text() == "paid by Suada"


def test_context_reply_shows_the_file_it_answers(monkeypatch) -> None:
    _app()
    from PySide6.QtWidgets import QLabel

    from tahmeed.ui.accountant.proof.context_view import ContextView
    from tahmeed.ui.accountant.proof.proof_page import Thumb

    photo = {"sha256": "a" * 64, "name": "IMG-1.jpg", "content_type": "image/jpeg", "stored": True}
    sheet = {"sha256": "b" * 64, "name": "PARKING.xlsx", "content_type": "application/vnd.ms-excel",
             "stored": True}
    day = [
        {"id": "m1", "ts": "2026-12-15T08:01:00Z", "day": DAY, "time": "08:01", "sender": "Suada",
         "body": "paid", "files": [], "payments": [],
         "quote": {"sender": "Innocent", "body": "T486 EEQ", "kind": "Image", "files": [photo]}},
        {"id": "m2", "ts": "2026-12-15T08:02:00Z", "day": DAY, "time": "08:02", "sender": "Suada",
         "body": "PARKING 7K EACH", "files": [], "payments": [],
         "quote": {"sender": "Innocent", "body": "PARK.xlsx", "file_names": ["PARK.xlsx"], "files": []}},
    ]

    async def fake_context(mid, *, around=5, whole_day=False):
        return {"messages": day}

    async def no_bytes(_sha):
        raise RuntimeError("offline")

    monkeypatch.setattr(proof_service, "get_context", fake_context)
    monkeypatch.setattr(proof_service, "get_file_bytes", no_bytes)
    view = ContextView()
    a = fake_analysis()
    proof = {"day": DAY, "register": {"description": "MILEAGE", "amount": 300000.0}, "row": a["rows"][0],
             "link": a["links"][0], "payments": [a["payments"][0]], "bill": a["bills"][0]}
    view._token = 1
    asyncio.run(view._show(proof, 1))
    q1 = view._quote(day[0]["quote"])
    assert [t.toolTip() for t in q1.findChildren(Thumb)] == ["Replied to: IMG-1.jpg"]
    q2 = view._quote(day[1]["quote"])
    texts = [x.text() for x in q2.findChildren(QLabel)]
    assert "File: PARK.xlsx (not in the phone export)" in texts and "Innocent" in texts
    # A spreadsheet clicked in the chat is read in the Files panel, not thrown out.
    opened: list = []
    monkeypatch.setattr("tahmeed.ui.accountant.proof.context_view.open_proof_file", lambda *a, **k: opened.append(a))
    view._show_file(sheet)
    assert view._current_file is sheet and opened == []
    assert view.open_btn.text() == "Open in app"


def test_drawer_shows_the_file_a_payment_answers(monkeypatch) -> None:
    _app()
    from tahmeed.ui.accountant.proof.proof_page import Drawer

    photo = {"sha256": "a" * 64, "name": "IMG-1.jpg", "content_type": "image/jpeg", "stored": False}

    async def fake_context(mid, *, around=5, whole_day=False):
        quote = ({"sender": "Innocent", "body": "PARKING 7K EACH", "files": [],
                  "file_names": ["PARKING_KURASINI_14_DEC.xlsx"]} if mid == "pay"
                 else {"sender": "Innocent", "body": "T486", "files": [photo], "file_names": ["IMG-1.jpg"]})
        return {"messages": [{"id": mid, "files": [], "quote": quote}]}

    monkeypatch.setattr(proof_service, "get_context", fake_context)
    from PySide6.QtWidgets import QHBoxLayout, QWidget

    d = Drawer()
    host = QWidget()
    d._files = QHBoxLayout(host)  # the files row the drawer builds when it opens
    d._token = 7
    asyncio.run(d._load_files(7, ["pay"]))
    texts = [d._files.itemAt(i).widget().text() for i in range(d._files.count()) if d._files.itemAt(i).widget()]
    assert any("not in export" in t for t in texts) and "no files" not in texts
    d._token = 8
    asyncio.run(d._load_files(8, ["other"]))
    tips = [d._files.itemAt(i).widget().toolTip() for i in range(d._files.count()) if d._files.itemAt(i).widget()]
    assert tips == ["IMG-1.jpg"]


def test_context_click_quote_goes_to_the_quoted_message(monkeypatch) -> None:
    _app()
    from tahmeed.ui.accountant.proof.context_view import ContextView

    day = [{"id": f"m{i}", "ts": f"2026-12-15T08:{i:02d}:00Z", "day": DAY, "time": f"08:{i:02d}",
            "sender": "A", "body": f"msg {i}", "files": [], "payments": [], "quote": None}
           for i in range(1, 20)]
    # m2 is the payment; it replies to m15 (the bill), which named a file not in the export
    day[1]["quote"] = {"sender": "A", "body": "msg 15", "reply_to": "m15", "message_id": "m14",
                       "files": [], "file_names": ["PARKING_KURASINI_14_DEC.xlsx"]}
    other_day = {"id": "old", "ts": "2026-12-14T08:00:00Z", "day": "2026-12-14", "time": "08:00",
                 "sender": "A", "body": "bill from yesterday", "files": [], "payments": [], "quote": None}

    async def fake_context(mid, *, around=5, whole_day=False):
        if mid == "old":
            return {"messages": [other_day]}
        return {"messages": day if whole_day else [m for m in day if m["id"] == mid]}

    monkeypatch.setattr(proof_service, "get_context", fake_context)
    view = ContextView()
    a = fake_analysis()
    proof = {"day": DAY, "register": {"description": "PARKING", "amount": 7000.0}, "row": a["rows"][0],
             "link": a["links"][0], "payments": [a["payments"][0]], "bill": a["bills"][0]}
    view._token = 1
    asyncio.run(view._show(proof, 1))
    view._set_mode("around")
    assert "m15" not in view._bubbles  # m2 ± 5
    quote = view._quote(day[1]["quote"])
    quote.clicked.emit()
    assert view._mode == "day" and view.flashed == "m15" and "m15" in view._bubbles
    # On another day: fetched, then shown
    view._go_to("old")
    asyncio.run(view._fetch_and_go("old", view._token))
    assert view.flashed == "old" and "old" in view._bubbles
    # The Files panel says which file is missing, instead of just "No files"
    assert "PARKING_KURASINI_14_DEC.xlsx" in view.sheet_note.text() and not view.sheet_note.isHidden()


def test_context_chat_search(monkeypatch) -> None:
    _app()
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent

    from tahmeed.ui.accountant.proof.context_view import ContextView, marked_html, search_pattern

    day = [{"id": f"m{i}", "ts": f"2026-12-15T08:{i:02d}:00Z", "day": DAY, "time": f"08:{i:02d}",
            "sender": "Innocent", "body": f"msg {i}", "files": [], "payments": [], "quote": None}
           for i in range(1, 20)]
    day[3]["body"] = "T219 ELV\nSUFIAN AYUBU MUSSA\n700,000"
    day[12]["body"] = "Truck T219 ELV again"
    day[15]["quote"] = {"sender": "Innocent", "body": "T219 ELV SUFIAN"}  # found through its quote
    day[17]["file_names"] = ["PARKING_KURASINI_14_DEC.xlsx"]

    async def fake_context(mid, *, around=5, whole_day=False):
        return {"messages": day if whole_day else [m for m in day if m["id"] == mid]}

    monkeypatch.setattr(proof_service, "get_context", fake_context)
    view = ContextView()
    a = fake_analysis()
    proof = {"day": DAY, "register": {"description": "MILEAGE", "amount": 300000.0}, "row": a["rows"][0],
             "link": a["links"][0], "payments": [a["payments"][0]], "bill": a["bills"][0]}
    view._token = 1
    asyncio.run(view._show(proof, 1))
    view._set_mode("around")
    view.conv_search.setText("t219elv")  # spaces and case do not matter
    view._run_search()
    assert view._hits == ["m4", "m13", "m16"] and view._mode == "day"  # the whole day is searched
    assert view.hit_count.text() == "1 of 3" and view.flashed == "m4"  # first hit after the payment (m2)
    view._step_hit(1)
    assert view.hit_count.text() == "2 of 3" and view.flashed == "m13"
    view._step_hit(-1)
    view._step_hit(-1)
    assert view.flashed == "m16"  # wraps round
    # Enter: next · Shift+Enter: previous
    view.eventFilter(view.conv_search, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
    assert view.flashed == "m4"
    view.eventFilter(view.conv_search, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.ShiftModifier))
    assert view.flashed == "m16"
    for q, want in (("700000", ["m4"]), ("parking", ["m18"]), ("innocent", [m["id"] for m in day])):
        view.conv_search.setText(q)
        view._run_search()
        assert view._hits == want, q
    view.conv_search.setText("zzz")
    view._run_search()
    assert view.hit_count.text() == "No match" and not view.next_hit.isEnabled()
    # The hit is marked in the text; payment values stay bold.
    html_ = marked_html("T219 ELV paid 300,000", hits=search_pattern("t219elv"), bold=["300,000"])
    assert "<span style='background:#FFE58F;'>T219 ELV</span>" in html_ and "<b>300,000</b>" in html_
    assert marked_html("a <b> & c") == "a &lt;b&gt; &amp; c"
    # A new proof starts with an empty search
    view._reset("x")
    assert view.conv_search.text() == "" and view.hit_count.text() == ""


def test_register_proof_button_dots_and_menu(monkeypatch) -> None:
    _app()
    from unittest.mock import MagicMock

    from PySide6.QtWidgets import QMenu

    monkeypatch.setattr("tahmeed.ui.cashier.excel_grid.asyncio.ensure_future", lambda *_a, **_k: None)
    monkeypatch.setattr("tahmeed.ui.cashier.excel_grid.clear_register_draft", lambda *_a, **_k: None)
    from tahmeed.ui.accountant.proof.register_proof import RegisterProof
    from tahmeed.ui.cashier.dashboard import _TablePage
    from tahmeed.ui.cashier.excel_grid import DailyRegister

    user = MagicMock()
    user._id = "acc-1"
    reg = DailyRegister(user, [])
    page = _TablePage(reg)
    ribbon = page._qb_toolbar
    assert ribbon._btn_proof.isHidden()  # cashiers never see it
    opened: list[str] = []
    days: list = []
    rp = RegisterProof(reg, open_proof=days.append, open_context=opened.append, parent=page)
    n_before = page.layout().count()
    rp.install(page)
    # No header bar, no PROOF column: the page layout is untouched.
    assert page.layout().count() == n_before
    assert not ribbon._btn_proof.isHidden()
    ribbon._btn_proof.click()
    assert len(days) == 1
    # Red dot only on saved entries with no chat payment behind them.
    reg._saved_ids = {0: "r1", 1: "r3", 2: "r4"}
    highs: list[int] = []
    rp.high_checks_changed.connect(highs.append)
    rp.apply(fake_analysis())
    vh = reg.active_table().verticalHeader()
    assert vh._row_marker is not None
    assert [vh._row_marker(i) for i in range(3)] == [None, None, S.RED]
    assert highs == [1]
    # Before the chat is uploaded nothing is flagged.
    a = fake_analysis()
    a["payments"] = []
    rp.apply(a)
    assert vh._row_marker(2) is None
    menu = QMenu()
    rp._extend_menu(menu, 0)
    act = menu.actions()[0]
    assert act.text().startswith("View proof") and act.isEnabled()
    act.trigger()
    assert opened == ["r1"]


def test_large_day_fills_fast() -> None:
    """≈ 300 rows and 150 payments: filling and re-filtering stays quick."""
    import time

    _app()
    a = fake_analysis()
    base_row, base_pay = a["rows"][0], a["payments"][0]
    a["rows"] = [{**base_row, "id": f"r{i}", "truck": f"T{i:03d} EQL", "link_id": f"L{i}",
                  "payment_refs": [f"REF{i:06d}"]} for i in range(300)]
    a["payments"] = [{**base_pay, "ref": f"REF{i:06d}", "time": f"{8 + i // 60:02d}:{i % 60:02d}"}
                     for i in range(150)]
    page = ProofMain()
    page.resize(1230, 940)
    page.show()
    t0 = time.perf_counter()
    page.apply(a, [])
    QApplication.processEvents()
    page.tabs.set_current("all")
    page.tabs.set_current("matched")
    for _ in range(20):
        page.matched.verticalScrollBar().setValue(page.matched.verticalScrollBar().value() + 200)
        QApplication.processEvents()
    elapsed = time.perf_counter() - t0
    assert page.matched.rowCount() == 300 and page.all_tx.rowCount() == 150
    assert elapsed < 1.5, elapsed
    page.close()


# ── Phase 5: manual linking and statuses ─────────────────────────────────


def _candidates() -> dict:
    return {
        "payment": {"ref": "121615QAV1", "day": DAY, "amount": 100000.0, "payee": "SUNDAY"},
        "message": "Paid T734 convoy", "files": 2, "bill": None,
        "rows": [
            {"id": "r4", "day": DAY, "truck": "T734 EQL", "description": "FINAL MILEAGE + CONVOY",
             "amount": 98000.0, "status": "none", "status_label": "No payment", "score": 80,
             "reasons": ["truck", "words"]},
            {"id": "r9", "day": "2025-12-14", "truck": "", "description": "OFFICE TEA", "amount": 5000.0,
             "status": "exact", "status_label": "Exact", "score": 10, "reasons": ["date"]},
        ],
    }


def test_link_dialog_lists_open_entries_and_flags_a_difference(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof.link_dialog import LinkDialog, diff_text, score_tone

    _app()
    pay = fake_analysis()["payments"][2]
    dlg = LinkDialog([pay])  # the candidates load is closed: no loop is running
    rows = _candidates()["rows"] + [
        {"id": "rep:7", "day": DAY, "serial": 7, "truck": "", "description": "PARKING KURASIN",
         "amount": 7000.0, "status": "none", "status_label": "No payment", "score": 0, "reasons": [],
         "payment_refs": []},
    ]
    rows[1]["payment_refs"] = ["121515JH2U"]  # r9 is linked already
    dlg._rows = rows
    dlg._pay_day = DAY
    dlg._fill()
    # Entries not linked yet, best match first; the linked one only on request
    assert [r["id"] for r in dlg.visible_rows()] == ["r4", "rep:7"]
    assert dlg.table.item(0, 6).text() == "Suggested" and dlg.table.item(1, 6).text() == ""
    dlg.show_linked.setChecked(True)
    assert [r["id"] for r in dlg.visible_rows()] == ["r4", "rep:7", "r9"]
    dlg.show_linked.setChecked(False)
    dlg.search.setText("7000")  # amounts without the comma
    assert [r["id"] for r in dlg.visible_rows()] == ["rep:7"]
    dlg.search.setText("")
    assert dlg.ok.text() == "Link" and not dlg.ok.isEnabled()
    dlg.table.item(0, 0).setCheckState(Qt.Checked)  # r4
    dlg.table.item(1, 0).setCheckState(Qt.Checked)  # rep:7: many entries, one payment
    assert dlg.sum_text.text() == "Ticked 2 entries · TZS 105,000"
    assert dlg.flag.text().startswith("⚠ Over 5,000") and dlg.ok.isEnabled()  # flagged, not blocked
    assert dlg.ok.text() == "Link 2 entries"
    assert diff_text(100.0, 100.0) == ("Equals the payment", "green")
    assert score_tone(80) == "green" and score_tone(50) == "amber" and score_tone(49) == "grey"

    calls: list = []

    async def fake_link(rows, refs, **kw):
        calls.append((rows, refs, kw))
        return {"range_from": DAY, "range_to": DAY}

    monkeypatch.setattr(proof_service, "create_link", fake_link)
    asyncio.run(dlg._do_submit())
    assert calls == [(["r4", "rep:7"], ["121615QAV1"], {"diff_reason": None, "note": "", "accepted": False})]
    assert dlg.result_payload == {"range_from": DAY, "range_to": DAY}


def test_link_dialog_accepts_weak_link_and_marks_not_ours(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof.link_dialog import LinkDialog

    _app()
    pay = fake_analysis()["payments"][0]
    dlg = LinkDialog([pay], preselect=["r1"], current={"row_ids": ["r1"], "payment_refs": [pay["ref"]]},
                     report_id="rep")
    dlg._rows = [{"id": "r1", "day": DAY, "truck": "T194 EQL", "description": "MILEAGE", "amount": 300000.0,
                  "status": "weak", "score": 95, "reasons": ["truck", "amount"], "payment_refs": [pay["ref"]]}]
    dlg._fill()
    assert dlg.flag.text() == "✓ Equals the payment"
    seen: list = []

    async def fake_link(rows, refs, **kw):
        seen.append(kw)
        return {}

    async def fake_status(target, ids, status, **kw):
        seen.append((target, ids, status, kw))
        return {}

    monkeypatch.setattr(proof_service, "create_link", fake_link)
    monkeypatch.setattr(proof_service, "set_status", fake_status)
    asyncio.run(dlg._do_submit())
    assert seen[0] == {"diff_reason": None, "note": "", "accepted": True}
    asyncio.run(dlg._do_mark("not_ours", "supplier refund"))
    assert seen[1] == ("payment", [pay["ref"]], "not_ours", {"note": "supplier refund"})
    labels = [a.text() for a in dlg.more.menu().actions()]
    assert labels == ["Not ours / ignore…"]


def test_right_click_links_either_side_and_flags_differences(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof import actions

    _app()
    page = ProofMain()
    page.apply(fake_analysis(), [])
    linked: list = []

    async def fake_link(rows, refs, **kw):
        linked.append((rows, refs))
        return {}

    monkeypatch.setattr(proof_service, "create_link", fake_link)
    ran: list = []
    monkeypatch.setattr(page, "_run", lambda coro: ran.append(asyncio.run(coro)))
    asked: list = []
    monkeypatch.setattr(actions, "confirm_difference", lambda _p, r, pd: asked.append((r, pd)) or True)
    # Many payments → one entry: highlight the payment, right-click → Link … to entry ▸ the entry
    page.tabs.set_current("chat")
    page.chat.selectRow(0)
    menu = page.build_menu("chat")
    sub = next(_submenu(a) for a in menu.actions() if _submenu(a) is not None)
    assert sub.title().startswith("Link 1 payment (100,000) to entry")
    pick = next(a for a in sub.actions() if "T734 EQL" in a.text())
    pick.trigger()
    assert linked == [(["r4"], ["121615QAV1"])] and asked == [(750000.0, 100000.0)]
    # Entries → payment: highlight entries, right-click → Link … to payment ▸ the highlighted payment
    page.tabs.set_current("entries")
    page.entries.selectRow(0)
    menu = page.build_menu("entries")
    sub = next(_submenu(a) for a in menu.actions() if _submenu(a) is not None)
    assert sub.title() == "Link 1 entry (750,000) to payment"
    hl = next(a for a in sub.actions() if a.text().startswith("The 1 highlighted payment"))
    hl.trigger()
    assert linked[-1] == (["r4"], ["121615QAV1"])
    # Cancel on the difference flag: nothing is linked
    monkeypatch.setattr(actions, "confirm_difference", lambda *_a: False)
    hl.trigger()
    assert len(linked) == 2


def test_frozen_action_reopens_then_retries(monkeypatch) -> None:
    from tahmeed.services.api_client import ApiError
    from tahmeed.ui.accountant.proof import actions

    _app()
    tries: list[int] = []
    reopened: list = []

    async def make():
        tries.append(1)
        if len(tries) == 1:
            raise ApiError("frozen", status_code=409, code="proof_frozen")
        return {"ok": True}

    async def fake_reopen(rows, reason):
        reopened.append((rows, reason))
        return {}

    monkeypatch.setattr(actions, "ask_reason", lambda *a, **k: "bank corrected the ref")
    monkeypatch.setattr(proof_service, "reopen", fake_reopen)
    assert asyncio.run(actions.run_action(None, make, reopen_rows=["r1"])) == {"ok": True}
    assert reopened == [(["r1"], "bank corrected the ref")] and len(tries) == 2

    # declined: nothing is reopened, nothing retried
    tries.clear()
    reopened.clear()
    monkeypatch.setattr(actions, "ask_reason", lambda *a, **k: None)
    assert asyncio.run(actions.run_action(None, make, reopen_rows=["r1"])) is None
    assert reopened == [] and len(tries) == 1


def test_page_ticks_outside_and_refresh_on_change(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof.actions import link_context
    from tahmeed.ui.accountant.proof.events import proof_events

    _app()
    page = ProofMain()
    page.set_range(date.fromisoformat(DAY), load=False)
    a = fake_analysis()
    a["rows"][3]["status"] = "outside"
    a["rows"][3]["note"] = "paid cash at the border"
    page.apply(a, [])
    # outside rows sit in Unlinked entries; several can be highlighted
    page.tabs.set_current("entries")
    assert page.entries.rowCount() == 1
    page.entries.selectRow(0)
    texts = [x.text() for x in page.build_menu("entries").actions() if x.text()]
    assert texts == ["Clear paid outside", "Open full context"]
    assert page.drawer.unlink_btn.text() == "Clear outside" and not page.drawer.change_btn.isEnabled()

    pays, link = link_context(a, row_ids=["r3"])
    assert link["id"] == "L2" and [p["ref"] for p in pays] == ["121515LBRF"]

    hits: list = []
    monkeypatch.setattr(page, "refresh", lambda **kw: hits.append(kw))
    proof_events.emit_changed("2025-12-01", "2025-12-02")
    assert hits == []
    proof_events.emit_changed(DAY, DAY)
    assert hits == [{}]
    rows = {r["id"]: r for r in a["rows"]}
    assert proof_cell(rows["r4"], {}, {}) == (S.DOT["outside"], "Outside group · paid cash at the border")


def test_verify_proof_chip_text() -> None:
    from tahmeed.ui.accountant.verify_inbox import proof_chip_text

    assert proof_chip_text(None) == ("", "grey")
    a = fake_analysis()
    assert proof_chip_text(a) == ("Proof 29% · 2 not linked", "amber")
    a["totals"].update(coverage=1.0, rows_not_linked=0, payments_not_linked=0)
    assert proof_chip_text(a) == ("Proof 100% · all linked", "green")
    a["payments"] = []
    assert proof_chip_text(a) == ("Proof · no chat export", "grey")


# ── Phase 6: search and exports ──────────────────────────────────────────


def _search_result() -> dict:
    return {
        "q": "T219 ELV", "days_mapped": [DAY], "more_days": 0,
        "payments": [{"ref": "121515L771", "day": DAY, "time": "15:01", "amount": 3000.0, "payee": "TAHMEED",
                      "posted_by": "Suada", "status": "linked",
                      "rows": [{"id": "6650aa000000000000000001", "day": DAY, "truck": "T219 ELV",
                                "description": "CARBON PERMIT", "amount": 3000.0}]}],
        "messages": [{"id": "m9", "day": DAY, "time": "14:58", "sender": "Innocent",
                      "snippet": "T219 ELV carbon permit", "payment_ref": None, "rows": []}],
        "files": [{"sha256": "ab" * 32, "name": "IMG-1.jpg", "day": DAY, "stored": True,
                   "snippet": "", "payment_ref": None, "rows": []}],
    }


def test_search_box_lists_hits_and_opens_the_register_row(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof.proof_page import ProofPage

    _app()
    page = ProofPage()
    page.resize(1400, 900)
    opened: list = []
    monkeypatch.setattr(page, "open_transaction", opened.append)
    monkeypatch.setattr(page.main, "refresh", lambda **kw: None)
    box = page.main.search
    assert box.show_results(_search_result()) == 3
    assert not box.popup.isHidden()
    texts = " ".join(w.text() for w in box.popup.findChildren(type(S.label(""))))
    assert "PAYMENTS" in texts and "MESSAGES" in texts and "FILES" in texts
    assert "→ row T219 ELV CARBON PERMIT" in texts
    box.popup.picked.emit("payment", _search_result()["payments"][0])
    assert opened == ["6650aa000000000000000001"] and box.popup.isHidden()
    assert page.main.current_range() == (date.fromisoformat(DAY), date.fromisoformat(DAY))
    assert box.show_results({"q": "zzz", "payments": [], "messages": [], "files": []}) == 0


def test_search_hit_without_row_opens_the_payment_context(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof.proof_page import ProofPage

    _app()
    page = ProofPage()
    monkeypatch.setattr(page.main, "refresh", lambda **kw: None)
    shown: list = []

    doc = fake_analysis()

    async def get_analysis(a, b, **kw):
        return doc

    monkeypatch.setattr(proof_service, "get_analysis", get_analysis)
    view = page.context_view()
    monkeypatch.setattr(view, "open_for", lambda **kw: shown.append(kw))
    asyncio.run(page._open_payment(date.fromisoformat(DAY), "121615QAV1"))
    assert shown and shown[0]["payment"]["ref"] == "121615QAV1" and shown[0]["row"] is None
    assert page.stack.currentWidget() is view


def test_export_saves_where_asked(monkeypatch, tmp_path) -> None:
    from tahmeed.ui.accountant.proof import exports

    _app()
    target = tmp_path / "pack.pdf"
    monkeypatch.setattr(exports.QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    opened: list = []
    monkeypatch.setattr(exports.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    btn = S.ghost_button("Proof pack PDF")

    async def make():
        assert btn.text() == "Preparing…" and not btn.isEnabled()
        return b"%PDF-1.7 test", "Proof pack 15 Dec 2026.pdf"

    path = asyncio.run(exports.save_export(None, btn, make, kind="Proof pack"))
    assert path == target and target.read_bytes() == b"%PDF-1.7 test"
    assert btn.text() == "Proof pack PDF" and btn.isEnabled() and [Path(o) for o in opened] == [target]
    assert proof_service._filename({"content-disposition": 'attachment; filename="Proof pack 15 Dec 2026.pdf"'},
                                   "x") == "Proof pack 15 Dec 2026.pdf"


def test_money_in_tab_lists_positive_lines_and_offers_marks() -> None:
    _app()
    page = ProofMain()
    a = fake_analysis()
    a["money_in"] = [
        {"id": "m1", "day": DAY, "sheet": DAY, "serial": 164, "truck": "T219 ELV", "description": "DEDUCT",
         "amount": 100000, "approver": "", "kind": "deduct", "kind_label": "Deduct", "marked": False,
         "note": "", "marked_by": ""},
        {"id": "m2", "day": DAY, "sheet": DAY, "serial": 102, "truck": "T271 EQL",
         "description": "COUNCIL CHARGES", "amount": 52800, "approver": "", "kind": "unknown",
         "kind_label": "Add-back", "marked": False, "note": "", "marked_by": ""},
    ]
    a["totals"].update(money_in_rows=2, money_in_total=152800, money_in_unclassified=1,
                       register_net=-(float(a["totals"]["register_total"]) - 152800),
                       money_in_by_kind={"deduct": 100000, "unknown": 52800})
    page.apply(a)
    t = page._tables["money"]
    assert t.rowCount() == 2
    assert t.item(0, 4).text() == "+" + S.money(100000)
    assert t.item(0, 5).text() == "Add-back · Deduct"
    assert t.item(1, 5).text() == "Add-back"  # every positive line is an add-back
    assert "2 add-backs 152,800" in page.k_register.sub.text()
    assert "to mark" not in page.k_register.sub.text()
    t.selectRow(1)
    labels = [act.text() for act in page.build_menu("money").actions()]
    assert "Mark as deposit" in labels and "Mark as refund" in labels and "Mark as deduct" in labels


def test_sheet_picker_is_off_while_a_report_is_compared() -> None:
    _app()
    page = ProofMain()
    page._report_id = "rep"
    page._sync_sheet_picker()
    assert not page.sheet_edit.isEnabled()
    page._report_id = None
    page._sync_sheet_picker()
    assert page.sheet_edit.isEnabled()


def test_empty_reconciled_day_is_explained() -> None:
    _app()
    page = ProofMain()
    page.set_sheet(date(2026, 12, 16), load=False)
    a = fake_analysis()
    a["rows"] = []
    a["totals"].update(register_rows=0, money_in_rows=0)
    a["sheet_from"] = "2026-12-16"
    page.apply(a)
    assert "No register rows on the 16 Dec 2026 sheet" in page._empty_sheet_note()
    page._report_id = "rep"
    assert page._empty_sheet_note() == ""


def test_footers_total_the_shown_rows_and_count_payments_once() -> None:
    from tahmeed.ui.accountant.proof.proof_page import footer_totals

    pays = {"P1": {"ref": "P1", "amount": 600000, "fee": 2500}}
    shown = [{"id": "a", "amount": 300000, "payment_refs": ["P1"]},
             {"id": "b", "amount": 300000, "payment_refs": ["P1"]}]
    label, sums = footer_totals("matched", shown, 5, pays)
    assert sums == {"TZS": 600000, "Paid": 600000, "Mresho": 2500}  # P1 once, not twice
    assert label == "TOTAL · 2 of 5 lines shown"
    label, sums = footer_totals("chat", [pays["P1"], pays["P1"]], 1, pays)
    assert sums["TZS"] == 600000


def test_page_footer_and_register_total_follow_the_sheet() -> None:
    _app()
    page = ProofMain()
    a = fake_analysis()
    a["money_in"] = [{"id": "m1", "day": DAY, "sheet": DAY, "serial": 9, "truck": "", "description": "DEDUCT",
                      "amount": 100000, "approver": "", "kind": "deduct", "kind_label": "Deduct",
                      "marked": False, "note": "", "marked_by": ""}]
    paid = float(a["totals"]["register_total"])
    a["totals"].update(money_in_rows=1, money_in_total=100000, money_in_unclassified=0,
                       register_net=-(paid - 100000), money_in_by_kind={"deduct": 100000})
    page.apply(a)
    assert page.k_register.value.text() == S.money(paid - 100000)  # = the Excel SUM
    rows_total = sum(float(r["amount"]) for r in a["rows"])
    entries_all = page._footers["entries_all"]
    assert entries_all.text_for(4) == S.money(rows_total - 100000)  # payments less the add-back
    assert page._footers["money"].text_for(4) == "+" + S.money(100000)


def test_all_entries_includes_add_backs_and_totals_like_excel() -> None:
    _app()
    page = ProofMain()
    a = fake_analysis()
    a["money_in"] = [{"id": "m1", "day": DAY, "sheet": DAY, "serial": 2, "truck": "", "description": "DEDUCT",
                      "amount": 100000, "approver": "", "kind": "deduct", "kind_label": "Deduct",
                      "marked": False, "note": "", "marked_by": ""}]
    page.apply(a)
    paid = sum(float(r["amount"]) for r in a["rows"])
    lines = page._lines["entries_all"]
    assert len(lines) == len(a["rows"]) + 1
    t = page._tables["entries_all"]
    row = next(i for i, ln in enumerate(lines) if ln["id"] == "m1")
    assert t.item(row, 4).text() == "+" + S.money(100000)
    assert t.item(row, 6).text() == "Add-back · Deduct"
    assert page._footers["entries_all"].text_for(4) == S.money(paid - 100000)
    assert "add-backs" in page._footers["entries_all"].label
    t.clearSelection()
    t.selectRow(row)
    labels = [act.text() for act in page.build_menu("entries_all").actions()]
    assert "Mark as deduct" in labels and not any(x.startswith("Link") for x in labels)
    assert all(x["id"] != "m1" for x in page.highlighted_entries())


def test_several_confirmations_in_one_message_are_shown_one_by_one() -> None:
    from tahmeed.ui.accountant.proof.context_view import confirmation_parts

    a = "121615QAV1 Accepted. You have sent TZS 100,000.00 to A - Halo Pesa (0622643096) on x."
    b = "You have sent TZS 165,000.00 to B - Airtel Money (255782324883) on y."
    body = f"BS AHMED\n{a}\n\n{b}"
    m = {"body": body, "payments": [
        {"ref": "NOREF-abc", "amount": 165000.0, "start": body.index(b)},
        {"ref": "121615QAV1", "amount": 100000.0, "start": body.index(a)},
    ]}
    parts = confirmation_parts(m)
    assert [h for h, _ in parts] == ["", "1 of 2 · 121615QAV1 · TZS 100,000", "2 of 2 · no ref · TZS 165,000"]
    assert parts[1][1].strip() == a and parts[2][1].strip() == b
    assert confirmation_parts({"body": a, "payments": [{"ref": "X", "start": 0}]}) is None


def test_paid_sheet_table_gives_blocks() -> None:
    _app()
    from tahmeed.ui.accountant.proof.paid_sheet_dialog import PaidSheetDialog

    dlg = PaidSheetDialog(date(2026, 12, 16), date(2026, 12, 16), defer=True)
    dlg.set_blocks([
        {"title": "MUCUBA COUNCIL", "phone": "622643096", "total": 20000.0,
         "lines": [{"truck": "T605EDD", "label": "T605 EDD", "amount": 10000.0},
                   {"truck": "T702EHJ", "label": "T702 EHJ", "amount": 10000.0}]},
    ])
    blocks = dlg.blocks()
    assert blocks == [{"title": "MUCUBA COUNCIL", "phone": "0622643096", "total": 20000.0, "lines": [
        {"truck": "T605 EDD", "label": "T605 EDD", "amount": 10000.0},
        {"truck": "T702 EHJ", "label": "T702 EHJ", "amount": 10000.0}]}]
    # A line added by hand ("10k") changes the sum: the written total no longer stands.
    dlg._append("MUCUBA COUNCIL", "0622643096", "T706 DXY", "10k")
    (b,) = dlg.blocks()
    assert b["lines"][-1]["amount"] == 10000.0 and b["total"] is None
    assert dlg.save_btn.isEnabled()
    dlg._save()
    assert dlg.result["blocks"] == dlg.blocks() and dlg.result["path"] is None


def test_drawer_offers_the_paid_sheet() -> None:
    _app()
    from PySide6.QtWidgets import QLabel, QPushButton

    from tahmeed.ui.accountant.proof.proof_page import Drawer

    d = Drawer()
    hits: list = []
    d.sheet_requested.connect(lambda: hits.append(1))
    d.sheets_requested.connect(lambda: hits.append(2))
    pay = {"ref": "121615QAV1", "amount": 100000.0, "payee": "A", "posted_by": "Suada", "time": "09:35",
           "sheet": {"name": "PKG.xlsx", "title": "MUCUBA COUNCIL", "lines": 10, "amount": 100000.0}}
    d.show_item(title="x", status=("Exact", "green"), explain="", bills=[], payments=[pay],
                warnings=[], message_ids=[], can_open=True)
    texts = [w.text() for w in d.findChildren(QLabel)]
    assert any("MUCUBA COUNCIL · 10 lines" in t for t in texts)
    btn = next(b for b in d.findChildren(QPushButton) if b.text() == "Check against paid list…")
    btn.click()
    next(b for b in d.findChildren(QPushButton) if b.text() == "Kept lists…").click()
    assert hits == [1, 2]


def test_link_dialog_ticks_unsaved_rows_and_highlights_like_excel(monkeypatch) -> None:
    _app()
    from PySide6.QtCore import QItemSelectionModel

    from tahmeed.ui.accountant.proof.link_dialog import LinkDialog

    async def no_saved(ref, **_k):
        return {"rows": [], "payment": {"day": "2026-12-16"},
                "message": "121615QBAC Accepted. You have sent TZS 130,000.00 to ISSA"}

    monkeypatch.setattr(proof_service, "candidates", no_saved)
    drafts = [{"id": f"unsaved:{i}", "day": "2026-12-16", "serial": 30 + i, "truck": f"T{i} DRF",
               "description": "PARKING", "amount": 10000.0 * i, "status": "none"} for i in (1, 2, 3)]
    dlg = LinkDialog([{"ref": "121615QBAC", "amount": 130000.0, "payee": "ISSA", "day": "2026-12-16"}],
                     draft_rows=drafts)
    asyncio.run(dlg._load())
    assert "121615QBAC" in dlg.quote.text()
    assert dlg.table.rowCount() == 3 and dlg.table.item(0, 6).text() == "Not saved"
    assert dlg.empty.isHidden()  # no "save the register" text any more
    dlg._cell_clicked(0, 3)  # double-click ticks a draft row too
    first = dlg._shown[0]["id"]
    assert dlg._checked == {first} and dlg.ok.isEnabled()
    # highlight two rows: the footer counts and sums them, apart from the ticks
    t = dlg.table
    t.clearSelection()
    for i in (1, 2):
        t.selectionModel().select(t.model().index(i, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
    hl = dlg.highlighted()
    assert dlg.hl_text.text() == f"Highlighted 2 · TZS {S.money(sum(r['amount'] for r in hl))}"
    texts = [a.text() for a in dlg.build_menu().actions() if a.text()]
    assert texts[:2] == ["Tick highlighted (2)\tSpace", "Untick highlighted (0)"]
    dlg.set_ticks(hl, True)
    assert dlg._checked == {r["id"] for r in drafts}
    assert dlg.sum_text.text() == "Ticked 3 entries · TZS 60,000"
    dlg.clear_ticks()
    assert not dlg._checked and not dlg.ok.isEnabled()


def test_links_on_draft_rows_carry_the_drafts() -> None:
    proof_service.remember_drafts([{"client_row_id": "c1", "amount": -5000}])
    assert proof_service.drafts_for(["507f1f77bcf86cd799439011"]) == []
    assert any(d["client_row_id"] == "c1" for d in proof_service.drafts_for(["unsaved:c1"]))


def test_highlighted_rows_are_counted_and_summed_like_excel() -> None:
    _app()
    from PySide6.QtCore import QItemSelectionModel

    page = ProofMain()
    a = fake_analysis()
    page.apply(a)
    key = "entries_all"
    t = page._tables[key]
    lines = page._lines[key]
    footer = page._footers[key]
    all_label = footer.label
    assert all_label.startswith("TOTAL") and not footer.selected
    t.clearSelection()
    sm = t.selectionModel()
    for i in (0, 1):
        sm.select(t.model().index(i, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
    want = sum(float(ln["amount"]) for ln in lines[:2])
    assert footer.selected and footer.label.startswith(f"SELECTED · 2 of {len(lines)} lines")
    assert footer.text_for(4) == S.money(want)
    t.clearSelection()
    t.selectRow(0)  # one row: back to the total of all shown rows
    assert not footer.selected and footer.label == all_label


def test_group_rows_offer_taking_one_out_or_the_whole_group() -> None:
    from tahmeed.ui.accountant.proof.actions import plan_text, unlink_plan

    _app()
    page = ProofMain()
    a = fake_analysis()
    page.apply(a, [])
    # a single link: one plain Unlink
    assert [t for t, _ in page.unlink_choices(row_ids=["r1"])] == ["Unlink…"]
    # one entry of the 2-row group: just it out (the other stays), or the whole group
    (one, part), (whole_text, whole) = page.unlink_choices(row_ids=["r2"])
    assert one.startswith("Take this entry out of the group…")
    assert part == [{"link_id": "L2", "group_rows": 2, "group_refs": 1, "row_ids": ["r2"],
                     "refs": ["121515LBRF"], "keep_ids": ["r3"], "keep_refs": ["121515LBRF"]}]
    assert plan_text(part) == "1 entry taken out, 1 stays linked"
    assert whole_text.startswith("Unlink the whole group…")
    assert whole[0]["row_ids"] == ["r2", "r3"] and whole[0]["keep_ids"] == []
    # both rows of the group highlighted: nothing would stay, so one plain Unlink
    assert [t for t, _ in page.unlink_choices(row_ids=["r2", "r3"])] == ["Unlink…"]
    # rows of two links at once
    steps = unlink_plan(a, row_ids=["r1", "r2"])
    assert [s["link_id"] for s in steps] == ["L1", "L2"] and steps[0]["keep_ids"] == []
    # the menu on a highlighted group row
    page.matched.selectRow(1)
    texts = [x.text() for x in page.build_menu("matched").actions() if x.text()]
    assert texts[0] == "Change link…" and texts[1].startswith("Take this entry out")
    assert texts[2].startswith("Unlink the whole group")


def test_a_payment_can_be_taken_out_of_a_group_of_payments() -> None:
    from tahmeed.ui.accountant.proof.actions import unlink_plan

    a = fake_analysis()
    a["links"][1]["payment_refs"] = ["121515LBRF", "121615QAV1"]
    (step,) = unlink_plan(a, refs=["121615QAV1"])
    assert step["row_ids"] == ["r2", "r3"] and step["refs"] == ["121615QAV1"]
    assert step["keep_ids"] == ["r2", "r3"] and step["keep_refs"] == ["121515LBRF"]


def test_highlighted_entries_link_to_several_payments() -> None:
    from tahmeed.ui.accountant.proof.pick_payments_dialog import PickPaymentsDialog

    _app()
    a = fake_analysis()
    rows = [a["rows"][3]]
    dlg = PickPaymentsDialog(rows, a["payments"], preselect=["121615QAV1"])
    # unlinked payments only, until "Show linked too"
    assert [p["ref"] for p in dlg.visible_payments()] == ["121615QAV1"]
    dlg.show_linked.setChecked(True)
    assert len(dlg.visible_payments()) == 3
    dlg.table.item([p["ref"] for p in dlg._shown].index("121515JH2U"), 0).setCheckState(Qt.Checked)
    assert dlg.ticked_total() == 400000.0
    assert "differs by 350,000" in dlg.sum_text.text()
    dlg._accept()
    assert sorted(dlg.picked) == ["121515JH2U", "121615QAV1"]


def test_payment_picker_has_the_chat_beside_and_a_click_highlights_the_row(monkeypatch) -> None:
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QFrame

    from tahmeed.ui.accountant.proof.pick_payments_dialog import PickPaymentsDialog

    _app()
    a = fake_analysis()
    msgs = [{"id": "m4", "ts": "2026-12-15T06:35:00", "day": DAY, "time": "09:35", "sender": "Suada",
             "body": "121615QAV1 Accepted. You have sent TZS 100,000.00 to SUNDAY", "quote": None,
             "files": [], "file_names": [], "payments": [{"ref": "121615QAV1", "amount": 100000.0}]},
            {"id": "m5", "ts": "2026-12-15T06:40:00", "day": DAY, "time": "09:40", "sender": "Innocent",
             "body": "ok", "quote": None, "files": [], "file_names": [], "payments": []}]

    async def ctx(mid, **_k):
        return {"messages": msgs}

    monkeypatch.setattr(proof_service, "get_context", ctx)
    dlg = PickPaymentsDialog([a["rows"][3]], a["payments"], analysis=a)
    chat = dlg.chat
    assert chat is not None and chat._compact
    # only the conversation is shown, the whole day by default
    assert chat._mode == "day" and not chat.reg_card.isVisibleTo(chat)
    pay = next(p for p in a["payments"] if p["ref"] == "121615QAV1")
    chat._pending_flash = "m4"
    asyncio.run(chat._show({"day": DAY, "payments": [pay], "bill": None, "link": None, "row": None,
                            "register": None}, chat._token))
    assert set(chat._bubbles) == {"m4", "m5"}
    # a click on the confirmation highlights its row in the list, without ticking it
    frame = chat._bubbles["m4"].findChild(QFrame, "bubble")
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(5, 5), QPointF(5, 5), Qt.LeftButton,
                        Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(frame, press)
    assert dlg.highlighted_refs() == ["121615QAV1"] and "121615QAV1" not in dlg._ticked
    # a confirmation already linked: "Show linked too" turns on to show it
    dlg.highlight_refs(["121515JH2U"])
    assert dlg.show_linked.isChecked() and dlg.highlighted_refs() == ["121515JH2U"]


def test_unlink_asks_to_confirm_not_a_reason(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof import actions

    _app()
    asked: list[str] = []
    monkeypatch.setattr(actions, "confirm_unlink", lambda _p, text: asked.append(text) or True)
    monkeypatch.setattr(actions, "ask_reason", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked a reason")))
    sent: list[tuple] = []

    async def unlink(link_id, rows, refs, reason, **kw):
        sent.append((link_id, rows, refs, reason))
        return {"ok": True}

    monkeypatch.setattr(proof_service, "unlink", unlink)
    steps = actions.unlink_plan(fake_analysis(), row_ids=["r2"], whole=True)
    assert asyncio.run(actions.run_unlink_plan(None, steps)) == {"ok": True}
    assert asked == ["1 whole group unlinked (2 entries, 1 payment).\n\nUnlink?"]
    assert sent == [("L2", ["r2", "r3"], ["121515LBRF"], "unlinked by hand")]


def test_report_problem_lines_use_the_import_fix_dialog() -> None:
    from types import SimpleNamespace

    from PySide6.QtWidgets import QTableWidget

    from tahmeed.ui.accountant.proof.report_problems import fixes_from, problem_rows
    from tahmeed.ui.dialogs.import_problem_rows_dialog import ImportProblemRowsDialog

    _app()
    problems = [
        {"line": 72, "excel_row": 75, "reason": "missing_date", "serial": None, "description": "HUB BEARING",
         "truck": "KDQ 941D", "tzs": -260000.0, "usd": None, "notes": "", "approver": "AHMED",
         "day": "2026-12-16"},
        {"line": 90, "excel_row": 93, "reason": "empty_description", "serial": 88, "description": "",
         "truck": "T2 BBB", "tzs": -5000.0, "usd": None, "notes": "", "approver": "", "day": "2026-12-16"},
    ]
    rows = problem_rows(problems)
    dlg = ImportProblemRowsDialog(SimpleNamespace(problem_rows=rows, primary_date=date(2026, 12, 17)))
    # only the problem lines; the missing date starts as the line above's
    assert dlg.findChild(QTableWidget).rowCount() == 2
    assert dlg._date_edits[0].date().toString("yyyy-MM-dd") == "2026-12-16"
    assert dlg._desc_edits[0].text() == "HUB BEARING"
    dlg._toggle_skip(1)  # the line with no description: skipped
    dlg._on_apply()
    assert dlg.result() == ImportProblemRowsDialog.Accepted
    assert fixes_from(rows) == [{"line": 72, "description": "HUB BEARING", "day": "2026-12-16"},
                                {"line": 90, "skip": True}]


def test_one_click_anywhere_in_the_tick_cell_ticks() -> None:
    """The box ticks on the first click, wherever in its cell (Qt's own hit area missed it)."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    from tahmeed.ui.accountant.proof.link_dialog import LinkDialog
    from tahmeed.ui.accountant.proof.pick_payments_dialog import PickPaymentsDialog

    _app()
    dlg = LinkDialog([fake_analysis()["payments"][2]])
    dlg._rows = _candidates()["rows"]
    dlg._pay_day = DAY
    dlg._fill()
    dlg.show()
    t = dlg.table
    QApplication.processEvents()

    def click(row: int, dx: int) -> None:
        r = t.visualRect(t.model().index(row, 0))
        QTest.mouseClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(r.left() + dx, r.center().y()))

    rid = dlg._shown[0]["id"]
    for dx in (3, t.columnWidth(0) // 2, t.columnWidth(0) - 3):  # left edge, middle, right edge
        click(0, dx)
        assert rid in dlg._checked and t.item(0, 0).checkState() == Qt.Checked
        click(0, dx)
        assert rid not in dlg._checked and t.item(0, 0).checkState() == Qt.Unchecked
    click(0, 3)
    assert dlg.sum_text.text().startswith("Ticked 1 entry")
    dlg.close()

    a = fake_analysis()
    pick = PickPaymentsDialog([a["rows"][3]], a["payments"])
    pick.show()
    QApplication.processEvents()
    pt = pick.table
    ref = pick._shown[0]["ref"]
    was = ref in pick._ticked
    r = pt.visualRect(pt.model().index(0, 0))
    QTest.mouseClick(pt.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(r.left() + 3, r.center().y()))
    assert (ref in pick._ticked) is not was
    pick.close()


def test_actions_show_a_toast_until_the_tables_reload(monkeypatch) -> None:
    """Link / unlink: a toast while the server works, "· updating" while the
    tables reload, then the green result; a failure just clears it."""
    import asyncio

    from tahmeed.ui.accountant.proof import actions
    from tahmeed.ui.accountant.proof.events import proof_events
    from tahmeed.ui.accountant.proof.proof_page import ProofPage

    _app()
    page = ProofPage()
    page.resize(1200, 800)
    page.show()
    monkeypatch.setattr(actions.QMessageBox, "warning", lambda *a, **k: None)
    toast = page.toast

    async def ok():
        assert toast.isVisible() and toast.display_text().startswith("Unlinking")
        page.main.loading = True  # as when proof_events.changed starts a reload
        return {"ok": True}

    assert asyncio.run(actions.run_action(page, ok, busy="Unlinking", done="Unlinked")) == {"ok": True}
    assert toast.display_text().startswith("Unlinked · updating")
    page.main.loading = False
    page.main.loaded.emit(True)
    assert toast.display_text() == "Unlinked" and toast._kind == "success"

    async def boom():
        raise RuntimeError("network down")

    assert asyncio.run(actions.run_action(page, boom, busy="Linking", done="Linked")) is None
    assert not toast.isVisible()

    page.main.loading = False  # nothing to reload: the result shows at once
    proof_events.done.emit("Cleared")
    assert toast.display_text() == "Cleared"
    page.close()


def test_clicked_payment_shows_its_linked_entries_and_the_difference(monkeypatch) -> None:
    """All transactions: the drawer lists every entry the payment is linked to,
    their total against the payment, and the difference."""
    from tahmeed.ui.accountant.proof.proof_page import ProofPage

    _app()
    page = ProofPage()
    page.resize(1400, 900)
    m = page.main
    monkeypatch.setattr(m.drawer, "_load_files", lambda *a, **k: _noop())
    a = fake_analysis()
    m.apply(a)

    def drawer_text() -> str:
        return " ".join(w.text() for w in m.drawer.findChildren(type(S.label(""))))

    m._show_pay(m._pays_by_ref["121515LBRF"])  # 2 entries, 1,000 + 2,000 = 3,000 paid
    text = drawer_text()
    assert "Linked entries (2) · Register" in text
    assert text.count("CARBON PERMIT") >= 2 and "S/N 2" in text and "S/N 3" in text
    assert "Entries <b>3,000</b>" in text and "✓ equal" in text

    a["payments"][1]["amount"] = 2500.0  # paid less than the entries
    m.apply(a)
    m._show_pay(m._pays_by_ref["121515LBRF"])
    assert "short by" not in drawer_text() and "over by 500" in drawer_text()

    m._show_pay(m._pays_by_ref["121615QAV1"])  # not linked: no entries card
    assert "Linked entr" not in drawer_text()


async def _noop() -> None:
    return None


def test_right_click_payment_goes_to_its_linked_entries(monkeypatch) -> None:
    """Right-click a linked payment → Go to linked entr(y|ies): All entries opens
    with them highlighted, even when a search was hiding them."""
    from tahmeed.ui.accountant.proof.proof_page import ProofPage

    _app()
    page = ProofPage()
    page.resize(1400, 900)
    m = page.main
    monkeypatch.setattr(m.drawer, "_load_files", lambda *a, **k: _noop())
    m.apply(fake_analysis())

    def actions_of(menu):
        out = {}
        for act in menu.actions():
            if _submenu(act) is not None:
                out.update({f"{act.text()} > {k}": v for k, v in actions_of(_submenu(act)).items()})
            elif act.text():
                out[act.text()] = act
        return out

    def highlighted_ids() -> set[str]:
        return {i for ln in m._selected_lines("entries_all") for i in ln["ids"]}

    # one entry: a plain "Go to linked entry"
    m.tabs.set_current("all")
    lines = m._lines["all"]
    m._tables["all"].selectRow(next(i for i, p in enumerate(lines) if p["ref"] == "121515JH2U"))
    acts = actions_of(m.build_menu("all"))
    m.search.edit.setText("zzz-nothing")  # a search that hides every entry
    acts["Go to linked entry"].trigger()
    assert m.tabs.current == "entries_all" and highlighted_ids() == {"r1"}

    # two entries: a sub-menu with "Highlight all" and each entry
    m.tabs.set_current("all")
    m._tables["all"].clearSelection()
    m._tables["all"].selectRow(next(i for i, p in enumerate(m._lines["all"]) if p["ref"] == "121515LBRF"))
    acts = actions_of(m.build_menu("all"))
    sub = [k for k in acts if k.startswith("Go to linked entries (2) > ")]
    assert any("Highlight all 2" in k for k in sub) and sum("CARBON PERMIT" in k for k in sub) == 2
    next(acts[k] for k in sub if "Highlight all" in k).trigger()
    assert m.tabs.current == "entries_all" and highlighted_ids() == {"r2", "r3"}
    assert all(not m._tables["entries_all"].isRowHidden(i) for i, ln in enumerate(m._lines["entries_all"])
               if set(ln["ids"]) & {"r2", "r3"})

    # an unlinked payment has no "Go to" item
    m.tabs.set_current("all")
    m._tables["all"].clearSelection()
    m._tables["all"].selectRow(next(i for i, p in enumerate(m._lines["all"]) if p["ref"] == "121615QAV1"))
    assert not any(k.startswith("Go to") for k in actions_of(m.build_menu("all")))


def test_right_click_entry_goes_to_its_linked_payment(monkeypatch) -> None:
    """Right-click a linked entry → Go to linked payment: All transactions
    opens with it highlighted, even when a search was hiding it."""
    from tahmeed.ui.accountant.proof.proof_page import ProofPage

    _app()
    page = ProofPage()
    page.resize(1400, 900)
    m = page.main
    monkeypatch.setattr(m.drawer, "_load_files", lambda *a, **k: _noop())
    a = fake_analysis()
    m.apply(a)

    def acts(key):
        out = {}
        for act in m.build_menu(key).actions():
            if _submenu(act) is not None:
                out.update({f"{act.text()} > {x.text()}": x for x in _submenu(act).actions() if x.text()})
            elif act.text():
                out[act.text()] = act
        return out

    def picked() -> set[str]:
        return {p["ref"] for p in m._selected_lines("all")}

    m.tabs.set_current("entries_all")
    t = m._tables["entries_all"]
    t.selectRow(next(i for i, ln in enumerate(m._lines["entries_all"]) if "r1" in ln["ids"]))
    menu = acts("entries_all")
    m.search.edit.setText("zzz-nothing")
    menu["Go to linked payment"].trigger()
    assert m.tabs.current == "all" and picked() == {"121515JH2U"}

    # an entry paid by two confirmations: a sub-menu
    a["rows"][0]["payment_refs"] = ["121515JH2U", "121615QAV1"]
    m.apply(a)
    m.tabs.set_current("entries_all")
    t.clearSelection()
    t.selectRow(next(i for i, ln in enumerate(m._lines["entries_all"]) if "r1" in ln["ids"]))
    menu = acts("entries_all")
    sub = [k for k in menu if k.startswith("Go to linked payments (2) > ")]
    assert any("Highlight all 2" in k for k in sub) and any("SUNDAY" in k for k in sub)
    next(menu[k] for k in sub if "Highlight all" in k).trigger()
    assert picked() == {"121515JH2U", "121615QAV1"}

    # an unlinked entry has none
    m.tabs.set_current("entries_all")
    t.clearSelection()
    t.selectRow(next(i for i, ln in enumerate(m._lines["entries_all"]) if "r4" in ln["ids"]))
    assert not any(k.startswith("Go to") for k in acts("entries_all"))


def test_several_highlighted_payments_show_together_and_check_as_one(monkeypatch) -> None:
    """Highlight several confirmations: the side panel shows them as one
    combination (every bubble, their total, the entries their groups hold),
    and right-click offers to check them against one paid list."""
    from tahmeed.ui.accountant.proof import check_list_dialog as cld
    from tahmeed.ui.accountant.proof.proof_page import ProofPage

    _app()
    page = ProofPage()
    page.resize(1400, 900)
    m = page.main
    monkeypatch.setattr(m.drawer, "_load_files", lambda *a, **k: _noop())
    m.apply(fake_analysis())

    def drawer_text() -> str:
        return " ".join(w.text() for w in m.drawer.findChildren(type(S.label(""))))

    pays = [m._pays_by_ref[r] for r in ("121615QAV1", "121515LBRF", "121515JH2U")]
    m._show_pays(pays)
    text = drawer_text()
    assert "3 payments together · TZS 403,000" in text
    assert "2 linked, 1 not" in text
    assert all(r in text for r in ("121615QAV1", "121515LBRF", "121515JH2U"))
    assert "Linked entries (3)" in text and "Entries <b>303,000</b>" in text
    assert m.drawer.change_btn.text() == "Link 3…"

    opened: list = []

    class Fake:
        def __init__(self, sel, **kw):
            opened.append([p["ref"] for p in sel])

        def exec(self):
            return 0

    monkeypatch.setattr(cld, "CheckListDialog", Fake)
    t = m._tables["all"]
    m.tabs.set_current("all")
    t.clearSelection()
    from PySide6.QtCore import QItemSelectionModel

    for i, ln in enumerate(m._lines["all"]):
        t.selectionModel().select(t.model().index(i, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
    menu = m.build_menu("all")
    act = next(a for a in menu.actions() if "against paid list" in a.text())
    assert act.text().startswith("Check 3 payments (403,000)")
    act.trigger()
    assert sorted(opened[0]) == ["121515JH2U", "121515LBRF", "121615QAV1"]
    # the side panel button opens the same check for what it shows
    m._paid_sheet()
    assert len(opened) == 2 and sorted(opened[1]) == sorted(opened[0])
