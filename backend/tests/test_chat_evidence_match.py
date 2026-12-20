"""Payment proof Phase 3: linking, register matching, checks and the API.

Pure tests build chat bills, payments and register rows by hand. The
integration tests import a small Android export into a throwaway MongoDB
(skipped when none answers) and call the analysis API. The real-export
checks run only with ``PROOF_EXPORTS_DIR`` pointing at the three real
exports (they never leave this PC).
"""

from __future__ import annotations

import io
import os
import time
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import openpyxl
import pytest
from PIL import Image
from pymongo import AsyncMongoClient

from app.chat_evidence import store as store_module
from app.chat_evidence.analysis import analyse, load_chat
from app.chat_evidence.bill_parser import parse_bill
from app.chat_evidence.ingest import build_batch
from app.chat_evidence.linker import Bill, Msg, Payment, Posting, link_bills
from app.chat_evidence.register_match import Row, match_register
from app.chat_evidence.report import parse_report, report_rows
from app.chat_evidence.rules import run_checks
from app.chat_evidence.store import save_batch
from app.config import Settings
from app.dependencies import current_user
from app.main import create_app

MONGO_URI = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
UTC = timezone.utc

# ------------------------------------------------------------ hand-built objects

_ids = iter(range(1, 10_000))


def _msg(day: str, hhmm: str, body: str, sender: str = "Req") -> Msg:
    h, m = (int(x) for x in hhmm.split(":"))
    d = date.fromisoformat(day)
    ts = datetime(d.year, d.month, d.day, h, m, tzinfo=UTC) - timedelta(hours=3)
    return Msg(id=f"m{next(_ids)}", ts=ts, sender=sender, body=body, day=day, local_time=hhmm)


def _bill(day: str, body: str, *, hhmm: str = "08:00", sender: str = "Req") -> Bill:
    parsed = parse_bill(body)
    assert parsed is not None, body
    m = _msg(day, hhmm, body, sender)
    return Bill(
        id=m.id, msg=m, amount=parsed.amount, unit=parsed.unit, trucks=parsed.trucks,
        phones=parsed.phones, controls=parsed.controls, approved=bool(parsed.approved),
        cash_out=parsed.cash_out, category=parsed.category, amount_rule=parsed.amount_rule,
        arithmetic_note=parsed.arithmetic_note,
    )


def _pay(ref: str, amount: float, day: str, *, trucks=(), bill: Bill | None = None,
         hhmm: str = "09:00", postings: list[Posting] | None = None, payee: str = "PAYEE",
         phone: str | None = None) -> Payment:
    p = Payment(
        ref=ref, amount=amount, fee=0.0, commission=0.0, payee=payee, phone=phone, acct="",
        control_no=None, channel="SELCOM",
        postings=postings or [Posting(_msg(day, hhmm, f"{ref} Accepted", "Cashier"), list(trucks))],
    )
    if bill is not None:
        p.bill, p.link = bill, "auto"
        bill.pays.append(p)
    return p


def _row(serial: int, day: str, desc: str, amount: float, truck: str = "") -> Row:
    return Row(id=f"r{serial}-{day}", day=day, description=desc, truck=truck, amount=amount,
               serial=serial)


CARBON = [f"T10{i} BBB" for i in range(1, 9)]
COUNCIL = [f"T10{i} BBB" if i < 10 else f"T1{i} BBB" for i in range(1, 12)]
GROUP_BILL = (
    "CARBON PERMIT @273,240\n" + "\n".join(CARBON)
    + "\n\nCOUNCIL @52,800\n" + "\n".join(COUNCIL)
    + "\n\nTotal 2,766,720\n0781000001\nAdd Cash Out\nBOSS AHMED APPROVED"
)
GENERATOR_BILL = (
    "DSM YARD\nSERVICE GENERATOR\nOil filter 40k\nDiesel filter 40k\nAircleaner 85k\n"
    "Ufundi malipo 70k\nVifaa vya usafi 100k\n\nTotal 335,000\nAdd cash out.\n0694000001\n"
    "Bs ahmed approved."
)
DAY = "2026-12-15"


