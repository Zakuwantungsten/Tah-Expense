"""Check a paid list against confirmations (right-click → Check against paid list…)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from tahmeed.ui.accountant.proof.check_list import (  # noqa: E402
    SKIP,
    ListLine,
    check_lines,
    chosen_status,
    desc_key,
    description_counts,
    duplicate_choices,
    keep_choices,
    plan_links,
    position,
    set_ticked,
)

REF = "EXCELPARK1"
DAY = "2026-12-16"
PASTED = """1\tT534 EGD\t7000
2\tT703 EHJ\t7000
3\tT219 ELV\t7000
4\tT518 EEQ\t7000
5\tT759 ELY\t7000
6\tT614 EN\t7000"""


def _row(rid: str, truck: str, amount: float, *, serial: int, day: str = DAY, sheet: str = DAY,
         refs: list[str] | None = None, link_id: str | None = None, desc: str = "PARKING EXCEL") -> dict:
    return {"id": rid, "truck": truck, "amount": amount, "serial": serial, "day": day, "sheet": sheet,
            "description": desc, "payment_refs": refs or [], "link_id": link_id}


def _rows() -> list[dict]:
    return [
        _row("a", "T534 EGD", 7000, serial=10),                       # found
        _row("b", "T703 EHJ", 7000, serial=11, refs=["OTHER1"], link_id="L1"),  # on another confirmation
        _row("b2", "T999 ZZZ", 5000, serial=12, refs=["OTHER1"], link_id="L1"),  # stays on OTHER1
        _row("c1", "T219 ELV", 7000, serial=13),                      # two parkings of one truck
        _row("c2", "T219 ELV", 7000, serial=40, day="2026-12-15", sheet="2026-12-15"),
        _row("d", "T518 EEQ", 10000, serial=14),                      # another amount
        _row("e", "T614 ENG", 7000, serial=15),                       # one letter off ("T614 EN")
        _row("f", "T100 AAA", 3000, serial=16, refs=[REF], link_id="L2"),  # already on this one
        _row("g", "T200 BBB", 4000, serial=17, refs=["OTHER2"], link_id="L3"),  # alone on OTHER2
    ]


LINKS = {"L1": {"row_ids": ["b", "b2"], "payment_refs": ["OTHER1"]},
         "L2": {"row_ids": ["f"], "payment_refs": [REF]},
         "L3": {"row_ids": ["g"], "payment_refs": ["OTHER2"]}}


def _lines() -> list[ListLine]:
    return [ListLine(t, a) for t, a in [("T534 EGD", 7000), ("T703 EHJ", 7000), ("T219 ELV", 7000),
                                        ("T518 EEQ", 7000), ("T759 ELY", 7000), ("T614 EN", 7000)]]


def test_each_line_gets_a_status() -> None:
    checks = check_lines(_lines(), _rows(), REF, DAY)
    assert [c.status for c in checks] == ["found", "move", "choose", "amount", "missing", "choose"]
    assert checks[0].choice == "a" and checks[1].choice == "b"
    # two parkings of T219 ELV: both offered, nearest day first, nothing picked for the desk
    assert [o["id"] for o in checks[2].options] == ["c1", "c2"] and checks[2].choice is None
    assert "2 entries" in checks[2].why
    assert checks[3].choice is None and checks[3].why == "amount differs"
    assert checks[5].why == "truck one letter off" and checks[5].options[0]["id"] == "e"
    assert [chosen_status(c, REF) for c in checks] == ["link", "move", "undecided", "undecided", "missing",
                                                      "undecided"]


def test_position_says_where_the_entry_sits() -> None:
    assert position(_rows()[4]) == "Register · 15 Dec sheet · S/N 40"
    back = _row("x", "T1", 1, serial=3, day="2026-12-14", sheet="2026-12-16")
    assert position(back) == "Register · 16 Dec sheet · S/N 3 · dated 14 Dec"
    assert position({**back, "id": "rep:3"}).startswith("Report Excel")


def test_plan_moves_keep_the_other_groups_and_add_to_this_one() -> None:
    rows = _rows()
    by_id = {r["id"]: r for r in rows}
    checks = check_lines(_lines() + [ListLine("T200 BBB", 4000)], rows, REF, DAY)
    checks[2].choice = "c2"     # the 15 Dec parking
    checks[3].choice = "d"      # take it with the difference
    checks[5].choice = SKIP
    assert not duplicate_choices(checks)
    plan = plan_links(checks, REF, LINKS, by_id)
    # this confirmation keeps "f" and gets the list's entries
    assert plan.refs == [REF] and plan.row_ids == ["f", "a", "b", "c2", "d", "g"]
    assert [r["id"] for r in plan.new_rows] == ["a", "b", "c2", "d", "g"]
    moves = {u["link_id"]: u for u in plan.unlinks}
    assert moves["L1"]["row_ids"] == ["b"] and moves["L1"]["keep_ids"] == ["b2"]
    assert moves["L1"]["keep_refs"] == ["OTHER1"] and not moves["L1"]["emptied"]
    # OTHER2 loses its only entry: whole unlink, back to Unlinked chat
    assert moves["L3"]["emptied"] and moves["L3"]["keep_ids"] == [] and moves["L3"]["keep_refs"] == []


def test_one_entry_for_two_lines_is_caught() -> None:
    rows = _rows()
    checks = check_lines([ListLine("T219 ELV", 7000), ListLine("T219 ELV", 7000)], rows, REF, DAY)
    checks[0].choice = checks[1].choice = "c1"
    assert duplicate_choices(checks) == ["c1"]


def _dialog(monkeypatch):
    from tahmeed.ui.accountant.proof import check_list_dialog as mod

    QApplication.instance() or QApplication([])
    monkeypatch.setattr("tahmeed.ui.async_utils.schedule_coro", lambda coro: coro.close())
    pay = {"ref": REF, "amount": 42000.0, "payee": "EXCEL PARKING", "day": DAY, "time": "10:00",
           "posted_by": "Suada", "message_ids": ["m1"]}
    others = [{"ref": "OTHER1", "payee": "ISSA", "amount": 12000.0}, {"ref": "OTHER2", "payee": "JOHN"}]
    dlg = mod.CheckListDialog(pay, payments=[pay, *others])
    dlg.set_rows(_rows(), LINKS)
    blocks = [{"title": "PARKING EXCEL 7K", "lines": [{"truck": ln.truck.replace(" ", ""), "label": ln.truck,
                                                       "amount": ln.amount} for ln in _lines()]}]
    dlg.set_blocks(blocks)
    return dlg


def test_dialog_flags_then_links_after_choices(monkeypatch) -> None:
    dlg = _dialog(monkeypatch)
    assert "List 6 lines" in dlg.total_text.text() and "42,000" in dlg.total_text.text()
    assert "✓ the list adds up" in dlg.total_text.text()
    assert "3 to choose" in dlg.counts.text() and "1 not in the register" in dlg.counts.text()
    assert "Already linked to 1 entry" in dlg.own_note.text()
    assert not dlg.ok.isEnabled() and "Choose an entry" in dlg.foot_note.text()
    # the drop-down shows where each entry sits and what holds it
    box = dlg.table.cellWidget(1, 5)
    assert "S/N 11" in box.currentText() and "on OTHER1 (ISSA)" in box.currentText()
    dlg.choose(2, "c1")
    dlg.choose(3, SKIP)
    dlg.choose(5, "e")
    assert dlg.ok.isEnabled() and dlg.ok.text() == "Link 4 entries"
    warns = dlg.warnings(dlg.plan())
    assert any(w.startswith("Move T703 EHJ 7,000 from OTHER1 (ISSA): it keeps its other 1 entry") for w in warns)
    assert any("1 line(s) are not in the register" in w and "T759 ELY" in w for w in warns)
    assert any("skipped or unticked: T518 EEQ" in w for w in warns)


def test_dialog_catches_a_list_total_that_differs(monkeypatch) -> None:
    dlg = _dialog(monkeypatch)
    dlg._amount = 50000.0
    dlg._refresh()
    assert "list short by 8,000" in dlg.total_text.text()
    for i, v in ((2, "c1"), (3, "d"), (5, "e")):
        dlg.choose(i, v)
    warns = dlg.warnings(dlg.plan())
    assert any("adds up to 42,000, the payment is 50,000" in w for w in warns)
    assert any(w.startswith("T518 EEQ: list 7,000, entry 10,000") for w in warns)


def test_pasted_list_reads_into_lines() -> None:
    import importlib.util
    import sys
    from pathlib import Path

    import pytest

    backend = Path(__file__).resolve().parents[1] / "backend"
    if importlib.util.find_spec("app") is None and backend.is_dir():
        sys.path.insert(0, str(backend))
    try:
        from app.chat_evidence import paid_sheet  # the server's reader, as "Read pasted" uses it
    except ImportError:
        pytest.skip("backend package not importable here")
    blocks = [b.to_doc() for b in paid_sheet.parse_text(PASTED)]
    lines = [x for b in blocks for x in b["lines"]]
    assert len(lines) == 6 and lines[-1]["label"] == "T614 EN" and lines[0]["amount"] == 7000


def test_moves_wait_for_a_server_that_sends_whole_groups(monkeypatch) -> None:
    """An older server sends no ``links``: a move would drop the other group's entries, so it waits."""
    dlg = _dialog(monkeypatch)
    dlg.set_rows(_rows(), {})
    for i, v in ((2, "c1"), (3, SKIP), (5, "e")):
        dlg.choose(i, v)
    assert not dlg.ok.isEnabled() and "restart the backend" in dlg.foot_note.text()
    dlg.choose(1, SKIP)  # skip the move: the rest can still be linked
    assert dlg.ok.isEnabled()


