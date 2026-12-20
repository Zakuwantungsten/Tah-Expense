"""Paid sheets: reading the Excel a payment paid, tying blocks to
confirmations and lines to register rows."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import openpyxl

from app.chat_evidence.linker import Msg, Payment, Posting, cash_out_allowance
from app.chat_evidence.paid_sheet import (
    link_sheets,
    match_blocks,
    parse_excel,
    parse_text,
    sheet_checks,
)
from app.chat_evidence.register_match import Row

DAY = "2026-12-16"
MUCUBA = ["T605 EDD", "T702 EHJ", "T706 DXY"]
BRAVO = ["T531 DRF", "T592 DRE"]
COUNCIL = ["T531 DRF", "T220 ELV", "T474 EKZ"]


def _pkg_xlsx() -> bytes:
    """Blocks as in PKG AND CNL: title, header, trucks, TOTAL, PHONE."""
    wb = openpyxl.Workbook()
    ws = wb.active
    for title, trucks, price, phone in (
        ("MUCUBA COUNCIL", MUCUBA, 10000, "PHONE: 0622643096"),
        ("TAHMEED PARKING BILL – BRAVO MCHICHA", BRAVO, 15000, "PHONE: +255 782 324 883"),
        ("MCHICHA COUNCIL", COUNCIL, 10000, "PHONE: 0795707962"),
    ):
        ws.append([None, title])
        ws.append([None, "TRUCK NUMBER", "NUMBER OF DAYS", "PRICE (TZS)", "TOTAL PRICE (TZS)"])
        for t in trucks:
            ws.append([None, t, 1, price, price])
        ws.append([None, "TOTAL PRICE", None, None, price * len(trucks)])
        ws.append([None, phone])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _list_xlsx() -> bytes:
    """A numbered list with the rate in its title, and a plate the truck
    pattern does not take."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["PARKING KURASINI 7K", None])
    ws.append(["No.", "Vehicle Code"])
    for i, t in enumerate(["T534 EGD", "T614 EN", "T703 EHJ"], 1):
        ws.append([i, t])
    ws.append(["Total amount", 21000])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_reads_blocks_with_phone_and_total():
    blocks = parse_excel(_pkg_xlsx(), "PKG.xlsx")
    assert [(b.title, b.phone, b.total, len(b.lines)) for b in blocks] == [
        ("MUCUBA COUNCIL", "622643096", 30000, 3),
        ("TAHMEED PARKING BILL – BRAVO MCHICHA", "782324883", 30000, 2),
        ("MCHICHA COUNCIL", "795707962", 30000, 3),
    ]
    assert blocks[1].lines[0].truck == "T531DRF" and blocks[1].lines[0].amount == 15000


def test_reads_a_list_with_the_rate_in_its_title():
    (b,) = parse_excel(_list_xlsx(), "PARKING.xlsx")
    assert b.unit == 7000 and b.total == 21000 and b.lines_total == 21000
    assert [x.truck for x in b.lines] == ["T534EGD", "T614EN", "T703EHJ"]


def test_reads_pasted_lines():
    text = (
        "MUCUBA COUNCIL\n"
        "T605 EDD\t1\t10000\t10000\n"
        "T702 EHJ 10k\n"
        "TOTAL 20,000\n"
        "PHONE: 0622643096\n"
        "BRAVO MCHICHA 15K\n"
        "T531 DRF\n"
        "T592 DRE\n"
    )
    a, b = parse_text(text)
    assert (a.title, a.phone, a.total, [x.amount for x in a.lines]) == (
        "MUCUBA COUNCIL", "622643096", 20000, [10000, 10000])
    assert (b.title, b.unit, b.lines_total) == ("BRAVO MCHICHA 15K", 15000, 30000)


def _pay(ref: str, amount: float, phone: str) -> Payment:
    ts = datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc)
    msg = Msg(id=f"m-{ref}", ts=ts, sender="Suada", body="", day=DAY)
    return Payment(ref=ref, amount=amount, fee=0, commission=0, payee="X", phone=phone, acct="",
                   control_no=None, channel="SELCOM", postings=[Posting(msg, [])])


def _rows(skip: str = "") -> list[Row]:
    out, n = [], 0
    for trucks, price in ((MUCUBA, 10000), (BRAVO, 15000), (COUNCIL, 10000)):
        for t in trucks:
            n += 1
            if t == skip and price == 10000 and trucks is MUCUBA:
                continue
            out.append(Row(id=f"r{n}", day=DAY, description="PARKING", truck=t, amount=price, serial=n))
    # A same-amount row of another truck must not be taken.
    out.append(Row(id="r99", day=DAY, description="CITY COUNCIL", truck="T454 EAG", amount=10000, serial=99))
    return out


