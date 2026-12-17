"""Payment proof ingest against a real MongoDB (throwaway database).

Skipped when no MongoDB answers on ``MONGODB_URI``. Each test uses its own
database ``tahmeed_test_proof_<random>`` and drops it afterwards.
"""

from __future__ import annotations

import asyncio
import io
import os
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image
from pymongo import AsyncMongoClient

from app.chat_evidence import store as store_module
from app.chat_evidence.ingest import IngestError, build_batch
from app.chat_evidence.store import read_raw_export, retry_pending_chat_file_backups, save_batch
from app.config import Settings
from app.dependencies import current_user
from app.main import create_app

MONGO_URI = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")

SELCOM = (
    "{ref} Accepted. You have sent TZS {amt}.00 to ASHA JUMA - Halo Pesa (255620000001) "
    "on {ts}. Charge is FREE. Transaction 1 of 150. Help 0800 714 888"
)


def _jpeg(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, format="JPEG")
    return buf.getvalue()


def _android_zip() -> bytes:
    """Eight weeks of chat in miniature: 14, 15 and 16 Dec, each with a photo."""
    lines = [
        "12/14/26, 8:00 AM - A: IMG-20261214-WA0001.jpg (file attached)",
        "old bill T100 AAA 0712000001 MILEAGE 90,000",
        "12/14/26, 10:00 PM - A: IMG-20261214-WA0002.jpg (file attached)",
        "late bill T101 AAA 0712000002 MILEAGE 120,000",
        "12/15/26, 9:15 AM - A: T102 AAA",
        "0712000003",
        "MILEAGE 70,000",
        "12/15/26, 9:20 AM - Cashier: "
        + SELCOM.format(ref="1215AAA01", amt="70,000", ts="2026-12-15 09:19:00"),
        "12/15/26, 9:21 AM - A: IMG-20261215-WA0003.jpg (file attached)",
        "receipt",
        "12/15/26, 9:22 AM - A: VID-20261215-WA0004.mp4 (file attached)",
        "12/15/26, 9:23 AM - A: IMG-20261215-WA0099.jpg (file attached)",
        "12/16/26, 9:00 AM - A: IMG-20261216-WA0005.jpg (file attached)",
        "tomorrow",
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("WhatsApp Chat with Petty Cash.txt", "\n".join(lines) + "\n")
        z.writestr("IMG-20261214-WA0001.jpg", _jpeg((10, 10, 10)))
        z.writestr("IMG-20261214-WA0002.jpg", _jpeg((20, 20, 20)))
        z.writestr("IMG-20261215-WA0003.jpg", _jpeg((30, 30, 30)))
        z.writestr("VID-20261215-WA0004.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
        z.writestr("IMG-20261216-WA0005.jpg", _jpeg((50, 50, 50)))
    return buf.getvalue()


WEB_MD = (
    "# Petty Cash\n\n## 15 December 2026\n\n"
    "[9:15] **A:** *T102 AAA*\n0712000003\nMILEAGE 70,000\n\n---\n\n"
    "[9:20] **Cashier:** > _A: T102 AAA 0712000003_\n"
    + SELCOM.format(ref="1215AAA01", amt="70,000", ts="2026-12-15 09:19:00")
    + "\n\n---\n\n[9:21] **A:** [Image] receipt\n"
)


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, dict] = {}

    def upload_file(self, path, bucket, key, ExtraArgs=None):  # noqa: N803 - boto3 name
        self.objects[key] = {
            "size": Path(path).stat().st_size,
            "meta": dict((ExtraArgs or {}).get("Metadata") or {}),
        }

    def head_object(self, Bucket, Key):  # noqa: N803 - boto3 name
        obj = self.objects[Key]
        return {"ContentLength": obj["size"], "Metadata": obj["meta"]}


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


def _settings(tmp_path: Path, bucket: str = "") -> Settings:
    return Settings(
        mongodb_uri=MONGO_URI,
        jwt_secret="a-test-secret-that-is-definitely-32-characters",
        attachments_directory=str(tmp_path / "attachments"),
        backup_s3_bucket=bucket,
    )


ACTOR = {"_id": "u1", "username": "acc1", "full_name": "Accountant One", "role": "accountant"}


async def _ingest(settings, db, uploads, *, lookback=24, client=None):
    batch = build_batch(uploads, range_from="2026-12-15", range_to="2026-12-15", lookback_hours=lookback)
    try:
        return await save_batch(settings, db, batch, actor=ACTOR, s3_client=client)
    finally:
        batch.close()


async def _counts(db) -> dict[str, int]:
    return {
        name: await db[name].count_documents({})
        for name in ("chat_messages", "chat_files", "chat_payments", "chat_bills")
    }


async def test_one_day_range_keeps_only_that_day_and_reupload_adds_nothing(mongo_db, tmp_path):
    settings = _settings(tmp_path, bucket="proof-test")
    s3 = FakeS3()
    uploads = [("WhatsApp Chat with Petty Cash.zip", _android_zip()), ("chat.md", WEB_MD.encode())]

    first = await _ingest(settings, mongo_db, uploads, lookback=0, client=s3)
    st = first["stats"]
    assert st["messages_in_range"] == 5
    assert st["payments"] == 1 and st["paid_total"] == 70_000
    assert st["bills"] == 1
    assert st["files_stored"] == 1  # the 15 Dec photo only
    assert st["files_rejected"] == 1  # the video is not kept
    assert st["files_missing"] == 1  # WA0099 is not in the zip
    assert st["files_backed_up"] == 1

    stored = sorted(p.relative_to(tmp_path / "attachments").as_posix()
                    for p in (tmp_path / "attachments" / "chat_evidence").rglob("*") if p.is_file())
    raw = [x for x in stored if x.startswith("chat_evidence/raw/")]
    stored = [x for x in stored if x not in raw]
    assert len(stored) == 1 and stored[0].startswith("chat_evidence/2026/12/15/")
    assert stored[0].endswith("_IMG-20261215-WA0003.jpg")

    # Both export texts are kept gzipped, readable again, and backed up.
    assert sorted(x.rsplit(".", 2)[1] for x in raw) == ["md", "txt"]
    batch_doc = await mongo_db.chat_evidence_batches.find_one({"_id": first["_id"]})
    web_src = next(src for src in batch_doc["sources"] if src["kind"] == "web")
    assert read_raw_export(tmp_path / "attachments", web_src["raw_path"]) == WEB_MD
    assert await mongo_db.chat_raw_exports.count_documents({"s3_key": {"$ne": ""}}) == 2

    f = await mongo_db.chat_files.find_one({"stored": True})
    assert f["s3_key"].endswith(f"chat_evidence/{f['sha256']}")
    assert s3.objects[f["s3_key"]]["meta"]["sha256"] == f["sha256"]

    pay = await mongo_db.chat_payments.find_one({"ref": "1215AAA01"})
    assert pay["posted_by"] == "Cashier" and pay["amount"] == 70_000
    msg = await mongo_db.chat_messages.find_one({"_id": pay["first_message_id"]})
    assert msg["quote"] == {"sender": "A", "body": "T102 AAA 0712000003"}
    assert sorted(msg["sources"]) == ["android", "web"]
    photo_msg = await mongo_db.chat_messages.find_one({"files": "IMG-20261215-WA0003.jpg"})
    assert photo_msg["_id"] in f["message_ids"]

    before = await _counts(mongo_db)
    again = await _ingest(settings, mongo_db, uploads, lookback=0, client=s3)
    assert again["stats"]["messages_new"] == 0
    assert again["stats"]["payments_new"] == 0
    assert again["stats"]["bills_new"] == 0
    assert again["stats"]["files_new"] == 0
    assert again["stats"]["files_written"] == 0
    assert await _counts(mongo_db) == before
    assert await mongo_db.chat_evidence_batches.count_documents({}) == 2


async def test_lookback_keeps_previous_evening_bill_and_its_photo(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    doc = await _ingest(settings, mongo_db, [("x.zip", _android_zip())], lookback=12)
    st = doc["stats"]
    assert st["messages"] == st["messages_in_range"] + 1
    assert st["files_stored"] == 2  # 14 Dec 22:00 photo + 15 Dec photo
    late = await mongo_db.chat_bills.find_one({"trucks": "T101AAA"})
    assert late["in_range"] is False and late["amount"] == 120_000
    assert await mongo_db.chat_bills.find_one({"trucks": "T100AAA"}) is None


async def test_web_first_then_phone_merges_rows(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    await _ingest(settings, mongo_db, [("chat.md", WEB_MD.encode())], lookback=0)
    web_counts = await _counts(mongo_db)
    await _ingest(settings, mongo_db, [("phone.zip", _android_zip())], lookback=0)
    after = await _counts(mongo_db)
    # Only the phone-only messages are new; the shared ones gained a source.
    assert after["chat_messages"] == web_counts["chat_messages"] + 2
    assert after["chat_payments"] == web_counts["chat_payments"] == 1
    receipt = await mongo_db.chat_messages.find_one({"body": "receipt"})
    assert sorted(receipt["sources"]) == ["android", "web"]
    assert receipt["files"] == ["IMG-20261215-WA0003.jpg"]


async def test_failed_backup_is_retried(mongo_db, tmp_path):
    settings = _settings(tmp_path, bucket="proof-test")

    class Down(FakeS3):
        def upload_file(self, *a, **k):
            raise OSError("offline")

    doc = await _ingest(settings, mongo_db, [("x.zip", _android_zip())], lookback=0, client=Down())
    assert doc["stats"]["files_backed_up"] == 0
    s3 = FakeS3()
    assert await retry_pending_chat_file_backups(settings, mongo_db, client=s3) == 2  # photo + raw
    assert await retry_pending_chat_file_backups(settings, mongo_db, client=s3) == 0


def test_range_rules():
    with pytest.raises(IngestError, match="at most 4"):
        build_batch([("chat.md", WEB_MD.encode())], range_from="2026-12-10", range_to="2026-12-15")
    with pytest.raises(IngestError, match="before"):
        build_batch([("chat.md", WEB_MD.encode())], range_from="2026-12-15", range_to="2026-12-14")
    with pytest.raises(IngestError, match="not a WhatsApp export"):
        build_batch([("notes.pdf", b"%PDF-1.4")], range_from="2026-12-15", range_to="2026-12-15")


def test_warnings_for_missing_coverage():
    batch = build_batch(
        [("chat.md", WEB_MD.encode())], range_from="2026-12-15", range_to="2026-12-16"
    )
    assert "No messages on 2026-12-16" in batch.warnings
    assert any("ends on 2026-12-15" in w for w in batch.warnings)
    assert any("No phone export" in w for w in batch.warnings)


async def _upload(client: httpx.AsyncClient, name: str, data: bytes) -> str:
    r = await client.post("/v1/receipts/uploads", json={"filename": name, "size": len(data)})
    assert r.status_code == 201, r.text
    info = r.json()
    size = info["chunk_size"]
    for i in range(info["chunk_count"]):
        part = data[i * size : (i + 1) * size]
        r = await client.put(f"/v1/receipts/uploads/{info['upload_id']}/chunks/{i}", content=part)
        assert r.status_code == 200, r.text
    return info["upload_id"]


async def test_api_post_and_list_batches(mongo_db, tmp_path):
    settings = _settings(tmp_path)
    app = create_app(settings=settings, database=SimpleNamespace(db=mongo_db))
    app.state.settings = settings
    app.state.database = SimpleNamespace(db=mongo_db)
    app.dependency_overrides[current_user] = lambda: ACTOR
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        ids = [
            await _upload(client, "WhatsApp Chat with Petty Cash.zip", _android_zip()),
            await _upload(client, "chat.md", WEB_MD.encode()),
        ]
        r = await client.post(
            "/v1/proof/batches",
            json={
                "upload_ids": ids,
                "range_from": "2026-12-15",
                "range_to": "2026-12-15",
                "scan": False,
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["status"] == "done"
        assert body["stats"]["payments"] == 1
        assert [s["kind"] for s in body["sources"]] == ["android", "web"]

        # The staged uploads are gone once stored.
        r = await client.get(f"/v1/receipts/uploads/{ids[0]}")
        assert r.status_code == 404

        r = await client.get("/v1/proof/batches", params={"from": "2026-12-14", "to": "2026-12-15"})
        assert r.status_code == 200
        assert [b["_id"] for b in r.json()["items"]] == [body["_id"]]
        r = await client.get("/v1/proof/batches", params={"from": "2026-12-16", "to": "2026-12-17"})
        assert r.json()["items"] == []

        r = await client.post(
            "/v1/proof/batches",
            json={"upload_ids": ["nope"], "range_from": "2026-12-01", "range_to": "2026-12-15"},
        )
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "range_too_long"


# ------------------------------------------------------------ smart scan

from app.chat_evidence import scan_jobs  # noqa: E402
from app.chat_evidence.scan import ScanResult, Found  # noqa: E402


def _gepg_zip(image: bytes) -> bytes:
    lines = [
        "12/15/26, 9:00 AM - A: IMG-20261215-WA0010.jpg (file attached)",
        "GCLA fee 1,077,800 control 994380760703 pls pay",
        "12/15/26, 9:30 AM - Cashier: Malipo yamekamilika, Kiasi TSh 1,077,800 kwenda GOVERNMENT"
        " CHEMIST. Namba ya malipo: 994380760703. Ada: 2,550. Muamala: 26119565660099. 15/12/26 09:29.",
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("WhatsApp Chat with Petty Cash.txt", "\n".join(lines) + "\n")
        z.writestr("IMG-20261215-WA0010.jpg", image)
    return buf.getvalue()


def _fake_scan(calls: list):
    def fake(content: bytes, extension: str) -> ScanResult:
        calls.append(extension)
        return ScanResult(
            engine="tesseract",
            confidence=88.0,
            found=[
                Found("control_no", "994380760703", "994380760703", 0, [0.1, 0.2, 0.3, 0.05]),
                Found("amount", 1077800.0, "1,077,800.00", 0, [0.1, 0.3, 0.2, 0.05], labelled=True),
            ],
            digit_runs=["994380760703"],
        )

    return fake


async def test_files_are_scanned_once_and_checked_against_the_day(mongo_db, tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    calls: list = []
    monkeypatch.setattr(scan_jobs, "scan_file", _fake_scan(calls))
    monkeypatch.setattr(scan_jobs, "configure_tesseract", lambda: "fake")
    zip_bytes = _gepg_zip(_jpeg((200, 200, 200)))

    doc = await _ingest(settings, mongo_db, [("x.zip", zip_bytes)], lookback=0)
    assert await scan_jobs.scan_progress(mongo_db, doc["_id"]) == {
        "total": 1, "scanned": 0, "pending": 1, "failed": 0, "matched": 0, "needs_you": 0,
    }
    assert await scan_jobs.scan_pending(settings, mongo_db, batch_id=doc["_id"]) == 1
    f = await mongo_db.chat_files.find_one({"stored": True})
    assert f["scan"]["control_nos"] == ["994380760703"]
    assert f["scan"]["outcome"] == "read"
    assert f["scan_check"]["matched"] is True
    assert f["scan_check"]["control_nos"][0]["value"] == "994380760703"
    assert f["scan_check"]["amounts"][0]["value"] == 1077800.0
    assert "scan_claim" not in f

    # The same photo again (re-upload, or reposted in the group): no new scan.
    again = await _ingest(settings, mongo_db, [("x.zip", zip_bytes)], lookback=0)
    assert await scan_jobs.scan_pending(settings, mongo_db, batch_id=again["_id"]) == 0
    assert len(calls) == 1
    progress = await scan_jobs.scan_progress(mongo_db, again["_id"])
    assert progress["scanned"] == 1 and progress["matched"] == 1


async def test_files_scan_in_parallel_biggest_first(mongo_db, tmp_path, monkeypatch):
    import threading
    import time

    settings = _settings(tmp_path)
    monkeypatch.setattr(scan_jobs, "SCAN_WORKERS", 3)
    monkeypatch.setattr(scan_jobs, "configure_tesseract", lambda: "fake")
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}
    started: list[int] = []

    def slow(content: bytes, extension: str) -> ScanResult:
        with lock:
            started.append(len(content))
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.3)
        with lock:
            state["now"] -= 1
        return ScanResult(engine="tesseract", confidence=88.0)

    monkeypatch.setattr(scan_jobs, "scan_file", slow)
    lines, buf = [], io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i, pad in enumerate((10, 4000, 200, 9000, 50)):
            name = f"IMG-20261215-WA00{i + 10}.jpg"
            lines.append(f"12/15/26, 9:0{i} AM - A: {name} (file attached)")
            z.writestr(name, _jpeg((i * 40, 10, 10)) + b"\0" * pad)
        z.writestr("WhatsApp Chat with Petty Cash.txt", "\n".join(lines) + "\n")
    doc = await _ingest(settings, mongo_db, [("x.zip", buf.getvalue())], lookback=0)
    t0 = time.perf_counter()
    assert await scan_jobs.scan_pending(settings, mongo_db, batch_id=doc["_id"]) == 5
    assert time.perf_counter() - t0 < 1.3  # 5 × 0.3 s one at a time would be 1.5 s
    assert state["peak"] == 3
    # biggest files are claimed first (the 3 workers start them in any order)
    assert sorted(started[:3]) == sorted(started, reverse=True)[:3][::-1]
    assert (await scan_jobs.scan_progress(mongo_db, doc["_id"]))["pending"] == 0


async def test_unreadable_file_is_left_for_the_desk(mongo_db, tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(scan_jobs, "configure_tesseract", lambda: "fake")
    monkeypatch.setattr(
        scan_jobs, "scan_file", lambda c, e: ScanResult(engine="tesseract", confidence=20.0)
    )
    doc = await _ingest(settings, mongo_db, [("x.zip", _gepg_zip(_jpeg((1, 2, 3))))], lookback=0)
    await scan_jobs.scan_pending(settings, mongo_db)
    f = await mongo_db.chat_files.find_one({"stored": True})
    assert f["scan_check"]["needs_you"] is True
    assert f["scan_check"]["note"] == "Not read: check by hand"
    assert (await scan_jobs.scan_progress(mongo_db, doc["_id"]))["needs_you"] == 1


async def test_no_scanner_leaves_files_queued(mongo_db, tmp_path, monkeypatch):
    from app.chat_evidence.scan import ScanUnavailable

    def missing():
        raise ScanUnavailable("Tesseract OCR is not installed")

    settings = _settings(tmp_path)
    monkeypatch.setattr(scan_jobs, "configure_tesseract", missing)
    doc = await _ingest(settings, mongo_db, [("x.zip", _gepg_zip(_jpeg((1, 2, 3))))], lookback=0)
    assert await scan_jobs.scan_pending(settings, mongo_db) == 0
    assert (await scan_jobs.scan_progress(mongo_db, doc["_id"]))["pending"] == 1


async def test_stale_claim_is_taken_over(mongo_db, tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    settings = _settings(tmp_path)
    calls: list = []
    monkeypatch.setattr(scan_jobs, "scan_file", _fake_scan(calls))
    monkeypatch.setattr(scan_jobs, "configure_tesseract", lambda: "fake")
    await _ingest(settings, mongo_db, [("x.zip", _gepg_zip(_jpeg((5, 5, 5))))], lookback=0)
    now = datetime.now(timezone.utc)
    await mongo_db.chat_files.update_many(
        {}, {"$set": {"scan_claim": {"owner": "other", "until": now + timedelta(minutes=5)}}}
    )
    assert await scan_jobs.scan_pending(settings, mongo_db) == 0  # someone is on it
    await mongo_db.chat_files.update_many(
        {}, {"$set": {"scan_claim": {"owner": "dead", "until": now - timedelta(minutes=1)}}}
    )
    assert await scan_jobs.scan_pending(settings, mongo_db) == 1


async def test_api_batch_status_and_rescan(mongo_db, tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    calls: list = []
    monkeypatch.setattr(scan_jobs, "scan_file", _fake_scan(calls))
    monkeypatch.setattr(scan_jobs, "configure_tesseract", lambda: "fake")
    app = create_app(settings=settings, database=SimpleNamespace(db=mongo_db))
    app.state.settings = settings
    app.state.database = SimpleNamespace(db=mongo_db)
    app.dependency_overrides[current_user] = lambda: ACTOR
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        upload = await _upload(client, "WhatsApp Chat with Petty Cash.zip", _gepg_zip(_jpeg((9, 9, 9))))
        r = await client.post(
            "/v1/proof/batches",
            json={"upload_ids": [upload], "range_from": "2026-12-15", "range_to": "2026-12-15"},
        )
        assert r.status_code == 201, r.text
        batch_id = r.json()["_id"]
        await asyncio.gather(*list(scan_jobs._running))
        r = await client.get(f"/v1/proof/batches/{batch_id}")
        assert r.status_code == 200
        assert r.json()["scan_progress"]["matched"] == 1
        assert "available" in r.json()["scanner"]

        f = await mongo_db.chat_files.find_one({"stored": True})
        r = await client.post(f"/v1/proof/files/{f['sha256']}/rescan")
        assert r.status_code == 202
        await asyncio.gather(*list(scan_jobs._running))
        assert len(calls) == 2
        r = await client.post("/v1/proof/files/nope/rescan")
        assert r.status_code == 404
        r = await client.get("/v1/proof/batches/nope")
        assert r.status_code == 404
