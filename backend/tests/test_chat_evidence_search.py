# ruff: noqa: F811  (pytest fixtures imported from test_chat_evidence_match)
"""Payment proof Phase 6: search, proof pack PDF and file zips.

Integration tests use the small Android export and register of the Phase 3
tests in a throwaway MongoDB (skipped when none answers). The real 15 Dec
pack runs only with ``PROOF_EXPORTS_DIR`` pointing at the folder holding the
real exports and the MATUMIZI report holding 15 Dec (they never leave this PC).
"""

from __future__ import annotations

import io
import os
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import fitz
import pytest

from app.chat_evidence.ingest import build_batch
from app.chat_evidence.pack import PackInput, build_html, build_pdf, thumbnail
from app.chat_evidence.report import parse_report, summarise
from app.chat_evidence.search import keys_for, query_keys, snippet
from app.chat_evidence.store import save_batch
from tests.test_chat_evidence_manual import _client
from tests.test_chat_evidence_match import ACTOR, DAY, _jpeg, _load, _settings, mongo_db  # noqa: F401

CASHIER = {"_id": "u2", "username": "cash1", "full_name": "Cashier", "role": "cashier"}


# ------------------------------------------------------------ keys


def test_keys_normalise_plates_phones_and_codes():
    keys = keys_for("T 219 ELV paid to 0712 996 054, ref 121515L771, control 994380760703, 300,000")
    assert {"T219ELV", "712996054", "121515L771", "994380760703"} <= set(keys)
    assert "300" not in keys and "PAID" not in keys  # amounts and plain words are not keys
    assert "T219ELV" in query_keys("t219 elv")
    assert "712996054" in query_keys("+255 712 996 054")
    assert query_keys("121515L771") == ["121515L771"]
    assert snippet("Malipo ya T219 ELV mileage Mbala to Congo", "T219ELV").startswith("Malipo ya T219 ELV")


# ------------------------------------------------------------ API


async def _attach_image_to_payment(db, ref: str) -> None:
    """The fixture's receipt sits on its own message; put it on the payment
    message as well (a captioned photo), so the pack has a picture."""
    pay = await db.chat_payments.find_one({"ref": ref})
    await db.chat_files.update_one({"name": "IMG-20261215-WA0001.jpg"},
                                   {"$addToSet": {"message_ids": pay["first_message_id"]}})