def _sheet() -> dict:
    blocks = parse_excel(_pkg_xlsx(), "PKG.xlsx")
    return {"_id": "s1", "name": "PKG.xlsx", "blocks": [b.to_doc() for b in blocks],
            "day_from": DAY, "day_to": DAY, "payment_refs": []}


def test_blocks_go_to_their_confirmations_and_lines_to_their_rows():
    pays = [_pay("QAV1", 30000, "622643096"), _pay("QB3A", 30000, "782324883"),
            _pay("QBAC", 30000, "795707962")]
    results = match_blocks([_sheet()], pays, cash_out_allowance)
    assert [(r.ref, r.why) for r in results] == [
        ("QAV1", ["phone", "amount"]), ("QB3A", ["phone", "amount"]), ("QBAC", ["phone", "amount"])]
    rows = _rows()
    links = link_sheets(results, rows, {p.ref: p for p in pays}, {p.ref for p in pays}, cash_out_allowance)
    assert [(lk.kind, lk.payment_refs, lk.row_ids) for lk in links] == [
        ("exact", ["QAV1"], ["r1", "r2", "r3"]),
        ("exact", ["QB3A"], ["r4", "r5"]),
        ("exact", ["QBAC"], ["r6", "r7", "r8"]),
    ]
    assert sheet_checks(results, [_sheet()], {p.ref: p for p in pays}, lambda d: True) == []


def test_a_line_missing_from_the_register_is_raised():
    pays = [_pay("QAV1", 30000, "622643096")]
    results = match_blocks([_sheet()], pays, cash_out_allowance)
    rows = _rows(skip="T702 EHJ")
    links = link_sheets(results, rows, {p.ref: p for p in pays}, {"QAV1"}, cash_out_allowance)
    (lk,) = links
    assert lk.kind == "group" and lk.diff_reason == "partial" and lk.row_ids == ["r1", "r3"]
    checks = sheet_checks(results, [_sheet()], {p.ref: p for p in pays}, lambda d: True)
    by_type = {}
    for c in checks:
        by_type.setdefault(c.type, []).append(c)
    (missing,) = by_type["sheet_line_missing"]
    assert missing.amount == 10000 and "T702 EHJ 10,000" in missing.detail
    # The two blocks nobody paid are raised, each once.
    assert len(by_type["sheet_block_unpaid"]) == 2
    assert len({c.id for c in by_type["sheet_block_unpaid"]}) == 2


def test_amount_alone_needs_a_single_candidate():
    sheet = _sheet()
    sheet["blocks"] = sheet["blocks"][:1]
    sheet["blocks"][0]["phone"] = None
    one = match_blocks([sheet], [_pay("A", 30000, "700000001")], cash_out_allowance)
    assert one[0].ref == "A" and one[0].why == ["amount", "only payment of it"]
    two = match_blocks([sheet], [_pay("A", 30000, "700000001"), _pay("B", 30000, "700000002")],
                       cash_out_allowance)
    assert two[0].ref is None
    sheet["payment_refs"] = ["B"]  # chosen in the drawer
    chosen = match_blocks([sheet], [_pay("A", 30000, "700000001"), _pay("B", 30000, "700000002")],
                          cash_out_allowance)
    assert chosen[0].ref == "B"


def test_payment_days_outside_the_sheet_are_not_used():
    sheet = _sheet()
    p = _pay("QAV1", 30000, "622643096")
    p.postings[0].msg.day = (datetime(2026, 12, 16) + timedelta(days=5)).date().isoformat()
    assert match_blocks([sheet], [p], cash_out_allowance)[0].ref is None


# ------------------------------------------------------------ API (needs MongoDB)

