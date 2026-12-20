# ruff: noqa: F811  (pytest fixtures imported from test_chat_evidence_match)
"""Payment proof Phase 5: manual links, unlinks, statuses, freeze and history.

Uses the small Android export and register of the Phase 3 tests in a
throwaway MongoDB (skipped when none answers).
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
from bson import ObjectId

from app.chat_evidence import manual
from app.dependencies import current_user
from app.main import create_app
from tests.test_chat_evidence_match import ACTOR, DAY, REGISTER, _load, _settings, mongo_db  # noqa: F401

SERIAL_T999 = 26  # FINAL MILEAGE 700,000, no payment in the chat
SERIAL_TIGO = 27  # TIGO CHARGES 39,975, no payment
LONE_REF = "1215R0004"  # 50,000 to PETER PAUL, no register row


def _client(settings, db, actor=ACTOR) -> httpx.AsyncClient:
    app = create_app(settings=settings, database=SimpleNamespace(db=db))
    app.state.settings = settings
    app.state.database = SimpleNamespace(db=db)
    app.dependency_overrides[current_user] = lambda: actor
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def _analysis(client) -> dict:
    r = await client.get("/v1/proof/analysis", params={"from": DAY, "to": DAY})
    assert r.status_code == 200, r.text
    return r.json()


def _row(result: dict, serial: int) -> dict:
    return next(r for r in result["rows"] if r["serial"] == serial)


def _pay(result: dict, ref: str) -> dict:
    return next(p for p in result["payments"] if p["ref"] == ref)


async def _tx(db, tx_id: str) -> dict:
    return await db.transactions.find_one({"_id": ObjectId(tx_id)})


async def test_manual_link_keeps_the_difference_and_replaces_older_links(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    t999, tigo = ids[SERIAL_T999 - 1], ids[SERIAL_TIGO - 1]
    async with _client(settings, mongo_db) as client:
        before = await _analysis(client)
        assert _row(before, SERIAL_T999)["status"] == "none"
        assert _pay(before, LONE_REF)["status"] == "not_linked"

        body = {"transaction_ids": [t999], "payment_refs": [LONE_REF]}
        r = await client.post("/v1/proof/links", json={**body, "diff_reason": "nonsense"})
        assert r.status_code == 422 and r.json()["error"]["code"] == "bad_reason"
        # A difference needs no reason: it is kept on the link (and flagged by the checks).
        r = await client.post("/v1/proof/links", json=body)
        assert r.status_code == 201, r.text
        assert r.json()["link"]["difference"] == -650_000 and r.json()["link"]["diff_reason"] is None
        r = await client.post("/v1/proof/links", json={**body, "diff_reason": "partial", "note": "1st part"})
        assert r.status_code == 201, r.text
        first = r.json()
        assert first["link"]["difference"] == -650_000
        assert first["transaction"] is await manual.supports_transactions(mongo_db.client)

        after = await _analysis(client)
        row = _row(after, SERIAL_T999)
        assert row["status"] == "manual" and row["payment_refs"] == [LONE_REF]
        assert row["link_id"] == first["link"]["_id"]
        assert "linked by Accountant One" in row["why"]
        assert _pay(after, LONE_REF)["status"] == "linked"
        assert after["totals"]["payments_not_linked"] == 0
        assert after["totals"]["rows_not_linked"] == before["totals"]["rows_not_linked"] - 1
        # The row cache was rebuilt with the link.
        cache = (await _tx(mongo_db, t999))["proof"]
        assert cache["status"] == "manual" and cache["refs"] == [LONE_REF] and not cache["frozen"]

        # Linking the same payment elsewhere supersedes the first link (kept).
        body = {"transaction_ids": [tigo], "payment_refs": [LONE_REF], "diff_reason": "other"}
        r = await client.post("/v1/proof/links", json=body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "note_required"
        r = await client.post("/v1/proof/links", json={**body, "note": "two charges in one"})
        assert r.status_code == 201, r.text
        second = r.json()["link"]
        old = await mongo_db.proof_links.find_one({"_id": ObjectId(first["link"]["_id"])})
        assert old["status"] == "superseded" and str(old["superseded_by"]) == second["_id"]
        again = await _analysis(client)
        assert _row(again, SERIAL_T999)["status"] == "none"
        assert _row(again, SERIAL_TIGO)["status"] == "manual"
        assert (await _tx(mongo_db, t999))["proof"]["status"] == "none"

        r = await client.get("/v1/proof/history", params={"ref": LONE_REF})
        actions = [e["action"] for e in r.json()["events"]]
        assert actions[0] == "Linked by hand (later replaced)" and "Linked by hand" in actions


async def test_unlinking_an_automatic_link_sticks(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    async with _client(settings, mongo_db) as client:
        row = _row(await _analysis(client), 1)
        assert row["status"] == "exact"
        r = await client.post("/v1/proof/unlink", json={
            "link_id": row["link_id"], "transaction_ids": [ids[0]],
            "payment_refs": row["payment_refs"], "reason": "wrong truck",
        })
        assert r.status_code == 200, r.text
        assert r.json()["superseded"] is None
        for _ in range(2):  # the matching never puts it back
            assert _row(await _analysis(client), 1)["status"] == "none"
        assert await mongo_db.proof_links.count_documents({"kind": "reject"}) == 1
        r = await client.get("/v1/proof/history", params={"transaction_id": ids[0]})
        assert [(e["action"], e["reason"]) for e in r.json()["events"]] == [("Unlinked", "wrong truck")]
        r = await client.post("/v1/proof/unlink", json={
            "link_id": "x", "transaction_ids": [ids[0]], "payment_refs": [], "reason": "?"})
        assert r.status_code == 422


async def test_row_and_payment_statuses(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    t999 = ids[SERIAL_T999 - 1]
    async with _client(settings, mongo_db) as client:
        before = await _analysis(client)
        r = await client.post("/v1/proof/statuses", json={"target": "row", "ids": [t999], "status": "outside"})
        assert r.status_code == 422 and r.json()["error"]["code"] == "note_required"
        r = await client.post("/v1/proof/statuses", json={"target": "row", "ids": [t999], "status": "not_ours"})
        assert r.status_code == 422
        r = await client.post("/v1/proof/statuses", json={
            "target": "row", "ids": [t999], "status": "outside", "note": "paid cash at the border"})
        assert r.status_code == 200, r.text
        after = await _analysis(client)
        row = _row(after, SERIAL_T999)
        assert row["status"] == "outside" and row["note"] == "paid cash at the border"
        t = after["totals"]
        assert t["rows_outside"] == 1
        assert t["rows_not_linked"] == before["totals"]["rows_not_linked"] - 1
        assert t["coverage"] > before["totals"]["coverage"]
        assert not any(t999 in c.get("row_ids", []) for c in after["checks"])

        r = await client.post("/v1/proof/statuses", json={"target": "payment", "ids": [LONE_REF], "status": "not_ours"})
        assert r.status_code == 200, r.text
        mid = await _analysis(client)
        assert _pay(mid, LONE_REF)["status"] == "not_ours"
        assert mid["totals"]["chat_paid"] == before["totals"]["chat_paid"] - 50_000
        assert mid["totals"]["payments_not_linked"] == 0 and mid["totals"]["payments_not_ours"] == 1

        r = await client.post("/v1/proof/statuses", json={"target": "payment", "ids": [LONE_REF], "status": "clear"})
        assert r.status_code == 200
        r = await client.post("/v1/proof/statuses", json={"target": "row", "ids": [t999], "status": "clear"})
        assert r.status_code == 200
        back = await _analysis(client)
        assert _pay(back, LONE_REF)["status"] == "not_linked"
        assert _row(back, SERIAL_T999)["status"] == "none"
        assert back["totals"]["chat_paid"] == before["totals"]["chat_paid"]
        r = await client.get("/v1/proof/history", params={"transaction_id": t999})
        assert [e["action"] for e in r.json()["events"]] == ["Marked paid outside group", "Status cleared"]

        # A linked payment cannot be marked "not ours".
        r = await client.post("/v1/proof/links", json={
            "transaction_ids": [t999], "payment_refs": [LONE_REF], "diff_reason": "partial"})
        assert r.status_code == 201
        r = await client.post("/v1/proof/statuses", json={"target": "payment", "ids": [LONE_REF], "status": "not_ours"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "payment_linked"


async def test_verified_rows_freeze_until_reopened(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    await mongo_db.transactions.update_one({"_id": ObjectId(ids[0])}, {"$set": {"verified": True}})
    async with _client(settings, mongo_db) as client:
        row = _row(await _analysis(client), 1)
        cache = (await _tx(mongo_db, ids[0]))["proof"]
        assert cache["frozen"] and cache["refs"] == row["payment_refs"]  # frozen when read
        again = _row(await _analysis(client), 1)
        assert again["status"] == "exact" and again["frozen"] and "frozen at verify" in again["why"]

        unlink = {"link_id": again["link_id"], "transaction_ids": [ids[0]],
                  "payment_refs": again["payment_refs"], "reason": "wrong"}
        r = await client.post("/v1/proof/unlink", json=unlink)
        assert r.status_code == 409 and r.json()["error"]["code"] == "proof_frozen"
        # Its payment cannot be taken by another row either.
        r = await client.post("/v1/proof/links", json={
            "transaction_ids": [ids[SERIAL_T999 - 1]], "payment_refs": again["payment_refs"],
            "diff_reason": "partial"})
        assert r.status_code == 409

        r = await client.post("/v1/proof/reopen", json={"transaction_ids": [ids[0]], "reason": "wrong truck"})
        assert r.status_code == 200 and r.json()["reopened"] == [ids[0]]
        r = await client.post("/v1/proof/unlink", json=unlink)
        assert r.status_code == 200, r.text
        assert _row(await _analysis(client), 1)["status"] == "none"
        cache = (await _tx(mongo_db, ids[0]))["proof"]
        assert cache["status"] == "none" and not cache["frozen"]
        r = await client.get("/v1/proof/history", params={"transaction_id": ids[0]})
        assert [e["action"] for e in r.json()["events"]] == ["Reopened for changes", "Unlinked"]


async def test_candidates_and_access(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    async with _client(settings, mongo_db) as client:
        r = await client.get(f"/v1/proof/payments/{LONE_REF}/candidates")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["payment"]["ref"] == LONE_REF and len(data["rows"]) == len(REGISTER)
        scores = [x["score"] for x in data["rows"]]
        assert scores == sorted(scores, reverse=True) and all(0 <= s <= 99 for s in scores)
        r = await client.get("/v1/proof/payments/1215R0001/candidates")
        top = r.json()["rows"][0]
        assert top["truck"] == "T733 AAA" and {"truck", "amount", "date"} <= set(top["reasons"])
        assert {"sheet", "payee"} <= set(top)
        for row in r.json()["rows"]:  # each linked row's whole link comes along
            if row.get("link_id"):
                assert row["id"] in r.json()["links"][row["link_id"]]["row_ids"]
        r = await client.get("/v1/proof/payments/NOPE/candidates")
        assert r.status_code == 404

    cashier = {**ACTOR, "role": "cashier"}
    async with _client(settings, mongo_db, cashier) as client:
        r = await client.post("/v1/proof/links", json={
            "transaction_ids": [ids[0]], "payment_refs": [LONE_REF], "diff_reason": "partial"})
        assert r.status_code == 403
        r = await client.post("/v1/proof/reopen", json={"transaction_ids": [ids[0]], "reason": "abc"})
        assert r.status_code == 403


async def test_writes_roll_back_together_on_a_replica_set(mongo_db):
    import pytest

    if not await manual.supports_transactions(mongo_db.client):
        pytest.skip("standalone MongoDB: no transactions (Atlas and replica sets have them)")
    await mongo_db.create_collection("proof_links")
    await mongo_db.create_collection("transactions")

    async def writes(session):
        await mongo_db.proof_links.insert_one({"kind": "manual"}, session=session)
        await mongo_db.transactions.insert_one({"proof": {}}, session=session)
        raise RuntimeError("fails half way")

    try:
        await manual.atomic(mongo_db, writes)
    except RuntimeError:
        pass
    assert await mongo_db.proof_links.count_documents({}) == 0
    assert await mongo_db.transactions.count_documents({}) == 0


async def test_report_rows_can_be_linked_and_unlinked(mongo_db, tmp_path):
    """Days checked against a MATUMIZI report (no register): links are kept on its lines."""
    settings = _settings(tmp_path)
    await _load(settings, mongo_db)
    await mongo_db.transactions.delete_many({})  # this day has no register rows, only the report
    report_id = "rep-test"
    await mongo_db.proof_reports.insert_one({
        "_id": report_id, "filename": "MATUMIZI.xlsx", "range_from": DAY, "range_to": DAY,
        "rows": [
            {"line": 4, "serial": 4, "day": DAY, "description": "PARKING KURASIN", "truck": "T518 EEQ",
             "tzs": -30_000.0, "usd": None, "notes": "", "approver": "AHMED"},
            {"line": 5, "serial": 5, "day": DAY, "description": "PARKING KURASIN", "truck": "T219 ELV",
             "tzs": -20_000.0, "usd": None, "notes": "", "approver": "AHMED"},
            {"line": 6, "serial": 6, "day": DAY, "description": "CASH IN", "truck": "",
             "tzs": 90_000.0, "usd": None, "notes": "", "approver": ""},
        ],
    })
    rows = [f"{report_id}:4", f"{report_id}:5"]
    async with _client(settings, mongo_db) as client:
        params = {"from": DAY, "to": DAY, "report_id": report_id}
        r = await client.get(f"/v1/proof/payments/{LONE_REF}/candidates", params={"report_id": report_id})
        assert r.status_code == 200, r.text
        cands = r.json()["rows"]
        assert {c["id"] for c in cands} == set(rows) and {c["approver"] for c in cands} == {"AHMED"}
        # money in is not a payment line
        r = await client.post("/v1/proof/links", json={"transaction_ids": [f"{report_id}:6"],
                                                       "payment_refs": [LONE_REF]})
        assert r.status_code == 404
        r = await client.post("/v1/proof/links", json={"transaction_ids": rows, "payment_refs": [LONE_REF]})
        assert r.status_code == 201, r.text
        link = r.json()["link"]
        assert link["rows_total"] == 50_000 and link["difference"] == 0
        result = (await client.get("/v1/proof/analysis", params=params)).json()
        got = {x["id"]: x for x in result["rows"]}
        assert got[rows[0]]["status"] == "manual" and got[rows[1]]["payment_refs"] == [LONE_REF]
        assert next(p for p in result["payments"] if p["ref"] == LONE_REF)["status"] == "linked"
        # the register view of the day is untouched (no register rows)
        assert (await client.get("/v1/proof/analysis", params={"from": DAY, "to": DAY})).json()["rows"] == []
        r = await client.post("/v1/proof/unlink", json={"link_id": link["_id"], "transaction_ids": rows,
                                                        "payment_refs": [LONE_REF], "reason": "wrong lines"})
        assert r.status_code == 200, r.text
        result = (await client.get("/v1/proof/analysis", params=params)).json()
        assert {x["id"]: x["status"] for x in result["rows"]}[rows[0]] == "none"


async def test_taking_one_entry_out_of_a_group_keeps_the_rest_linked(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    ids = [str(i) for i in await _load(settings, mongo_db)]
    t999, tigo = ids[SERIAL_T999 - 1], ids[SERIAL_TIGO - 1]
    async with _client(settings, mongo_db) as client:
        r = await client.post("/v1/proof/links", json={"transaction_ids": [t999, tigo], "payment_refs": [LONE_REF]})
        assert r.status_code == 201, r.text
        group = r.json()["link"]
        r = await client.post("/v1/proof/unlink", json={
            "link_id": group["_id"], "transaction_ids": [t999], "payment_refs": [LONE_REF],
            "reason": "not this truck", "keep_ids": [tigo], "keep_refs": [LONE_REF]})
        assert r.status_code == 200, r.text
        kept = r.json()["kept"]
        assert kept["transaction_ids"] == [tigo] and kept["payment_refs"] == [LONE_REF]
        assert kept["difference"] == 50_000 - 39_975
        old = await mongo_db.proof_links.find_one({"_id": ObjectId(group["_id"])})
        assert old["status"] == "superseded"
        after = await _analysis(client)
        assert _row(after, SERIAL_T999)["status"] == "none"
        row = _row(after, SERIAL_TIGO)
        assert row["status"] == "manual" and row["payment_refs"] == [LONE_REF]
        assert _pay(after, LONE_REF)["status"] == "linked"

        # The whole group: nothing kept.
        r = await client.post("/v1/proof/unlink", json={
            "link_id": kept["_id"], "transaction_ids": [tigo], "payment_refs": [LONE_REF], "reason": "all wrong"})
        assert r.status_code == 200 and r.json()["kept"] is None
        again = await _analysis(client)
        assert _row(again, SERIAL_TIGO)["status"] == "none"
        assert _pay(again, LONE_REF)["status"] == "not_linked"


async def test_a_draft_row_can_be_linked_and_the_link_follows_it_once_saved(mongo_db, tmp_path):
    from datetime import datetime

    settings = _settings(tmp_path)
    await _load(settings, mongo_db)
    draft = {"client_row_id": "crid-1", "day": DAY, "sheet": DAY, "serial": 50, "item": "",
             "description": "PARKING KURASINI", "truck": "T972 DVK", "amount": -50_000, "approver": ""}
    body = {"range_from": DAY, "range_to": DAY, "sheet_from": DAY, "sheet_to": DAY, "unsaved": [draft]}
    async with _client(settings, mongo_db) as client:
        # without the draft rows the server cannot know the row
        r = await client.post("/v1/proof/links", json={"transaction_ids": ["unsaved:crid-1"],
                                                       "payment_refs": [LONE_REF]})
        assert r.status_code == 409 and r.json()["error"]["code"] == "row_unsaved"
        r = await client.post("/v1/proof/links", json={"transaction_ids": ["unsaved:crid-1"],
                                                       "payment_refs": [LONE_REF], "unsaved": [draft]})
        assert r.status_code == 201, r.text
        assert r.json()["link"]["difference"] == 0
        r = await client.post("/v1/proof/analysis", json=body)
        row = next(x for x in r.json()["rows"] if x["id"] == "unsaved:crid-1")
        assert row["status"] == "manual" and row["payment_refs"] == [LONE_REF]

        # the register is saved: the link moves onto the saved row
        res = await mongo_db.transactions.insert_one({
            "date": datetime(2026, 12, 15), "day_order": 50, "truck_number": "T972 DVK",
            "description": "PARKING KURASINI", "amount": -50_000, "currency": "TZS", "payee": "",
            "client_row_id": "crid-1"})
        r = await client.post("/v1/proof/analysis", json=body)
        rows = r.json()["rows"]
        assert not any(x["id"].startswith("unsaved:") for x in rows)
        saved = next(x for x in rows if x["id"] == str(res.inserted_id))
        assert saved["status"] == "manual" and saved["payment_refs"] == [LONE_REF]
        link = await mongo_db.proof_links.find_one({"kind": "manual", "status": "active"})
        assert link["transaction_ids"] == [str(res.inserted_id)]