def _group_rows(day: str = DAY, start: int = 2) -> list[Row]:
    rows = [_row(start + i, day, "CARBON PERMIT", 273_240, t) for i, t in enumerate(CARBON)]
    rows += [_row(start + 8 + i, day, "COUNCIL", 52_800, t) for i, t in enumerate(COUNCIL)]
    return rows


def _generator_rows(day: str = DAY, start: int = 21) -> list[Row]:
    lines = [("OIL FILTER", 40_000), ("DIESEL FILTER", 40_000), ("AIRCLEANER", 85_000),
             ("FUNDI", 70_000), ("VIFAA VYA USAFI", 100_000)]
    return [_row(start + i, day, d, a) for i, (d, a) in enumerate(lines)]


# ------------------------------------------------------------ Stage B rules


def test_group_of_two_units_paid_with_cash_out():
    bill = _bill(DAY, GROUP_BILL)
    assert bill.amount == 2_766_720 and bill.units == {273_240, 52_800}
    pay = _pay("G1", 2_776_195, DAY, bill=bill)
    links = match_register(_group_rows(), [pay], [bill])
    assert len(links) == 1
    link = links[0]
    assert link.kind == "group" and len(link.row_ids) == 19
    assert link.diff_reason == "cash-out" and link.difference == 9_475


def test_each_day_keeps_its_own_row_when_a_truck_is_paid_twice():
    b13 = _bill("2026-11-13", "T217 ELV\nMILEAGE MBALA CONGO\n300,000")
    b14 = _bill("2026-11-14", "T217 ELV\nMILEAGE MBALA CONGO\n300,000")
    p13 = _pay("P13", 300_000, "2026-11-13", trucks=["T217ELV"], bill=b13)
    p14 = _pay("P14", 300_000, "2026-11-14", trucks=["T217ELV"], bill=b14)
    row = _row(26, "2026-11-14", "MILEAGE MBALA CONGO", 300_000, "T217 ELV")
    (link,) = match_register([row], [p13, p14], [b13, b14])
    assert link.kind == "exact" and link.payment_refs == ["P14"]


def test_truck_typed_one_letter_off_only_when_the_typo_is_no_real_truck():
    bill = _bill(DAY, "T569 EQF\nIDRISA\nMILEAGE MBALA TO CONGO\n300,000")
    pay = _pay("P1", 300_000, DAY, trucks=["T569EQF"], bill=bill)
    typo = _row(150, DAY, "MILEAGE MBALA CONGO", 300_000, "T59 EQF")
    (link,) = match_register([typo], [pay], [bill])
    assert link.kind == "strong" and "truck typed T59 EQF" in link.why

    # T699 DXY is a real truck with its own (unpaid) bill: never "near" T690 DXY.
    other = _bill(DAY, "T699 DXY\nJUMA\nMILEAGE TUNDUMA TO CONGO\n300,000", hhmm="08:30")
    bill2 = _bill(DAY, "T690 DXY\nALLY\nMILEAGE TUNDUMA TO CONGO\n300,000", hhmm="08:40")
    pay2 = _pay("P2", 300_000, DAY, trucks=["T690DXY"], bill=bill2)
    row = _row(175, DAY, "MILEAGE TUNDUMA CONGO", 300_000, "T699 DXY")
    links = match_register([row], [pay2], [other, bill2])
    assert [lk.kind for lk in links] == ["waiting"]


def test_consecutive_lines_must_add_up_to_the_bill():
    bill = _bill(DAY, GENERATOR_BILL)
    pay = _pay("G2", 342_000, DAY, bill=bill)
    (link,) = match_register(_generator_rows(), [pay], [bill])
    assert link.kind == "group" and len(link.row_ids) == 5
    assert "lines in a row" in link.why and link.diff_reason == "cash-out"

    # Lines that only reach the payment through the cash-out slack, not the
    # bill itself, are left to the desk (a 700k mileage is not 4 mixed lines).
    mileage = _bill(DAY, "T254 EQE\nMALAKI\nFINAL MILEAGE\n700,000\nBS AHMED APPROVED")
    pay2 = _pay("M1", 700_000, DAY, bill=mileage)
    rows = [_row(9, DAY, "FUNDI MAGANGA TRANSPORT", 25_000), _row(10, DAY, "ACCIDENT", 70_000),
            _row(11, DAY, "MILEAGE MBALA CONGO", 300_000), _row(12, DAY, "MILEAGE MBALA CONGO", 300_000)]
    assert match_register(rows, [pay2], [mileage]) == []


