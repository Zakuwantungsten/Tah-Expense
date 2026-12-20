"""Payment, bill and chat parsers for payment proof (anonymised samples).

Every sample keeps the exact layout of a real confirmation from the Petty
Cash group; names, phone numbers and references are made up.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.chat_evidence.bill_parser import parse_bill
from app.chat_evidence.parse_chat import (
    assign_keys,
    filter_range,
    merge_exports,
    parse_android,
    parse_web_md,
)
from app.chat_evidence.payment_parsers import (
    extract_payments,
    is_failure_notice,
    looks_unparsed,
    missed_confirmations,
)

SELCOM_SENT = (
    "1022X071W Accepted. You have sent TZS 70,000.00 to ASHA JUMA - Halo Pesa (255620000001) "
    "on 2026-10-22 19:01:25. Charge is FREE. Transaction 112 of 150-Hello Mwezi. "
    "Updated Help 0800 714 888 / 0800 784 888"
)
SELCOM_TIPS = (
    "1023X29N0 Confirmed. You have sent TZS 255,000.00 to OMARI SAIDI - Airtel Money "
    "(255780000002) on 2026-10-23 10:01:54. TIPS reference BW261023.1001.AB1234. "
    "Help 0800 714 888/ 0800 784 888"
)
SELCOM_PAID = (
    "1110ZSN4H Confirmed. You have paid TZS 500,000.00 to LUKU - DEMO COACH LIMITED "
    "(24830000001) on 2026-11-10 09:01:52. Total charges TZS 2,082.00 (Fee 1,604, VAT 318, "
    "Ex Duty 160). Up. Help 0800 714 888 / 0800 784 888"
)
WALLET = (
    "Zoezi la kuweka fedha kwa PETRO MOSI, 255650000003 limefanikiwa. Kiasi Tsh 300,000. "
    "Mrejaa Tsh 804.  Kumbukumbu No: 26604025550001. 22/10/26 19:05."
)
WALLET_CUT = (
    "Zoezi la kuweka fedha kwa PETRO MOSI, 255650000003 limefanikiwa. Kiasi Tsh 300,000. "
    "Mrejaa Tsh 804. umbukumbu No: 26604225430002. 03/11/26 12:08."
)
MIXX_FULL = (
    "Umetuma kikamilifu TSh 304,000 kwenda kwa Airtel JUMA ALLY-255680000004. Jumla ya makato "
    "TSh 2,070, VAT TSh 316.  Namba ya muamala: 26618275820003. Risiti: 504-PP261102.2200.XX0001."
    " 02/11/26 22:00. PIN na OTP ni Siri yako! MIXX huwasiliana kwa namba 100 tu"
)
MIXX_RECEIVER = (
    "Umetuma TSh 500,000 kwenda kwa mpokeaji wa Vodacom HASSANI MUSA - 255740000005. "
    "Ada TSh 2,880. VAT TSh 439.  Muamala: 26106522180004. 02/11/26 22:03."
)
AGENT = (
    "Umetuma TSh 300,000 kwenda 786000006 JUMA OMARI, . Kamisheni kabla ya kodi ni 804.0. "
    "Maumala: CI261022.1729.AA0005"
)
MIXX_KUMBUKUMBU = (
    "Umetuma TSh 30,000 kwenda kwa 255710000007 - ALLY HAMISI. Jumla ya Makato TSh 400. "
    "(Ada TSh 0, Tozo TSh 0), VAT TSh 61. Kumbukumbu no.: 26507470640006. 11/11/26 17:23."
)
MIXX_TID = (
    "Umetuma TSh 300,000 kwenda 680000008,RASHIDI ALLY.Ada Tsh (Ada 1450 + kodi 0.0)TSh. TSh. "
    "TID: PP261208.0945.AB0007"
)
MIXX_UMELIPA = (
    "Umelipa TSh 300000.00 kwa 0760000009 SUBIRA HAMISI. Makato TSh 2070.00 (Ada TSh 2070.00 "
    "+ Tozo TSh 0.00).  TSh. TID: PP261208.0940.AB0008"
)
GEPG = (
    "GEPG Payment\nCust Control# 991680550001\n\nTanzania National Road Agency\n"
    "Payer DEMO COACH LIMITED\nControl# 991680550001\nAmt TZS 44,403\n"
    "Receipt# 926299490000009\nBankRef# GWX100000000001\n\nTOTAL TZS 44,403\n#RunsOnSelcom"
)
MIXX_BILL = (
    "Malipo yamekamilika, Kiasi TSh 1,592,200 kwenda GOVERNMENT CHEMIST LABORATORY AUTHORITY. "
    "Namba ya malipo: 994380740010. Jina: DEMO COACH LIMITED, . Ada: 7,000. VAT TSh 1,068. "
    "Muamala: 26119565660010. 06/11/26 16:18."
)


@pytest.mark.parametrize(
    ("text", "channel", "ref", "amount", "fee", "commission", "phone"),
    [
        (SELCOM_SENT, "SELCOM", "1022X071W", 70_000, 0, 0, "620000001"),
        (SELCOM_TIPS, "SELCOM", "1023X29N0", 255_000, 0, 0, "780000002"),
        (SELCOM_PAID, "SELCOM-BILL", "1110ZSN4H", 500_000, 2_082, 0, None),
        (WALLET, "SELCOM-WALLET", "26604025550001", 300_000, 0, 804, "650000003"),
        (WALLET_CUT, "SELCOM-WALLET", "26604225430002", 300_000, 0, 804, "650000003"),
        (MIXX_FULL, "MIXX", "26618275820003", 304_000, 2_070, 0, "680000004"),
        (MIXX_RECEIVER, "MIXX", "26106522180004", 500_000, 2_880, 0, "740000005"),
        (AGENT, "AGENT", "CI261022.1729.AA0005", 300_000, 0, 804, "786000006"),
        (MIXX_KUMBUKUMBU, "MIXX", "26507470640006", 30_000, 400, 0, "710000007"),
        (MIXX_TID, "MIXX", "PP261208.0945.AB0007", 300_000, 1_450, 0, "680000008"),
        (MIXX_UMELIPA, "MIXX", "PP261208.0940.AB0008", 300_000, 2_070, 0, "760000009"),
        (GEPG, "GEPG-BILL", "926299490000009", 44_403, 0, 0, None),
        (MIXX_BILL, "MIXX-BILL", "26119565660010", 1_592_200, 7_000, 0, None),
    ],
)
def test_every_payment_format(text, channel, ref, amount, fee, commission, phone):
    [p] = extract_payments(text)
    assert (p.channel, p.ref, p.amount, p.fee, p.commission, p.phone) == (
        channel,
        ref,
        amount,
        fee,
        commission,
        phone,
    )
    assert not p.ref_missing
    assert missed_confirmations(text, [p]) == 0


def test_selcom_details():
    [p] = extract_payments(SELCOM_SENT)
    assert p.payee == "ASHA JUMA"
    assert p.network == "Halo Pesa"
    assert p.txn_time == datetime(2026, 10, 22, 19, 1, 25)
    assert (p.selcom_seq, p.selcom_seq_of) == (112, 150)
    [t] = extract_payments(SELCOM_TIPS)
    assert t.tips_ref == "BW261023.1001.AB1234"


def test_control_numbers_and_gepg_payee():
    [g] = extract_payments(GEPG)
    assert g.control_no == "991680550001"
    assert g.payee == "Tanzania National Road Agency"
    [b] = extract_payments(MIXX_BILL)
    assert b.control_no == "994380740010"
    assert b.payee == "GOVERNMENT CHEMIST LABORATORY AUTHORITY"


def test_hand_cut_text_is_flagged():
    [p] = extract_payments(WALLET_CUT)
    assert p.text_trimmed
    [q] = extract_payments(WALLET)
    assert not q.text_trimmed


def test_wallet_without_reference_gets_stable_noref_key():
    text = (
        "Zoezi la kuweka fedha kwa PETRO MOSI, 255650000003 limefanikiwa. Kiasi Tsh 136,000. "
        "Mrejaa Tsh 441. "
    )
    [p] = extract_payments(text)
    assert p.ref_missing and p.ref.startswith("NOREF-")
    assert extract_payments(text)[0].ref == p.ref


def test_several_confirmations_pasted_in_one_message():
    second = SELCOM_TIPS.replace("1023X29N0", "1023X29SE").replace("255,000.00", "170,000.00")
    body = f"{SELCOM_TIPS}\n\n\n\n{second}\n\n\n\n{WALLET}"
    got = extract_payments(body)
    assert [(p.ref, p.amount) for p in got] == [
        ("1023X29N0", 255_000),
        ("1023X29SE", 170_000),
        ("26604025550001", 300_000),
    ]


def test_two_gepg_receipts_in_one_message():
    first = GEPG
    second = GEPG.replace("991680550001", "991680550002").replace(
        "926299490000009", "926299490000010"
    ).replace("44,403", "22,001")
    got = extract_payments(f"{first}\n\n\n{second}")
    assert [(p.ref, p.amount) for p in got] == [
        ("926299490000009", 44_403),
        ("926299490000010", 22_001),
    ]


def test_confirmation_with_amount_cut_out_is_counted_unread():
    cut = (
        "111710UGC3 Confirmed. You have  DEMO TRANS LTD - Airtel Money (255780000010) on "
        "2026-11-17 10:20:44. TIPS reference BW261117.1020.AB0011."
    )
    body = f"{cut}\n\n{SELCOM_SENT}"
    got = extract_payments(body)
    assert [p.ref for p in got] == ["1022X071W"]
    assert missed_confirmations(body, got) == 1


def test_failure_notice_and_unparsed():
    failed = (
        "Muamala umesitishwa. Ndugu mteja, muamala huu umesitishwa. Namba ya mpokeaji haipo."
    )
    assert is_failure_notice(failed)
    assert extract_payments(failed) == []
    odd = "Umetuma pesa lakini ujumbe haujakamilika"
    assert looks_unparsed(odd, extract_payments(odd))


def test_payee_name_with_known_word_is_not_trimmed():
    text = SELCOM_SENT.replace("ASHA JUMA", "DEMO TRANS LTD")
    [p] = extract_payments(text)
    assert not p.text_trimmed


# ---------------------------------------------------------------- bills


def test_bill_each_with_trucks_multiplies():
    body = "E-SEAL\nT101 AAA\nT102 AAB\nT103 AAC\nPLS SEND 85000 EACH\n0712000001"
    bill = parse_bill(body)
    assert bill is not None
    assert bill.unit == 85_000
    assert bill.amount == 255_000
    assert bill.amount_rule == "3 x 85,000"
    assert bill.trucks == ["T101AAA", "T102AAB", "T103AAC"]


def test_bill_total_wins_over_lines():
    body = "T644 EQC\nMILEAGE 120,000\nPARKING 30,000\nTOTAL 150,000\nBoss Ahmed approved"
    bill = parse_bill(body)
    assert bill.amount == 150_000 and bill.amount_rule == "total"
    assert bill.approved
    assert bill.category == "MILEAGE"
    assert bill.arithmetic_note is None


def test_bill_total_that_does_not_add_up_is_noted():
    body = "T644 EQC\nFUEL 100,000\nPARKING 30,000\nRETURN 20,000\nTOTAL 160,000\n0712000001"
    bill = parse_bill(body)
    assert bill.amount == 160_000
    assert "items sum 150,000" in (bill.arithmetic_note or "")


def test_bill_line_sum_with_deduction():
    body = "T905 EQC\n0713000002\nMILEAGE 300,000\nLESS LOAN 50,000"
    bill = parse_bill(body)
    assert bill.amount == 250_000
    assert bill.phones == ["713000002"]


def test_pay_name_tsh_has_priority():
    bill = parse_bill("Pls pay Bilal - Tsh 45,000\nfor 3 tyres 15,000 each T219 ELV")
    assert bill.amount == 45_000


def test_bill_ignores_till_numbers_and_controls():
    body = "GCLA\nControl 994380760703\nLipa namba 7895401\nAmount 1,077,800\nPls pay"
    bill = parse_bill(body)
    assert bill.amount == 1_077_800
    assert bill.controls == ["994380760703"]
    assert bill.category == "GCLA"


def test_plain_chat_is_not_a_bill():
    assert parse_bill("Good morning team, 2 trucks arrived") is None
    assert parse_bill("ok") is None
    assert parse_bill("T101 AAA arrived at border 2025") is None


def test_dash_bullets_are_not_negative():
    body = "T101 AAA\n- parking 10,000\n- council 5,000\n0712000001"
    assert parse_bill(body).amount == 15_000


# ---------------------------------------------------------------- chat


ANDROID = (
    "12/15/26, 8:59 AM - Messages and calls are end-to-end encrypted.\n"
    "12/15/26, 9:15 AM - Ali Ops: T101 AAA\n0712000001\nMILEAGE 120,000\n"
    "12/15/26, 9:20 AM - Cashier: " + SELCOM_SENT + "\n"
    "12/15/26, 9:21 AM - Ali Ops: IMG-20261215-WA0001.jpg (file attached)\nreceipt\n"
    "12/15/26, 9:22 AM - Ali Ops: <Media omitted>\n"
    "12/15/26, 9:23 AM - Ali Ops: fixed <This message was edited>\n"
    "12/15/26, 9:24 AM - Ali Ops: This message was deleted\n"
    "12/16/26, 1:05 PM - Ali Ops: next day\n"
)

WEB = (
    "# Petty Cash\n\n## 15 December 2026\n\n"
    "[9:15] **Ali Ops:** *T101 AAA*\n0712000001\nMILEAGE 120,000\n\n---\n\n"
    "[9:20] **Cashier:** > _Ali Ops: T101 AAA 0712000001_\n" + SELCOM_SENT + "\n\n---\n\n"
    "[9:21] **Ali Ops:** [Image] receipt\n\n---\n\n"
    "[9:40] **Ali Ops:** web only line\n"
)


def test_parse_android():
    msgs = parse_android(ANDROID)
    assert len(msgs) == 7  # the system line is skipped
    assert msgs[0].local_dt == datetime(2026, 12, 15, 9, 15)
    assert msgs[0].body.endswith("MILEAGE 120,000")
    assert msgs[2].files == ["IMG-20261215-WA0001.jpg"] and msgs[2].body == "receipt"
    assert msgs[3].media_omitted
    assert msgs[4].edited and msgs[4].body == "fixed"
    assert msgs[5].deleted
    assert msgs[6].day == "2026-12-16"


def test_parse_web_quotes():
    msgs = parse_web_md(WEB)
    assert len(msgs) == 4
    assert msgs[1].quote == {"sender": "Ali Ops", "body": "T101 AAA 0712000001"}
    assert msgs[1].body.startswith("1022X071W Accepted")
    assert msgs[2].body == "receipt"


def test_parse_web_quote_of_a_file_keeps_its_kind():
    web = (
        "## 15 December 2026\n\n"
        "[15:31] **Innocent Tahmeed:**\n> _Innocent Tahmeed: Document: PARKING_KURASINI_14_DEC.xlsx_\n"
        "PARKING 7K EACH\n\n---\n\n"
        "[15:40] **Suada:**\n> _Innocent Tahmeed: Image: T486 EEQ_\npaid\n"
    )
    msgs = parse_web_md(web)
    assert msgs[0].quote == {"sender": "Innocent Tahmeed", "body": "PARKING_KURASINI_14_DEC.xlsx",
                             "kind": "Document"}
    assert msgs[1].quote == {"sender": "Innocent Tahmeed", "body": "T486 EEQ", "kind": "Image"}


def test_reply_finds_the_file_it_answers():
    from datetime import timedelta

    from app.chat_evidence_api import _quote_target

    t0 = datetime(2026, 12, 15, 12, 0)
    photo = {"_id": "p", "ts": t0, "body": "T486 EEQ\nSHABAN HAMISI SOMBI\n9910852386255\nFine ya TYRE"}
    other = {"_id": "o", "ts": t0 + timedelta(minutes=1), "body": "T908 EQC something else"}
    sheet = {"_id": "s", "ts": t0 + timedelta(minutes=5), "body": "", "files": ["PARKING_14_DEC.xlsx"]}
    bare = {"_id": "b", "ts": t0 + timedelta(minutes=6), "body": "", "files": ["IMG-2.jpg"]}
    text = {"_id": "t", "ts": t0 + timedelta(minutes=7), "body": ""}  # no file: never a bare match
    old = {"_id": "x", "ts": t0 - timedelta(days=11), "body": "T486 EEQ SHABAN HAMISI SOMBI"}
    cands = [old, photo, other, sheet, bare, text]

    def reply(body, at=t0 + timedelta(minutes=10)):
        return {"_id": "r", "ts": at, "quote": {"sender": "Innocent", "body": body}}

    # WhatsApp shortens long quotes: the caption starts with it
    assert _quote_target(reply("T486 EEQ\nSHABAN HAMISI SOMBI\n99108"), cands) is photo
    assert _quote_target(reply("PARKING_14_DEC.xlsx"), cands) is sheet  # quoted by its name
    assert _quote_target(reply("PARKING_14_DEC.xlsx", at=sheet["ts"]), cands) is sheet  # same minute
    assert _quote_target(reply(""), cands) is bare  # no caption: the latest file before
    # a caption-less photo is quoted as "Image": the latest picture before, not a later Excel
    xlsx = {"_id": "e", "ts": t0 + timedelta(minutes=8), "body": "", "files": ["PAID.xlsx"]}
    assert _quote_target(reply("Image"), cands + [xlsx]) is bare
    assert _quote_target(reply("Photo"), cands + [xlsx]) is bare
    assert _quote_target(reply("Document"), cands + [xlsx]) is xlsx
    assert _quote_target(reply("Video"), cands + [xlsx]) is None
    assert _quote_target(reply("nothing like any of these"), cands) is None
    # a minute before the photo was sent: the only earlier match is 11 days back (> 10)
    assert _quote_target(reply("T486 EEQ SHABAN HAMISI SOMBI", at=t0 - timedelta(minutes=1)), cands) is None


def test_payment_reaches_the_file_through_the_bill():
    import asyncio

    from app.chat_evidence_api import _quoted_files

    t0 = datetime(2026, 12, 15, 12, 31)
    sheet = {"_id": "s", "ts": t0, "sender": "Innocent", "body": "", "files": ["PARKING_14_DEC.xlsx"]}
    bill = {"_id": "b", "ts": t0, "sender": "Innocent", "body": "PARKING 7K EACH\n255652490995\nMAYASA",
            "files": [], "quote": {"sender": "Innocent", "body": "PARKING_14_DEC.xlsx"}}
    pay = {"_id": "p", "ts": t0.replace(minute=54), "sender": "Suada", "body": "Zoezi ...", "files": [],
           "quote": {"sender": "Innocent", "body": "PARKING 7K EACH\n255652490995\nMAYASA"}}
    docs = [sheet, bill, pay]

    class Cursor:
        def __init__(self, items):
            self.items = items

        def __aiter__(self):
            async def gen():
                for x in self.items:
                    yield x
            return gen()

    class Coll:
        def __init__(self, items):
            self.items = items

        def find(self, q, _proj=None):
            if "sender" in q:
                return Cursor([d for d in self.items if d["sender"] == q["sender"]])
            return Cursor([])

    class Db:
        chat_messages = Coll(docs)
        chat_files = Coll([])

    out = asyncio.run(_quoted_files(Db(), [pay, bill]))
    # the payment quotes the bill (click goes there); the file is one hop further
    assert out["p"] == {"reply_to": "b", "message_id": "s", "files": [], "file_names": ["PARKING_14_DEC.xlsx"]}
    assert out["b"]["message_id"] == "s" and out["b"]["reply_to"] == "s"


def test_merge_and_keys_match_in_either_order():
    android = parse_android(ANDROID)
    web = parse_web_md(WEB)
    merged = merge_exports(android, web)
    assign_keys(merged)
    assert len(merged) == 8  # 7 phone + 1 web-only
    pay = next(m for m in merged if m.body.startswith("1022X071W"))
    assert pay.quote["sender"] == "Ali Ops"
    assert pay.sources == {"android", "web"}

    # The same messages keyed from the web export alone get the same keys,
    # so a web upload followed by a phone upload does not duplicate rows.
    web_only = parse_web_md(WEB)
    assign_keys(web_only)
    by_key = {m.msg_key for m in merged}
    assert {m.msg_key for m in web_only} <= by_key


def test_occurrence_keeps_repeats_apart():
    text = (
        "12/15/26, 9:21 AM - Ali Ops: IMG-1.jpg (file attached)\n"
        "12/15/26, 9:21 AM - Ali Ops: IMG-2.jpg (file attached)\n"
    )
    msgs = parse_android(text)
    assign_keys(msgs)
    assert msgs[0].msg_key != msgs[1].msg_key


def test_filter_range_with_lookback():
    msgs = parse_android(
        "12/14/26, 10:00 PM - A: late bill 50,000 0712000001\n"
        "12/14/26, 8:00 AM - A: old\n"
        "12/15/26, 9:00 AM - A: today\n"
        "12/16/26, 9:00 AM - A: tomorrow\n"
    )
    kept = filter_range(msgs, "2026-12-15", "2026-12-15", lookback_start=datetime(2026, 12, 14, 12))
    assert [m.body for m in kept] == ["late bill 50,000 0712000001", "today"]
