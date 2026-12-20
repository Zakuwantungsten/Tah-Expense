"""Save a parsed batch: files on the attachments disk, rows in MongoDB.

Every write is an upsert on a natural key, so uploading the same exports
again adds nothing:

* ``chat_messages``  ``msg_key``  (sender + minute + words + occurrence)
* ``chat_files``     ``sha256``   (bytes after the usual upload clean-up)
* ``chat_payments``  ``ref``      (provider reference, or NOREF-<hash>)
* ``chat_bills``     ``message_id``

A later upload only adds to a row: a web export brings reply quotes to
messages first seen in a phone export, a phone export brings file names to
messages first seen in a web export.

Files live at ``<attachments root>/chat_evidence/YYYY/MM/DD/<sha256>_<name>``
and are copied to the backup bucket the same way receipt files are.

The export text itself is kept too, gzipped once per content
(``chat_evidence/raw/<sha256>.<md|txt>.gz``, row in ``chat_raw_exports``), so
a newer parser can read an old day again.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import logging
import os
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pymongo import ASCENDING, DESCENDING, IndexModel, UpdateOne

from ..config import Settings
from ..receipt_backup import upload_receipt_file
from ..receipt_storage import resolve_attachments_directory
from ..receipt_upload_security import UploadSecurityError, validate_receipt_upload
from . import PARSER_VERSION
from .ingest import MAX_MEDIA_BYTES, MAX_MEDIA_TOTAL_BYTES, IngestError, ParsedBatch, _read_entry
from .textnorm import local_to_utc

logger = logging.getLogger("tahmeed.chat_evidence")

STORE_DIR = "chat_evidence"
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_indexes_ready = False


async def ensure_indexes(db: Any) -> None:
    """Create the collections' indexes once per process (also run by migrate)."""
    global _indexes_ready
    if _indexes_ready:
        return
    await create_chat_evidence_indexes(db)
    _indexes_ready = True


async def create_chat_evidence_indexes(db: Any) -> None:
    from .search import ensure_search_indexes

    await ensure_search_indexes(db)
    await db.chat_messages.create_indexes(
        [
            IndexModel([("msg_key", ASCENDING)], unique=True, name="uniq_msg_key"),
            IndexModel([("day", ASCENDING), ("ts", ASCENDING)], name="day_ts"),
            IndexModel([("batch_ids", ASCENDING)], name="batch_ids"),
        ]
    )
    await db.chat_files.create_indexes(
        [
            IndexModel([("sha256", ASCENDING)], unique=True, name="uniq_sha256"),
            IndexModel([("message_ids", ASCENDING)], name="message_ids"),
            IndexModel([("day", ASCENDING)], name="day"),
        ]
    )
    await db.chat_payments.create_indexes(
        [
            IndexModel([("ref", ASCENDING)], unique=True, name="uniq_ref"),
            IndexModel([("day", ASCENDING), ("posted_at", ASCENDING)], name="day_posted"),
            IndexModel([("message_ids", ASCENDING)], name="message_ids"),
            IndexModel([("control_no", ASCENDING)], name="control_no", sparse=True),
        ]
    )
    await db.chat_bills.create_indexes(
        [
            IndexModel([("message_id", ASCENDING)], unique=True, name="uniq_message_id"),
            IndexModel([("day", ASCENDING), ("posted_at", ASCENDING)], name="day_posted"),
            IndexModel([("trucks", ASCENDING)], name="trucks"),
        ]
    )
    await db.chat_paid_sheets.create_indexes(
        [IndexModel([("day_from", ASCENDING), ("day_to", ASCENDING)], name="days")]
    )
    await db.chat_raw_exports.create_indexes(
        [IndexModel([("s3_key", ASCENDING)], name="s3_key")]
    )
    await db.proof_reports.create_indexes(
        [
            IndexModel([("range_from", ASCENDING), ("range_to", ASCENDING)], name="range"),
            IndexModel([("sha256", ASCENDING)], name="sha256"),
        ]
    )
    await db.chat_evidence_batches.create_indexes(
        [
            IndexModel(
                [("range_from", ASCENDING), ("range_to", ASCENDING)], name="range"
            ),
            IndexModel([("uploaded_at", DESCENDING)], name="uploaded_at"),
        ]
    )