def test_amount_alone_links_only_on_the_same_day():
    row = _row(209, "2026-11-14", "CLAMP", 22_000)
    other_day = _pay("C13", 22_000, "2026-11-13")
    assert match_register([row], [other_day], []) == []
    same_day = _pay("C14", 22_000, "2026-11-14")
    (link,) = match_register([row], [same_day], [])
    assert link.kind == "weak" and link.payment_refs == ["C14"]


def test_part_of_a_bill_is_linked_and_its_gap_raised():
    body = ("COUNCIL CHARGES @54,400\nT454 EAG\nT107 DVL\nT126 EFP\nT606 DNY\n"
            "TOTAL=217,600\n\nPARKING PETRODA @13,600\nT117 DVL\nT880 EQC\nTOTAL=27,200\n\n"
            "Pls pay Jamil TSH 244,800 + cash out")
    bill = _bill(DAY, body)
    pay = _pay("PB", 252_000, DAY, bill=bill)
    rows = [_row(72 + i, DAY, "COUNCIL CHARGES", 54_400, t)
            for i, t in enumerate(["T454 EAG", "T107 DVL", "T126 EFP", "T606 DNY"])]
    (link,) = match_register(rows, [pay], [bill])
    assert link.kind == "group" and "part of bill" in link.why and link.diff_reason is None
    end = datetime(2026, 12, 16, tzinfo=UTC)
    checks = run_checks(day_from=DAY, day_to=DAY, msgs=[], bills=[bill], payments=[pay],
                        rows=rows, row_links=[link], end=end)
    assert any(c.type == "row_amount_differs" and c.severity == "high" for c in checks)


# ------------------------------------------------------------ checks


def _checks(rows, payments, bills):
    links = match_register(rows, payments, bills)
    end = datetime(2026, 12, 16, tzinfo=UTC)
    return run_checks(day_from=DAY, day_to=DAY, msgs=[], bills=bills, payments=payments,
                      rows=rows, row_links=links, end=end)


def test_one_confirmation_posted_for_two_trucks_is_high():
    first = Posting(_msg(DAY, "08:05", "T733 AAA\n121014SA2J Accepted", "Cashier"), ["T733AAA"])
    again = Posting(_msg(DAY, "08:12", "T372 AAA\n121014SA2J Accepted", "Cashier"), ["T372AAA"])
    pay = _pay("121014SA2J", 300_000, DAY, postings=[first, again])
    found = [c for c in _checks([], [pay], []) if c.type == "same_confirmation_two_bills"]
    assert len(found) == 1 and found[0].severity == "high"
    assert "T733AAA" in found[0].detail and "T372AAA" in found[0].detail


def test_register_checks_are_graded_and_grouped():
    rows = [_row(1, DAY, "TIGO CHARGES", 39_975)]
    rows += [_row(10 + i, DAY, "PARKING", 20_000, f"T{500 + i} AAA") for i in range(20)]
    rows.append(_row(40, DAY, "BALANCE FINAL MILEAGE", 600_000, "T633 EQD"))
    small = _pay("S1", 32_000, DAY)
    checks = _checks(rows, [small], [])
    by_type = {}
    for c in checks:
        by_type.setdefault(c.type, []).append(c)
    rows_checks = by_type["row_no_payment"]
    charges = [c for c in rows_checks if "charges line" in c.detail]
    assert len(charges) == 1 and charges[0].severity == "review"
    parking = [c for c in rows_checks if c.detail.startswith("PARKING: 20 lines")]
    assert len(parking) == 1 and parking[0].amount == 400_000 and len(parking[0].row_ids) == 20
    assert [c.severity for c in rows_checks if "FINAL MILEAGE" in c.detail] == ["high"]
    assert [c.severity for c in by_type["payment_no_bill"]] == ["medium"]  # < 300k