# ── what the list paid for (descriptions), unticking, several confirmations


def _kind_rows() -> list[dict]:
    return [
        _row("p1", "T534 EGD", 7000, serial=1, desc="PARKING"),
        _row("f1", "T534 EGD", 7000, serial=2, desc="COUNCIL CHARGES"),   # same truck, other kind
        _row("p2", "T703 EHJ", 7000, serial=3, desc="PARKING KURASIN"),
        _row("f3", "T219 ELV", 7000, serial=4, desc="CITY COUNCIL"),      # only under another kind
    ]


def test_descriptions_limit_what_is_matched() -> None:
    lines = [ListLine("T534 EGD", 7000), ListLine("T703 EHJ", 7000), ListLine("T219 ELV", 7000)]
    rows = _kind_rows()
    # no description picked: T534 has two entries, the desk must choose
    assert [c.status for c in check_lines(lines, rows, REF, DAY)] == ["choose", "found", "found"]
    picked = {"PARKING", "PARKING KURASIN"}
    checks = check_lines(lines, rows, REF, DAY, picked)
    assert [c.status for c in checks] == ["found", "found", "other"]
    assert checks[0].choice == "p1" and checks[0].others == {"f1"}   # the council one: offered last, by hand
    assert [o["id"] for o in checks[0].options] == ["p1", "f1"]
    assert checks[2].choice is None and checks[2].why == "only under CITY COUNCIL"
    assert chosen_status(checks[2], REF) == "undecided"
    rows.append(_row("z", "T888 ZZZ", 1000, serial=9, desc="PARKING"))   # not on the list
    counts = description_counts(rows, lines)
    assert counts[0] == ("PARKING", 2, 1)   # 2 entries, 1 of the list's trucks: ranked by list trucks
    assert {k for k, _n, _h in counts} == {"PARKING", "COUNCIL CHARGES", "PARKING KURASIN", "CITY COUNCIL"}
    assert desc_key({"description": "Parking  T534 EGD"}) == "PARKING"