@dataclass
class FileBlob:
    name: str
    day: str
    sha256: str = ""
    size: int = 0
    content_type: str = ""
    extension: str = ""
    content: bytes = b""
    status: str = "stored"  # "stored" | "missing" | "rejected" | "too_large"
    reason: str = ""


def _day_of_files(batch: ParsedBatch) -> dict[str, str]:
    days: dict[str, str] = {}
    for pm in batch.messages:
        for name in pm.message.files:
            days.setdefault(name, pm.message.day)
    return days


def read_files(batch: ParsedBatch) -> list[FileBlob]:
    """The files the kept messages point at, read from the phone export."""
    out: list[FileBlob] = []
    total = 0
    for name, day in _day_of_files(batch).items():
        blob = FileBlob(name=name, day=day)
        entry = batch.media_entry(name)
        if entry is None:
            blob.status, blob.reason = "missing", "not in the phone export"
            out.append(blob)
            continue
        archive, info = entry
        if info.file_size > MAX_MEDIA_BYTES or total + info.file_size > MAX_MEDIA_TOTAL_BYTES:
            blob.status, blob.reason = "too_large", f"{info.file_size} bytes"
            blob.size = info.file_size
            out.append(blob)
            continue
        try:
            raw = _read_entry(archive, info, MAX_MEDIA_BYTES)
        except IngestError as exc:
            blob.status, blob.reason = "too_large", str(exc)
            out.append(blob)
            continue
        total += len(raw)
        try:
            checked = validate_receipt_upload(name, raw)
        except UploadSecurityError as exc:
            # Videos and voice notes are not kept; the message still is.
            blob.status, blob.reason = "rejected", str(exc)
            blob.size = len(raw)
            blob.sha256 = hashlib.sha256(raw).hexdigest()
            out.append(blob)
            continue
        blob.content = checked["content"]
        blob.size = checked["size"]
        blob.content_type = checked["content_type"]
        blob.extension = checked["extension"]
        blob.sha256 = hashlib.sha256(blob.content).hexdigest()
        out.append(blob)
    return out


def relative_path(blob: FileBlob) -> str:
    y, m, d = blob.day.split("-")
    safe = _SAFE.sub("_", blob.name).strip("._")[:80] or "file"
    return f"{STORE_DIR}/{y}/{m}/{d}/{blob.sha256}_{safe}"


def write_blob(base: Path, rel: str, content: bytes) -> bool:
    """Write once: stage next to the target, then rename. ``False`` if present."""
    target = base / rel
    if target.is_file() and target.stat().st_size == len(content):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f".{uuid.uuid4().hex}.part")
    try:
        with staged.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, target)
    finally:
        if staged.exists():
            staged.unlink(missing_ok=True)
    return True


def keep_raw_exports(base: Path, batch: ParsedBatch) -> list[dict[str, Any]]:
    """Write each export's text gzipped (once per content); one entry per source."""
    out = []
    for src in batch.sources:
        data = src.text.encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        ext = "md" if src.kind == "web" else "txt"
        rel = f"{STORE_DIR}/raw/{sha[:2]}/{sha}.{ext}.gz"
        if not (base / rel).is_file():
            write_blob(base, rel, gzip.compress(data, compresslevel=6, mtime=0))
        out.append({"raw_sha256": sha, "raw_path": rel, "raw_size": len(data), "kind": src.kind,
                    "filename": src.filename})
    return out


def read_raw_export(base: Path, rel: str) -> str:
    return gzip.decompress((base / rel).read_bytes()).decode("utf-8")


def chat_file_object_id(sha256: str) -> str:
    return f"{STORE_DIR}/{sha256}"


def _utc(local: datetime | None) -> datetime | None:
    return local_to_utc(local) if local is not None else None