def test_paid_per_unit_is_review_not_high():
    bill = _bill(DAY, "PARKING 7K EACH\n255652490995\nMAYASA MHANDO\nBS AHMED APPROVED")
    pay = _pay("PK", 252_000, DAY, bill=bill)
    bill.status = ""
    differs = [c for c in _checks([], [pay], [bill]) if c.type == "amount_differs"]
    assert [c.severity for c in differs] == ["review"]
    assert "36 × 7,000" in differs[0].detail


def test_bill_totals_written_in_thousands_and_cash_out_typos():
    b = parse_bill("Overall 2pcs\n-120k\nGamba 2pcs\n-215k\nTotal-1,091k\nADD CASH IUT FEES\n"
                   "0718 600985\nBS AHMED APPROVED")
    assert b is not None and b.amount == 1_091_000 and b.amount_rule == "total"
    assert b.cash_out is True


# ------------------------------------------------------------ MongoDB + API

SELCOM = (
    "{ref} Accepted. You have sent TZS {amt}.00 to {name} - Halo Pesa ({phone}) "
    "on 2026-12-15 {t}:00. Charge is FREE. Transaction {n} of 150. Help 0800 714 888"
)


def _android_line(hhmm: str, sender: str, body: str) -> list[str]:
    h, m = (int(x) for x in hhmm.split(":"))
    ampm = "AM" if h < 12 else "PM"
    h12 = h if 1 <= h <= 12 else (12 if h == 0 else h - 12)
    head, *rest = body.split("\n")
    return [f"12/15/26, {h12}:{m:02d} {ampm} - {sender}: {head}", *rest]


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (40, 40, 40)).save(buf, format="JPEG")
    return buf.getvalue()


def _chat_zip() -> bytes:
    p1 = SELCOM.format(ref="1215R0001", amt="300,000", name="JUMA ALI", phone="255712000101",
                       t="08:04", n=1)
    lines: list[str] = []
    for hhmm, sender, body in [
        ("08:00", "Req1", "T733 AAA\nJUMA ALI\n0712000101\nMILEAGE DAR TO CONGO\n300,000\nBS AHMED APPROVED"),
        ("08:05", "Cashier", "T733 AAA\n" + p1),
        ("08:10", "Req1", "T372 AAA\nALLY JUMA\n0712000102\nMILEAGE DAR TO CONGO\n300,000\nBS AHMED APPROVED"),
        ("08:12", "Cashier", "T372 AAA\n" + p1),
        ("09:00", "Req2", GROUP_BILL),
        ("09:30", "Cashier", SELCOM.format(ref="1215R0002", amt="2,776,195",
                                           name="TAHMEED TANZANIA LTD", phone="255781000001",
                                           t="09:29", n=2)),
        ("10:00", "Req3", GENERATOR_BILL),
        ("10:20", "Cashier", SELCOM.format(ref="1215R0003", amt="342,000", name="AMINA ALI",
                                           phone="255694000001", t="10:19", n=3)),
        ("10:25", "Req3", "IMG-20261215-WA0001.jpg (file attached)\nreceipt"),
        ("11:00", "Cashier", SELCOM.format(ref="1215R0004", amt="50,000", name="PETER PAUL",
                                           phone="255655000001", t="10:59", n=4)),
    ]:
        lines += _android_line(hhmm, sender, body)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("WhatsApp Chat with Petty Cash.txt", "\n".join(lines) + "\n")
        z.writestr("IMG-20261215-WA0001.jpg", _jpeg())
    return buf.getvalue()


REGISTER = (
    [("T733 AAA", "MILEAGE DAR CONGO", 300_000)]
    + [(t, "CARBON PERMIT", 273_240) for t in CARBON]
    + [(t, "COUNCIL", 52_800) for t in COUNCIL]
    + [("", "OIL FILTER", 40_000), ("", "DIESEL FILTER", 40_000), ("", "AIRCLEANER", 85_000),
       ("", "FUNDI", 70_000), ("", "VIFAA VYA USAFI", 100_000)]
    + [("T999 ZZZ", "FINAL MILEAGE", 700_000), ("", "TIGO CHARGES", 39_975)]
)