def test_hand_choices_survive_a_description_change_automatic_ones_do_not() -> None:
    lines = [ListLine("T534 EGD", 7000), ListLine("T703 EHJ", 7000)]
    rows = [_row("f1", "T534 EGD", 7000, serial=2, desc="COUNCIL CHARGES"),
            _row("p2", "T703 EHJ", 7000, serial=3, desc="PARKING")]
    old = check_lines(lines, rows, REF, DAY)
    assert old[0].choice == "f1"          # picked on its own (no description yet)
    set_ticked(old[1], False)             # the desk unticks T703
    new = keep_choices(check_lines(lines, rows, REF, DAY, {"PARKING"}), old)
    assert new[0].choice is None and new[0].status == "other"   # not carried over: picked automatically
    assert new[1].choice == SKIP and new[1].prev == "p2"          # carried over: the desk's


def test_untick_a_wrong_find_and_take_an_old_one_off() -> None:
    rows = _rows()
    by_id = {r["id"]: r for r in rows}
    checks = check_lines(_lines() + [ListLine("T100 AAA", 3000)], rows, REF, DAY)
    for c in checks:
        if c.choice is None and c.status != "missing":
            c.choice = SKIP
    assert checks[0].ticked and checks[6].choice == "f"   # T100 AAA: already on this confirmation
    set_ticked(checks[0], False)
    assert checks[0].choice == SKIP and checks[0].prev == "a" and not checks[0].ticked
    set_ticked(checks[6], False)          # found by mistake: take it off
    plan = plan_links(checks, REF, LINKS, by_id)
    assert "a" not in plan.row_ids and "f" not in plan.row_ids and [r["id"] for r in plan.dropped] == ["f"]
    set_ticked(checks[0], True)
    assert checks[0].choice == "a"