async def save_batch(
    settings: Settings,
    db: Any,
    batch: ParsedBatch,
    *,
    actor: dict[str, Any],
    s3_client: Any | None = None,
) -> dict[str, Any]:
    """Store ``batch`` and return the batch document (with counts)."""
    await ensure_indexes(db)
    base = await resolve_attachments_directory(settings, db)
    now = datetime.now(timezone.utc)
    batch_id = uuid.uuid4().hex
    raws = await asyncio.to_thread(keep_raw_exports, base, batch)
    for raw in raws:
        await db.chat_raw_exports.update_one(
            {"_id": raw["raw_sha256"]},
            {
                "$setOnInsert": {
                    "path": raw["raw_path"], "kind": raw["kind"], "size": raw["raw_size"],
                    "filename": raw["filename"], "s3_key": "", "created_at": now,
                },
                "$addToSet": {"batch_ids": batch_id},
            },
            upsert=True,
        )
    batch_doc: dict[str, Any] = {
        "_id": batch_id,
        "range_from": batch.range_from,
        "range_to": batch.range_to,
        "lookback_hours": batch.lookback_hours,
        "uploaded_at": now,
        "uploaded_by": str(actor.get("_id") or ""),
        "uploaded_by_name": actor.get("full_name") or actor.get("username") or "",
        "sources": [
            {**s.summary(), "raw_sha256": raw["raw_sha256"], "raw_path": raw["raw_path"]}
            for s, raw in zip(batch.sources, raws)
        ],
        "warnings": list(batch.warnings),
        "parser_version": PARSER_VERSION,
        "status": "running",
    }
    await db.chat_evidence_batches.insert_one(batch_doc)
    try:
        stats = await _save(settings, db, batch, base, batch_id, now, s3_client)
    except Exception as exc:
        await db.chat_evidence_batches.update_one(
            {"_id": batch_id},
            {"$set": {"status": "failed", "error": str(exc)[:500]}},
        )
        raise
    await db.chat_evidence_batches.update_one(
        {"_id": batch_id}, {"$set": {"status": "done", "stats": stats}}
    )
    batch_doc.update(status="done", stats=stats)
    return batch_doc


def payment_doc(p: Any, *, day: str, posted_at: datetime, posted_by: str, message_id: Any,
                in_range: bool, now: datetime) -> dict[str, Any]:
    """The ``chat_payments`` fields of one parsed confirmation."""
    row = asdict(p)
    row.pop("start")
    row.pop("end")
    row["txn_time"] = _utc(p.txn_time)
    row.update(
        day=day,
        posted_at=posted_at,
        posted_by=posted_by,
        first_message_id=message_id,
        in_range=in_range,
        created_at=now,
        parser_version=PARSER_VERSION,
    )
    return row


