"""Reconciled (sheet) days: back-dated lines count on the sheet they are on."""

from __future__ import annotations

from datetime import date, datetime

from app.chat_evidence.analysis import register_day
from app.chat_evidence.report import report_rows, sheet_days


def _line(n: int, day: str, tzs: float = -1000.0) -> dict:
    return {"line": n, "serial": n, "day": day, "description": f"ITEM {n}", "truck": "",
            "tzs": tzs, "usd": None, "notes": "", "approver": ""}


def _sheet(day: str, n: int, start: int = 1) -> list[dict]:
    return [_line(start + i, day) for i in range(n)]


def test_back_dated_lines_join_their_sheet() -> None:
    rows = _sheet("2026-12-15", 20) + [_line(100, "2026-12-09"), _line(101, "2026-12-08")]
    days = sheet_days(rows)
    assert days[100] == days[101] == "2026-12-15"
    assert days[1] == "2026-12-15"


def test_two_sheets_keep_their_own_days() -> None:
    rows = _sheet("2026-12-15", 20) + _sheet("2026-12-16", 30, start=50) + [_line(200, "2026-12-14")]
    days = sheet_days(rows)
    assert days[1] == "2026-12-15"
    assert days[50] == "2026-12-16"
    assert days[200] == "2026-12-15"  # the next sheet day after it


def test_report_rows_include_back_dated_and_skip_money_in() -> None:
    lines = _sheet("2026-12-15", 10) + [_line(100, "2026-12-09", -420000), _line(101, "2026-12-15", 52800)]
    report = {"_id": "rep", "rows": lines}
    rows = report_rows(report, date(2026, 12, 15), date(2026, 12, 15))
    assert len(rows) == 11  # 10 + the back-dated one; the +52,800 is money in
    back = next(r for r in rows if r.id == "rep:100")
    assert back.day == "2026-12-09" and back.sheet == "2026-12-15"
    assert report_rows(report, date(2026, 12, 9), date(2026, 12, 9)) == []


def test_register_day_prefers_import_primary_date() -> None:
    assert register_day({"date": datetime(2026, 12, 8)}) == "2026-12-08"
    assert register_day({"date": datetime(2026, 12, 8),
                         "import_primary_date": datetime(2026, 12, 15)}) == "2026-12-15"


def test_money_in_is_classified_from_description() -> None:
    from app.chat_evidence.money_in import classify

    assert classify("DEDUCT") == "deduct"
    assert classify("DEDUCT REFUND T219") == "deduct"
    assert classify("REFUND FROM DRIVER") == "refund"
    assert classify("CASH DEPOSIT FROM OFFICE") == "deposit"
    assert classify("COUNCIL CHARGES") == "unknown"


def test_report_money_in_lines_and_totals() -> None:
    from app.chat_evidence.money_in import totals
    from app.chat_evidence.report import report_money_in

    lines = _sheet("2026-12-15", 10) + [_line(102, "2026-12-15", 52800), _line(164, "2026-12-15", 100000)]
    lines[-1]["description"] = "DEDUCT"
    money = report_money_in({"_id": "rep", "rows": lines}, date(2026, 12, 15), date(2026, 12, 15))
    assert [m["id"] for m in money] == ["rep:102", "rep:164"]
    marked = [{**m, "kind": "deduct" if m["description"] == "DEDUCT" else "unknown"} for m in money]
    t = totals(marked)
    assert t["money_in_total"] == 152800
    assert t["money_in_by_kind"]["deduct"] == 100000
    assert t["money_in_unclassified"] == 1


def test_unsaved_rows_become_rows_and_money_in_unless_already_saved() -> None:
    import asyncio

    from app.chat_evidence.analysis import unsaved_lines

    class Cursor:
        def __init__(self, docs):
            self.docs = docs

        def __aiter__(self):
            async def gen():
                for d in self.docs:
                    yield d
            return gen()

    class Tx:
        def find(self, query, projection=None):
            wanted = set(query["client_row_id"]["$in"])
            return Cursor([{"client_row_id": c} for c in wanted & {"saved"}])

    class Db:
        transactions = Tx()

    unsaved = [
        {"client_row_id": "a", "day": "2026-12-15", "sheet": "2026-12-16", "serial": 1,
         "description": "mileage", "truck": "t194 eql", "amount": -300000, "approver": "said"},
        {"client_row_id": "b", "day": "2026-12-15", "sheet": "2026-12-16", "serial": 2,
         "description": "DEDUCT", "amount": 100000},
        {"client_row_id": "saved", "day": "2026-12-15", "sheet": "2026-12-16", "serial": 3,
         "description": "X", "amount": -5},
        {"client_row_id": "other", "day": "2026-12-15", "sheet": "2026-12-17", "serial": 4,
         "description": "Y", "amount": -5},
    ]
    rows, money = asyncio.run(unsaved_lines(Db(), unsaved, "2026-12-16", "2026-12-16"))
    assert [r.id for r in rows] == ["unsaved:a"]
    assert rows[0].amount == 300000 and rows[0].day == "2026-12-15" and rows[0].sheet == "2026-12-16"
    assert rows[0].description == "MILEAGE" and rows[0].truck == "T194 EQL"
    assert [m["id"] for m in money] == ["unsaved:b"]