@pytest.fixture
async def mongo_db():
    client = AsyncMongoClient(MONGO_URI, serverSelectionTimeoutMS=800)
    try:
        await client.admin.command("ping")
    except Exception:
        await client.close()
        pytest.skip("no MongoDB on MONGODB_URI")
    name = f"tahmeed_test_proof_{uuid.uuid4().hex[:10]}"
    assert name != "tahmeed_expense"
    store_module._indexes_ready = False
    try:
        yield client[name]
    finally:
        await client.drop_database(name)
        await client.close()
        store_module._indexes_ready = False


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        mongodb_uri=MONGO_URI,
        jwt_secret="a-test-secret-that-is-definitely-32-characters",
        attachments_directory=str(tmp_path / "attachments"),
    )


ACTOR = {"_id": "u1", "username": "acc1", "full_name": "Accountant One", "role": "accountant"}


async def _load(settings, db) -> list:
    batch = build_batch([("WhatsApp Chat with Petty Cash.zip", _chat_zip())],
                        range_from=DAY, range_to=DAY, lookback_hours=0)
    try:
        await save_batch(settings, db, batch, actor=ACTOR)
    finally:
        batch.close()
    docs = [
        {"date": datetime(2026, 12, 15), "day_order": i + 1, "truck_number": truck,
         "description": desc, "amount": -amount, "currency": "TZS", "payee": ""}
        for i, (truck, desc, amount) in enumerate(REGISTER)
    ]
    docs.append({"date": datetime(2026, 12, 15), "day_order": 99, "truck_number": "",
                 "description": "FLOAT", "amount": 5_000_000.0, "currency": "TZS"})
    result = await db.transactions.insert_many(docs)
    return result.inserted_ids


def _check_day(result: dict) -> None:
    rows = {r["serial"]: r for r in result["rows"]}
    assert len(rows) == len(REGISTER)  # money in is not a payment row
    assert rows[1]["status"] == "exact" and rows[1]["payment_refs"] == ["1215R0001"]
    assert {rows[s]["status"] for s in range(2, 21)} == {"group"}
    assert {rows[s]["status"] for s in range(21, 26)} == {"group"}
    assert rows[26]["status"] == "none" and rows[27]["status"] == "none"
    t = result["totals"]
    assert t["chat_paid"] == 3_468_195 and t["confirmations"] == 4
    assert t["register_total"] == 4_141_695
    assert t["payments_not_linked"] == 1 and t["payments_not_linked_amount"] == 50_000
    assert t["cash_out"] == 9_475 + 7_000
    types = {(c["type"], c["severity"]) for c in result["checks"]}
    assert ("same_confirmation_two_bills", "high") in types
    assert ("row_no_payment", "high") in types  # T999 ZZZ 700,000
    assert ("row_no_payment", "review") in types  # TIGO CHARGES


async def test_analysis_of_a_day(mongo_db, tmp_path):
    await _load(_settings(tmp_path), mongo_db)
    started = time.perf_counter()
    result = await analyse(mongo_db, range_from=DAY, range_to=DAY)
    assert time.perf_counter() - started < 2
    _check_day(result)


async def test_bills_from_an_older_parser_are_read_again(mongo_db, tmp_path):
    await _load(_settings(tmp_path), mongo_db)
    await mongo_db.chat_bills.update_many({}, {"$set": {"amount": 1.0, "parser_version": 0}})
    result = await analyse(mongo_db, range_from=DAY, range_to=DAY)
    _check_day(result)
    assert await mongo_db.chat_bills.count_documents({"parser_version": 0}) == 0


async def _upload(client: httpx.AsyncClient, name: str, data: bytes) -> str:
    r = await client.post("/v1/receipts/uploads", json={"filename": name, "size": len(data)})
    assert r.status_code == 201, r.text
    info = r.json()
    size = info["chunk_size"]
    for i in range(info["chunk_count"]):
        r = await client.put(f"/v1/receipts/uploads/{info['upload_id']}/chunks/{i}",
                             content=data[i * size:(i + 1) * size])
        assert r.status_code == 200, r.text
    return info["upload_id"]