async def test_api_paid_sheet_links_lines_and_can_be_removed(tmp_path):
    from types import SimpleNamespace

    import httpx
    from bson import ObjectId

    from app.dependencies import current_user
    from app.main import create_app
    from tests.test_chat_evidence_match import ACTOR, _settings
    import uuid

    from pymongo import AsyncMongoClient

    from app.chat_evidence import store as store_module

    client = AsyncMongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=800)
    try:
        await client.admin.command("ping")
    except Exception:
        await client.close()
        import pytest

        pytest.skip("no MongoDB")
    db = client[f"tahmeed_test_sheet_{uuid.uuid4().hex[:10]}"]
    store_module._indexes_ready = False
    try:
        mid = ObjectId()
        body = ("121615QAV1 Accepted. You have sent TZS 20,000.00 to SUNDAY - Halo Pesa (0622643096) "
                "on 2026-12-16 09:31:47. Charge is FREE.\n\n121615QBAC Accepted. You have sent TZS "
                "10,000.00 to ISSA - M-Pesa (0795707962) on 2026-12-16 09:34:22. Charge is FREE.")
        await db.chat_messages.insert_one({
            "_id": mid, "msg_key": "k1", "ts": datetime(2026, 12, 16, 6, 35, tzinfo=timezone.utc),
            "day": DAY, "local_time": "09:35", "sender": "Suada", "body": body, "kind": "payment",
            "parser_version": 4, "files": []})
        for ref, amount, phone in (("121615QAV1", 20000, "622643096"), ("121615QBAC", 10000, "795707962")):
            await db.chat_payments.insert_one({
                "ref": ref, "amount": amount, "phone": phone, "acct": "0" + phone, "payee": "X",
                "channel": "SELCOM", "day": DAY, "message_ids": [mid], "first_message_id": mid})
        rows = [("T605 EDD", 10000), ("T702 EHJ", 10000), ("T531 DRF", 10000), ("T454 EAG", 20000)]
        await db.transactions.insert_many([
            {"date": datetime(2026, 12, 16), "import_primary_date": datetime(2026, 12, 16), "day_order": i + 1,
             "truck_number": t, "description": "PARKING", "amount": -a, "currency": "TZS", "payee": ""}
            for i, (t, a) in enumerate(rows)])
        settings = _settings(tmp_path)
        app = create_app(settings=settings, database=SimpleNamespace(db=db))
        app.state.settings = settings
        app.state.database = SimpleNamespace(db=db)
        app.dependency_overrides[current_user] = lambda: ACTOR
        text = ("MUCUBA COUNCIL\nT605 EDD 10,000\nT702 EHJ 10,000\nTOTAL 20,000\nPHONE 0622643096\n"
                "MCHICHA COUNCIL\nT531 DRF 10,000\nT999 ZZZ 5,000\nTOTAL 15,000\nPHONE 0795707962\n")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/proof/paid-sheets/read", json={"text": text})
            assert r.status_code == 200, r.text
            assert [b["title"] for b in r.json()["blocks"]] == ["MUCUBA COUNCIL", "MCHICHA COUNCIL"]
            r = await c.post("/v1/proof/paid-sheets", json={
                "text": text, "range_from": DAY, "range_to": DAY, "payment_refs": ["121615QAV1"]})
            assert r.status_code == 201, r.text
            sheet_id = r.json()["sheet"]["_id"]
            r = await c.get("/v1/proof/analysis", params={"from": DAY, "to": DAY})
            a = r.json()
            pays = {p["ref"]: p for p in a["payments"]}
            assert pays["121615QAV1"]["status"] == "linked" and pays["121615QAV1"]["row_count"] == 2
            assert pays["121615QAV1"]["sheet"]["title"] == "MUCUBA COUNCIL"
            # MCHICHA: 15,000 on the sheet, 10,000 paid — matched by phone; its T999 ZZZ line is not in
            # the register and is raised.
            missing = [c for c in a["checks"] if c["type"] == "sheet_line_missing"]
            assert len(missing) == 1 and "T999 ZZZ" in missing[0]["detail"]
            assert a["totals"]["sheet_lines_missing"] == 1
            # The message context says where each confirmation sits.
            r = await c.get(f"/v1/proof/messages/{mid}/context", params={"around": 0})
            (msg,) = [m for m in r.json()["messages"] if m["id"] == str(mid)]
            assert [p["ref"] for p in msg["payments"]] == ["121615QAV1", "121615QBAC"]
            assert msg["payments"][1]["start"] == body.index("121615QBAC")
            r = await c.delete(f"/v1/proof/paid-sheets/{sheet_id}")
            assert r.status_code == 200, r.text
            r = await c.get("/v1/proof/analysis", params={"from": DAY, "to": DAY})
            assert r.json()["paid_sheets"] == []
            assert not [c for c in r.json()["checks"] if c["type"].startswith("sheet_")]
    finally:
        await client.drop_database(db.name)
        await client.close()
        store_module._indexes_ready = False


def test_unrelated_rows_do_not_pay_a_confirmation_as_cash_out():
    """Two CITY COUNCIL rows of 46,000 (92,000) are not a 100,000 payment to
    SUNDAY VICTOR MWAYA with an 8,000 "cash-out fee": nothing ties them."""
    from app.chat_evidence.register_match import match_register

    rows = [Row(id="r5", day=DAY, description="CITY COUNCIL", truck="T454 EAG", amount=46000, serial=5),
            Row(id="r101", day=DAY, description="CITY COUNCIL", truck="T860 EKS", amount=46000, serial=101)]
    p = _pay("121615QAV1", 100000, "622643096")
    p.payee = "SUNDAY VICTOR MWAYA"
    assert [lk for lk in match_register(rows, [p], []) if lk.payment_refs] == []
    # The same rows with the payment's words do fit, the gap kept as cash-out.
    p.payee = "CITY COUNCIL"
    (lk,) = [lk for lk in match_register(rows, [p], []) if lk.payment_refs]
    assert lk.diff_reason == "cash-out" and lk.row_ids == ["r5", "r101"]