async def _save(
    settings: Settings,
    db: Any,
    batch: ParsedBatch,
    base: Path,
    batch_id: str,
    now: datetime,
    s3_client: Any | None,
) -> dict[str, Any]:
    blobs = await asyncio.to_thread(read_files, batch)

    # 1. Files on disk first: a file row never points at a missing file.
    files_written = 0
    for blob in blobs:
        if blob.status == "stored":
            if await asyncio.to_thread(write_blob, base, relative_path(blob), blob.content):
                files_written += 1

    # 2. Messages.
    ops = []
    for pm in batch.messages:
        m = pm.message
        ops.append(
            UpdateOne(
                {"msg_key": m.msg_key},
                {
                    "$setOnInsert": {
                        "msg_key": m.msg_key,
                        "ts": local_to_utc(m.local_dt),
                        "day": m.day,
                        "local_time": m.local_dt.strftime("%H:%M"),
                        "sender": m.sender,
                        "body": m.body,
                        "media_omitted": m.media_omitted,
                        "edited": m.edited,
                        "deleted": m.deleted,
                        "kind": pm.kind,
                        "unread_confirmations": pm.missed,
                        "first_batch_id": batch_id,
                        "created_at": now,
                        "parser_version": PARSER_VERSION,
                    },
                    "$addToSet": {
                        "batch_ids": batch_id,
                        "sources": {"$each": sorted(m.sources)},
                        "files": {"$each": list(m.files)},
                    },
                },
                upsert=True,
            )
        )
    new_messages = 0
    if ops:
        result = await db.chat_messages.bulk_write(ops, ordered=False)
        new_messages = result.upserted_count
    quote_ops = [
        UpdateOne(
            {"msg_key": pm.message.msg_key, "quote": {"$in": [None]}},
            {"$set": {"quote": pm.message.quote}},
        )
        for pm in batch.messages
        if pm.message.quote
    ]
    if quote_ops:
        await db.chat_messages.bulk_write(quote_ops, ordered=False)
    ids: dict[str, Any] = {}
    keys = [pm.message.msg_key for pm in batch.messages]
    for start in range(0, len(keys), 5000):
        cursor = db.chat_messages.find(
            {"msg_key": {"$in": keys[start : start + 5000]}}, {"_id": 1, "msg_key": 1}
        )
        async for doc in cursor:
            ids[doc["msg_key"]] = doc["_id"]

    # 3. File rows.
    file_ops = []
    for blob in blobs:
        if not blob.sha256:
            continue
        msg_ids = [
            ids[pm.message.msg_key]
            for pm in batch.messages
            if blob.name in pm.message.files and pm.message.msg_key in ids
        ]
        insert = {
            "sha256": blob.sha256,
            "name": blob.name,
            "day": blob.day,
            "size": blob.size,
            "content_type": blob.content_type or None,
            "extension": blob.extension or None,
            "stored": blob.status == "stored",
            "status": blob.status,
            "reason": blob.reason or None,
            "path": relative_path(blob) if blob.status == "stored" else None,
            "s3_key": "",
            "scan": None,
            "created_at": now,
        }
        file_ops.append(
            UpdateOne(
                {"sha256": blob.sha256},
                {
                    "$setOnInsert": insert,
                    "$addToSet": {
                        "names": blob.name,
                        "message_ids": {"$each": msg_ids},
                        "batch_ids": batch_id,
                    },
                },
                upsert=True,
            )
        )
    new_files = 0
    if file_ops:
        new_files = (await db.chat_files.bulk_write(file_ops, ordered=False)).upserted_count

    # 4. Payments and bills.
    pay_ops = []
    bill_ops = []
    for pm in batch.messages:
        mid = ids.get(pm.message.msg_key)
        if mid is None:
            continue
        posted_at = local_to_utc(pm.message.local_dt)
        for p in pm.payments:
            row = payment_doc(p, day=pm.message.day, posted_at=posted_at, posted_by=pm.message.sender,
                              message_id=mid, in_range=pm.in_range, now=now)
            pay_ops.append(
                UpdateOne(
                    {"ref": p.ref},
                    {
                        "$setOnInsert": row,
                        "$addToSet": {"message_ids": mid, "batch_ids": batch_id},
                    },
                    upsert=True,
                )
            )
        if pm.bill is not None:
            row = asdict(pm.bill)
            row.update(
                message_id=mid,
                day=pm.message.day,
                posted_at=posted_at,
                posted_by=pm.message.sender,
                in_range=pm.in_range,
                created_at=now,
                parser_version=PARSER_VERSION,
            )
            bill_ops.append(
                UpdateOne(
                    {"message_id": mid},
                    {"$setOnInsert": row, "$addToSet": {"batch_ids": batch_id}},
                    upsert=True,
                )
            )
    new_payments = (
        (await db.chat_payments.bulk_write(pay_ops, ordered=False)).upserted_count if pay_ops else 0
    )
    new_bills = (
        (await db.chat_bills.bulk_write(bill_ops, ordered=False)).upserted_count if bill_ops else 0
    )

    # 5. Backup copies of new files (failures are retried by the scheduler).
    backed_up = 0
    if settings.backup_s3_bucket:
        for blob in blobs:
            if blob.status != "stored":
                continue
            backed_up += await _backup_one(settings, db, base, blob.sha256, client=s3_client)
        raw_cursor = db.chat_raw_exports.find(
            {"batch_ids": batch_id, "s3_key": {"$in": [None, ""]}}, {"path": 1}
        )
        async for doc in raw_cursor:
            await _backup_raw(settings, db, base, doc, client=s3_client)

    in_range =[pm for pm in batch.messages if pm.in_range]
    in_range_payments = [p for pm in in_range for p in pm.payments]
    return {
        "messages": len(batch.messages),
        "messages_in_range": len(in_range),
        "messages_new": new_messages,
        "payments": len({p.ref for p in in_range_payments}),
        "payments_new": new_payments,
        "paid_total": sum({p.ref: p.amount for p in in_range_payments}.values()),
        "fees_total": sum({p.ref: p.fee for p in in_range_payments}.values()),
        "bills": sum(1 for pm in in_range if pm.bill is not None),
        "bills_new": new_bills,
        "failed_notices": sum(1 for pm in in_range if pm.kind == "failed"),
        "unread_confirmations": sum(pm.missed for pm in in_range),
        "files_referenced": len(blobs),
        "files_stored": sum(1 for b in blobs if b.status == "stored"),
        "files_written": files_written,
        "files_new": new_files,
        "files_missing": sum(1 for b in blobs if b.status == "missing"),
        "files_rejected": sum(1 for b in blobs if b.status in {"rejected", "too_large"}),
        "files_backed_up": backed_up,
    }