def test_several_confirmations_are_one_group() -> None:
    rows = [_row("a", "T534 EGD", 7000, serial=10),
            _row("x", "T1", 5000, serial=1, refs=["P2"], link_id="LA"),
            _row("y", "T2", 6000, serial=2, refs=["P3", "Q9"], link_id="LB")]
    links = {"LA": {"row_ids": ["x"], "payment_refs": ["P2"]},
             "LB": {"row_ids": ["y"], "payment_refs": ["P3", "Q9"]}}
    checks = check_lines([ListLine("T534 EGD", 7000), ListLine("T2", 6000)], rows, ["P1", "P2", "P3"], DAY)
    assert [c.status for c in checks] == ["found", "this"]   # "y" is on P3: one of these
    plan = plan_links(checks, ["P1", "P2", "P3"], links, {r["id"]: r for r in rows})
    assert plan.unlinks == [] and plan.joined == 2
    assert set(plan.row_ids) == {"x", "y", "a"} and set(plan.refs) == {"P1", "P2", "P3", "Q9"}


def test_dialog_for_three_confirmations_with_a_description(monkeypatch) -> None:
    from tahmeed.ui.accountant.proof import check_list_dialog as mod

    QApplication.instance() or QApplication([])
    monkeypatch.setattr("tahmeed.ui.async_utils.schedule_coro", lambda coro: coro.close())
    pays = [{"ref": f"Q{i}", "amount": a, "payee": n, "day": DAY, "time": "09:35", "message_ids": [f"m{i}"]}
            for i, (a, n) in enumerate([(7000.0, "SUNDAY"), (7000.0, "ABDUL"), (7000.0, "ISSA")])]
    dlg = mod.CheckListDialog(pays, payments=pays)
    assert "3 confirmations together" in dlg.findChildren(type(dlg.foot_note))[0].text()
    dlg.set_rows(_kind_rows(), {})
    dlg.set_blocks([{"title": "PKG", "lines": [{"label": t, "amount": 7000} for t in
                                                ("T534 EGD", "T703 EHJ", "T219 ELV")]}])
    assert "3 payments together <b>21,000</b>" in dlg.total_text.text() and "✓" in dlg.total_text.text()
    assert dlg.kinds_row.isVisibleTo(dlg) and "every description" in dlg.kinds_note.text()
    btn = next(b for b in dlg.kind_buttons() if b.property("kind") == "PARKING")
    btn.click()
    next(b for b in dlg.kind_buttons() if b.property("kind") == "PARKING KURASIN").click()
    assert dlg._kinds == {"PARKING", "PARKING KURASIN"}
    assert dlg.statuses() == ["link", "link", "undecided"]
    assert dlg.table.cellWidget(2, 4).layout().itemAt(0).widget().text() == "Choose: other desc."
    assert dlg.table.cellWidget(2, 5).itemText(1).startswith("Other description: T219 ELV")
    # untick a wrong find by clicking its tick cell; tick it back
    dlg._tick_cell(1, 0)
    assert dlg.statuses()[1] == "skip" and dlg.table.cellWidget(1, 4).layout().itemAt(0).widget().text() == "Unticked"
    dlg._tick_cell(1, 0)
    assert dlg.statuses()[1] == "link"
    dlg.choose(2, SKIP)
    plan = dlg.plan()
    assert sorted(plan.refs) == ["Q0", "Q1", "Q2"] and plan.row_ids == ["p1", "p2"]
    assert dlg.ok.isEnabled() and dlg.ok.text() == "Link 2 entries"