def _report_xlsx(day: str = "15/12/2026") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "15-12-2026"
    ws.append(["MATUMIZI YA 15-12-2026"])
    ws.append(["S/NO", "DATE", "", "DESCRIPTION", "TRUCK NO.", "", "", "", "", "MEMO", "NOTES",
               "TZS", "USD", "RECEIPT", "OWNERSHIP", "APR BY"])
    for i, (truck, desc, amount) in enumerate(REGISTER, start=1):
        ws.append([i, day, "", desc, truck, "", "", "", "", "", "", -amount, None, "", "", "SAID"])
    ws.append(["", "", "", "TOTAL", "", "", "", "", "", "", "",
               -sum(a for _, _, a in REGISTER)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_report_reader_matches_the_register_layout():
    parsed = parse_report(_report_xlsx(), "MATUMIZI YA 15-12-2026.xlsx")
    assert len(parsed.rows) == len(REGISTER) and parsed.skipped == 1
    rows = report_rows({"_id": "r", "rows": parsed.rows}, date(2026, 12, 15), date(2026, 12, 15))
    assert rows[0].truck == "T733 AAA" and rows[0].amount == 300_000 and rows[0].serial == 1


async def test_api_analysis_report_context_and_files(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    tx_ids = await _load(settings, mongo_db)
    app = create_app(settings=settings, database=SimpleNamespace(db=mongo_db))
    app.state.settings = settings
    app.state.database = SimpleNamespace(db=mongo_db)
    app.dependency_overrides[current_user] = lambda: ACTOR
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.get("/v1/proof/analysis", params={"from": DAY, "to": DAY})
        assert r.status_code == 200, r.text
        register = r.json()
        _check_day(register)

        r = await client.get("/v1/proof/analysis", params={"from": "2026-12-01", "to": DAY})
        assert r.status_code == 422 and r.json()["error"]["code"] == "range_too_long"

        # The same day from a report file gives the same answer.
        upload = await _upload(client, "MATUMIZI YA 15-12-2026.xlsx", _report_xlsx())
        r = await client.post("/v1/proof/reports",
                              json={"upload_id": upload, "range_from": DAY, "range_to": DAY})
        assert r.status_code == 201, r.text
        report = r.json()
        assert report["summary"]["payments_in_range"] == len(REGISTER)
        assert "rows" not in report
        r = await client.get("/v1/proof/analysis",
                             params={"from": DAY, "to": DAY, "report_id": report["_id"]})
        assert r.status_code == 200, r.text
        from_report = r.json()
        assert from_report["register_source"] == "report"
        assert from_report["totals"]["coverage"] == register["totals"]["coverage"]
        _check_day(from_report)
        r = await client.get("/v1/proof/reports", params={"from": DAY, "to": DAY})
        assert [x["_id"] for x in r.json()["items"]] == [report["_id"]]

        other = await _upload(client, "old.xlsx", _report_xlsx("01/12/2026"))
        r = await client.post("/v1/proof/reports",
                              json={"upload_id": other, "range_from": DAY, "range_to": DAY})
        assert r.status_code == 422 and r.json()["error"]["code"] == "report_out_of_range"

        # One register row's proof: its payment, bill and message.
        r = await client.get(f"/v1/proof/transactions/{tx_ids[0]}")
        assert r.status_code == 200, r.text
        proof = r.json()
        assert proof["row"]["status"] == "exact"
        assert proof["register"]["description"] == "MILEAGE DAR CONGO"
        assert proof["register"]["amount"] == -300_000
        assert [p["ref"] for p in proof["payments"]] == ["1215R0001"]
        assert proof["bill"]["trucks"] == ["T733AAA"]
        assert any(c["type"] == "same_confirmation_two_bills" for c in proof["checks"])

        # Context around the payment message, then the whole day.
        mid = proof["payments"][0]["message_ids"][0]
        r = await client.get(f"/v1/proof/messages/{mid}/context", params={"around": 1})
        assert r.status_code == 200, r.text
        msgs = r.json()["messages"]
        assert [m["time"] for m in msgs] == ["08:00", "08:05", "08:10"]
        assert msgs[1]["payments"][0]["ref"] == "1215R0001"
        assert msgs[0]["bill"]["amount"] == 300_000
        r = await client.get(f"/v1/proof/messages/{mid}/context", params={"whole_day": True})
        day_msgs = r.json()["messages"]
        assert len(day_msgs) == 10
        photo = next(m for m in day_msgs if m["files"])
        sha = photo["files"][0]["sha256"]

        r = await client.get(f"/v1/proof/files/{sha}")
        assert r.status_code == 200 and r.json()["on_disk"] is True

        # The proof desk is the accountant's (D13): a cashier is refused.
        app.dependency_overrides[current_user] = lambda: {**ACTOR, "role": "cashier"}
        assert (await client.get("/v1/proof/analysis",
                                 params={"from": DAY, "to": DAY})).status_code == 403
        app.dependency_overrides[current_user] = lambda: ACTOR
        r = await client.get(f"/v1/proof/files/{sha}/content")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert r.headers["content-disposition"].startswith("inline")
        assert r.content == _jpeg()

        assert (await client.get("/v1/proof/files/nope/content")).status_code == 404
        assert (await client.get("/v1/proof/messages/nope/context")).status_code == 404


# ------------------------------------------------------------ real exports (this PC only)

REAL = os.environ.get("PROOF_EXPORTS_DIR")
REAL_FILES = ("WhatsApp Chat with Petty Cash.zip", "Petty Cash (1).zip", "Petty Cash.zip")


@pytest.mark.skipif(not REAL, reason="set PROOF_EXPORTS_DIR to run against the real exports")
async def test_real_reply_quotes_agree_with_automatic_links(mongo_db, tmp_path):
    """15–16 Dec: every bill a reply quotes is the one found without quotes."""
    uploads = [(n, (Path(REAL) / n).read_bytes()) for n in REAL_FILES if (Path(REAL) / n).exists()]
    assert uploads, "no exports in PROOF_EXPORTS_DIR"
    settings = _settings(tmp_path)
    for a, b in (("2026-12-11", "2026-12-14"), ("2026-12-15", "2026-12-16")):
        batch = build_batch(uploads, range_from=a, range_to=b, lookback_hours=0)
        try:
            await save_batch(settings, mongo_db, batch, actor=ACTOR)
        finally:
            batch.close()
    start, end = date(2026, 12, 15), date(2026, 12, 16)

    def key(p: Payment) -> str | None:
        # The same bill posted twice (13:05 and 13:06) is one request.
        return " ".join(p.bill.text.split()).lower() if p.bill else None

    _, bills, pays = await load_chat(mongo_db, start, end)
    link_bills(pays, bills, use_quotes=True)
    quoted = {p.ref: key(p) for p in pays if p.link == "reply-quote"
              and start.isoformat() <= p.first.msg.day <= end.isoformat()}
    _, bills, pays = await load_chat(mongo_db, start, end)
    link_bills(pays, bills, use_quotes=False)
    plain = {p.ref: key(p) for p in pays}
    assert len(quoted) >= 50
    assert [ref for ref, k in quoted.items() if plain.get(ref) != k] == []

    started = time.perf_counter()
    await analyse(mongo_db, range_from="2026-12-15", range_to="2026-12-15", use_register=False)
    assert time.perf_counter() - started < 2


def _report_with_undated_line() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["S/NO", "DATE", "", "DESCRIPTION", "TRUCK NO.", "", "", "", "", "MEMO", "NOTES",
               "TZS", "USD", "RECEIPT", "OWNERSHIP", "APR BY"])
    ws.append(["", "", "", "NO DATE YET", "T1 AAA", "", "", "", "", "", "", -1_000, None, "", "", ""])
    ws.append([1, "16/12/2026", "", "BOSS SALIM-SHEMSA", "", "", "", "", "", "", "REFUND TO MY FLOAT",
               -3_550_000, None, "", "", "SALIM"])
    # no S/N, no date, a Kenyan plate: the line above's day
    ws.append(["", None, "", "HUB BEARING", "KDQ 941D", "", "", "", "", "", "REFUND TO MY FLOAT",
               "(260,000.00)", None, "RECEIPT", "", "AHMED"])
    ws.append([2, "16/12/2026", "", "", "T2 BBB", "", "", "", "", "", "", -5_000, None, "", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_report_line_without_a_date_takes_the_date_above():
    parsed = parse_report(_report_with_undated_line(), "MATUMIZI YA 17-12-2026.xlsx")
    hub = next(r for r in parsed.rows if r["description"] == "HUB BEARING")
    assert hub["day"] == "2026-12-16" and hub["truck"] == "KDQ 941D" and hub["tzs"] == -260_000
    assert hub["dated_above"] and parsed.no_date == 1
    assert parsed.dropped_no_date == 1  # nothing above the first line to take a date from
    assert len(parsed.rows) == 2
    # the lines to fix or skip, with their Excel row and the date from above
    probs = [(p["excel_row"], p["reason"], p["description"], p["day"]) for p in parsed.problems]
    assert probs == [(2, "missing_date", "NO DATE YET", None),
                     (4, "missing_date", "HUB BEARING", "2026-12-16"),
                     (5, "empty_description", "", "2026-12-16")]


def test_report_fixes_skip_or_keep_problem_lines():
    from app.chat_evidence.report import apply_fixes

    parsed = apply_fixes(parse_report(_report_with_undated_line(), "r.xlsx"), [
        {"line": 3, "skip": True},                                   # HUB BEARING out
        {"line": 4, "description": "parking"},                      # no description: kept, named
        {"line": 1, "day": "2026-12-15"},                           # no date, nothing above: dated by hand
    ])
    got = {r["description"]: r["day"] for r in parsed.rows}
    assert got == {"NO DATE YET": "2026-12-15", "BOSS SALIM-SHEMSA": "2026-12-16", "PARKING": "2026-12-16"}


async def test_a_report_kept_by_the_old_reader_is_read_again(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    await _load(settings, mongo_db)
    app = create_app(settings=settings, database=SimpleNamespace(db=mongo_db))
    app.state.settings = settings
    app.state.database = SimpleNamespace(db=mongo_db)
    app.dependency_overrides[current_user] = lambda: ACTOR
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        upload = await _upload(client, "MATUMIZI YA 17-12-2026.xlsx", _report_with_undated_line())
        r = await client.post("/v1/proof/reports",
                              json={"upload_id": upload, "range_from": "2026-12-16", "range_to": "2026-12-16"})
        assert r.status_code == 201, r.text
        rid = r.json()["_id"]
        # as the old reader kept it: the undated line dropped
        doc = await mongo_db.proof_reports.find_one({"_id": rid})
        await mongo_db.proof_reports.update_one(
            {"_id": rid}, {"$set": {"rows": [x for x in doc["rows"] if not x.get("dated_above")]},
                           "$unset": {"reader": ""}})
        r = await client.get("/v1/proof/analysis",
                             params={"from": "2026-12-16", "to": "2026-12-16", "report_id": rid})
        assert r.status_code == 200, r.text
        assert "HUB BEARING" in [x["description"] for x in r.json()["rows"]]
        again = await mongo_db.proof_reports.find_one({"_id": rid})
        assert again["reader"] >= 2 and len(again["rows"]) == 2

        # preview: the problem lines, nothing kept
        n = await mongo_db.proof_reports.count_documents({})
        r = await client.post("/v1/proof/reports/preview",
                              json={"upload_id": await _upload(client, "r.xlsx", _report_with_undated_line()),
                                    "range_from": "2026-12-16", "range_to": "2026-12-16"})
        assert r.status_code == 200, r.text
        assert [p["reason"] for p in r.json()["problems"]] == ["missing_date", "missing_date", "empty_description"]
        assert await mongo_db.proof_reports.count_documents({}) == n
        # kept with the desk's choices; a re-read applies them again
        upload = await _upload(client, "r2.xlsx", _report_with_undated_line())
        r = await client.post("/v1/proof/reports", json={
            "upload_id": upload, "range_from": "2026-12-16", "range_to": "2026-12-16",
            "fixes": [{"line": 3, "skip": True}, {"line": 4, "description": "parking"}]})
        assert r.status_code == 201, r.text
        kept = await mongo_db.proof_reports.find_one({"_id": r.json()["_id"]})
        assert [x["description"] for x in kept["rows"]] == ["BOSS SALIM-SHEMSA", "PARKING"]
        await mongo_db.proof_reports.update_one({"_id": kept["_id"]}, {"$unset": {"reader": ""}})
        r = await client.get("/v1/proof/analysis",
                             params={"from": "2026-12-16", "to": "2026-12-16", "report_id": kept["_id"]})
        assert sorted(x["description"] for x in r.json()["rows"]) == ["BOSS SALIM-SHEMSA", "PARKING"]