async def _backup_one(
    settings: Settings, db: Any, base: Path, sha256: str, *, client: Any | None = None
) -> int:
    doc = await db.chat_files.find_one({"sha256": sha256}, {"path": 1, "s3_key": 1})
    if not doc or doc.get("s3_key") or not doc.get("path"):
        return 0
    path = base / doc["path"]
    if not path.is_file():
        return 0
    try:
        key = await upload_receipt_file(
            settings,
            path=path,
            file_id=chat_file_object_id(sha256),
            checksum=sha256,
            client=client,
        )
    except Exception:
        logger.warning("chat file backup failed for %s; will retry", sha256, exc_info=True)
        return 0
    if not key:
        return 0
    await db.chat_files.update_one(
        {"sha256": sha256}, {"$set": {"s3_key": key, "backed_up_at": datetime.now(timezone.utc)}}
    )
    return 1


async def retry_pending_chat_file_backups(
    settings: Settings,
    db: Any,
    *,
    client: Any | None = None,
    limit: int | None = 40,
) -> int:
    """Upload stored chat files that still have no backup key."""
    if not settings.backup_s3_bucket:
        return 0
    base = await resolve_attachments_directory(settings, db)
    uploaded = 0
    cursor = db.chat_files.find(
        {"stored": True, "s3_key": {"$in": [None, ""]}}, {"sha256": 1}
    )
    if limit is not None:
        cursor = cursor.limit(limit)
    async for doc in cursor:
        uploaded += await _backup_one(settings, db, base, doc["sha256"], client=client)
    raw_cursor = db.chat_raw_exports.find({"s3_key": {"$in": [None, ""]}}, {"path": 1})
    if limit is not None:
        raw_cursor = raw_cursor.limit(limit)
    async for doc in raw_cursor:
        uploaded += await _backup_raw(settings, db, base, doc, client=client)
    return uploaded


async def _backup_raw(
    settings: Settings, db: Any, base: Path, doc: dict[str, Any], *, client: Any | None = None
) -> int:
    path = base / doc["path"]
    if not path.is_file():
        return 0
    sha = await asyncio.to_thread(lambda: hashlib.sha256(path.read_bytes()).hexdigest())
    try:
        key = await upload_receipt_file(
            settings, path=path, file_id=f"{STORE_DIR}/raw/{doc['_id']}", checksum=sha,
            client=client,
        )
    except Exception:
        logger.warning("raw export backup failed for %s; will retry", doc["_id"], exc_info=True)
        return 0
    if not key:
        return 0
    await db.chat_raw_exports.update_one(
        {"_id": doc["_id"]}, {"$set": {"s3_key": key, "backed_up_at": datetime.now(timezone.utc)}}
    )
    return 1


__all__ = [
    "create_chat_evidence_indexes",
    "ensure_indexes",
    "keep_raw_exports",
    "read_raw_export",
    "retry_pending_chat_file_backups",
    "save_batch",
]