async def test_search_finds_the_transaction_by_ref_phone_plate_and_words(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    async with _client(settings, mongo_db) as client:
        async def search(q: str) -> dict:
            r = await client.get("/v1/proof/search", params={"q": q})
            assert r.status_code == 200, r.text
            return r.json()

        # ref -> payment -> its register row
        hit = await search("1215R0001")
        assert [p["ref"] for p in hit["payments"]] == ["1215R0001"]
        assert [r["id"] for r in hit["payments"][0]["rows"]] == [ids[0]]

        # a group payment finds all its rows
        group = (await search("1215R0002"))["payments"][0]
        assert len(group["rows"]) == 19

        # plate typed any way finds the bill and the payment with their row
        for q in ("T733 AAA", "t733aaa", "T733-AAA"):
            res = await search(q)
            found = {r["id"] for x in res["payments"] + res["messages"] for r in x["rows"]}
            assert ids[0] in found, q

        # phone, typed nationally or internationally
        res = await search("0712 000 101")
        assert any(r["id"] == ids[0] for x in res["payments"] + res["messages"] for r in x["rows"])
        assert (await search("+255712000101"))["payments"][0]["ref"] == "1215R0001"

        # part of a ref finds every payment it starts
        assert {p["ref"] for p in (await search("1215R000"))["payments"]} >= {"1215R0001", "1215R0004"}

        # words: the payee of the payment with no register row
        res = await search("peter paul")
        assert res["payments"][0]["ref"] == "1215R0004" and res["payments"][0]["rows"] == []

        # a file found by its scan text (control number on a scanned receipt)
        await mongo_db.chat_files.update_one(
            {"name": "IMG-20261215-WA0001.jpg"},
            {"$set": {"scan": {"text": "GePG CONTROL NO 991234567890 KM 40,000"}}, "$unset": {"search_v": ""}},
        )
        res = await search("991234567890")
        assert [f["name"] for f in res["files"]] == ["IMG-20261215-WA0001.jpg"]
        assert "991234567890" in res["files"][0]["snippet"]

    async with _client(settings, mongo_db, actor=CASHIER) as client:  # D13
        assert (await client.get("/v1/proof/search", params={"q": "1215R0001"})).status_code == 403


async def test_proof_pack_pdf_has_every_linked_pair_and_thumbnails(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    await _load(settings, mongo_db)
    await _attach_image_to_payment(mongo_db, "1215R0003")
    async with _client(settings, mongo_db) as client:
        analysis = (await client.get("/v1/proof/analysis", params={"from": DAY, "to": DAY})).json()
        r = await client.get("/v1/proof/pack.pdf", params={"from": DAY, "to": DAY})
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "application/pdf"
        assert "Proof pack 15 Dec 2026.pdf" in r.headers["content-disposition"]
        doc = fitz.open(stream=r.content, filetype="pdf")
        text = " ".join(page.get_text() for page in doc)
        linked_refs = {ref for lk in analysis["links"] for ref in lk["payment_refs"]}
        assert linked_refs and all(ref in text for ref in linked_refs)
        assert f"Linked payments ({len(analysis['links'])})" in text
        assert "1215R0004" in text and "Chat payments not linked (1)" in text
        assert "T999 ZZZ" in text  # a row with no payment
        assert sum(len(page.get_images()) for page in doc) >= 1
        assert "Page 1 of" in text
        events = [e async for e in mongo_db.operation_events.find({"action": "proof.pack"})]
        assert len(events) == 1

    async with _client(settings, mongo_db, actor=CASHIER) as client:
        assert (await client.get("/v1/proof/pack.pdf", params={"from": DAY, "to": DAY})).status_code == 403


async def test_files_zip_for_a_row_a_payment_and_a_day(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    await _attach_image_to_payment(mongo_db, "1215R0003")
    oil_filter = ids[20]  # first generator row, paid by 1215R0003
    async with _client(settings, mongo_db) as client:
        for params in ({"transaction_id": oil_filter}, {"ref": "1215R0003"}, {"from": DAY, "to": DAY}):
            r = await client.get("/v1/proof/files.zip", params=params)
            assert r.status_code == 200, (params, r.text)
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                names = z.namelist()
                assert any(n.endswith("IMG-20261215-WA0001.jpg") for n in names), names
                jpg = next(n for n in names if n.endswith(".jpg"))
                assert z.read(jpg) == _jpeg()
        # a row with no chat proof, and nothing asked
        assert (await client.get("/v1/proof/files.zip", params={"transaction_id": ids[25]})).status_code == 404
        assert (await client.get("/v1/proof/files.zip")).status_code == 422
        assert (await client.get("/v1/proof/files.zip",
                                 params={"from": "2026-12-01", "to": "2026-12-09"})).status_code == 422


def test_pack_html_escapes_and_thumbnails_pdfs():
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "RECEIPT 40,000")
    pdf_thumb = thumbnail(doc.tobytes(), "application/pdf")
    assert pdf_thumb and pdf_thumb[:2] == b"\xff\xd8"
    assert thumbnail(b"not an image", "image/jpeg") is None
    analysis = {
        "totals": {"register_total": 10, "chat_paid": 10, "difference": 0, "coverage": 1.0},
        "rows": [{"id": "r1", "day": DAY, "truck": "", "description": "<b>TEA</b>", "amount": 10,
                  "status": "exact"}],
        "payments": [{"ref": "R1", "day": DAY, "time": "08:00", "posted_by": "A & B", "payee": "X",
                      "amount": 10, "status": "linked", "message_ids": ["m1"]}],
        "bills": [], "checks": [],
        "links": [{"id": "L1", "kind": "exact", "row_ids": ["r1"], "payment_refs": ["R1"], "why": []}],
    }
    inp = PackInput(analysis=analysis, range_from=DAY, range_to=DAY, generated_by="Acc",
                    generated_at=datetime(2026, 12, 16, 9, 0), thumbs={"m1": [("a.pdf", pdf_thumb)]})
    body, images = build_html(inp)
    assert "&lt;b&gt;TEA&lt;/b&gt;" in body and "A &amp; B" in body and list(images) == ["t1.jpg"]
    out = fitz.open(stream=build_pdf(inp), filetype="pdf")
    assert out.page_count == 1 and "TEA" in out[0].get_text()


# ------------------------------------------------------------ real 15 Dec (stays on this PC)

REAL = os.environ.get("PROOF_EXPORTS_DIR")
REAL_FILES = ("WhatsApp Chat with Petty Cash.zip", "Petty Cash (1).zip", "Petty Cash.zip")


@pytest.mark.skipif(not REAL, reason="set PROOF_EXPORTS_DIR to run against the real exports")
async def test_real_15_dec_pack(mongo_db, tmp_path):
    folder = Path(REAL)
    uploads = [(n, (folder / n).read_bytes()) for n in REAL_FILES if (folder / n).exists()]
    assert uploads
    day = datetime.fromisoformat(DAY).date()
    # Reports are named for the day they are filed: find the one holding 15 Dec.
    report = None
    for path in sorted(folder.glob("MATUMIZI*.xlsx")):
        try:
            parsed = parse_report(path.read_bytes(), path.name)
        except Exception:  # noqa: BLE001 — other workbooks in the folder
            continue
        summary = summarise(parsed, day, day)
        if summary["rows_in_range"]:
            report = (path.name, parsed, summary)
            break
    assert report, "no MATUMIZI report with 15 Dec rows in PROOF_EXPORTS_DIR"
    settings = _settings(tmp_path)
    batch = build_batch(uploads, range_from=DAY, range_to=DAY, lookback_hours=0)
    try:
        await save_batch(settings, mongo_db, batch, actor=ACTOR)
    finally:
        batch.close()
    report_id = uuid.uuid4().hex
    await mongo_db.proof_reports.insert_one({
        "_id": report_id, "filename": report[0], "range_from": DAY, "range_to": DAY,
        "uploaded_at": datetime.now(timezone.utc), "summary": report[2], "rows": report[1].rows,
    })
    async with _client(settings, mongo_db) as client:
        params = {"from": DAY, "to": DAY, "report_id": report_id}
        analysis = (await client.get("/v1/proof/analysis", params=params)).json()
        r = await client.get("/v1/proof/pack.pdf", params=params)
        assert r.status_code == 200, r.text
        doc = fitz.open(stream=r.content, filetype="pdf")
        text = " ".join(page.get_text() for page in doc)
        refs = {ref for lk in analysis["links"] for ref in lk["payment_refs"]}
        missing = [ref for ref in refs if ref not in text]
        assert refs and not missing, missing
        images = sum(len(page.get_images()) for page in doc)
        files_on_links = sum(1 for row in analysis["rows"] if row.get("files"))
        assert images >= 1 and (files_on_links == 0 or images > 0)
        out = Path(os.environ.get("PROOF_PACK_OUT", tmp_path)) / "Proof pack 15 Dec 2026.pdf"
        out.write_bytes(r.content)
        print(f"\n15 Dec pack: {doc.page_count} pages, {len(analysis['links'])} linked pairs, "
              f"{len(refs)} refs, {images} thumbnails -> {out}")
