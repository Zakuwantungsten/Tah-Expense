"""Background scanning of stored chat files.

A file is scanned once: its ``scan`` field on ``chat_files`` (one row per
sha256) is the cache, so the same photo uploaded again, or posted twice in
the group, is never scanned again. "Re-scan" in the context view clears the
field and queues the file.

Several API workers may run this at once: each file is claimed in MongoDB
(``scan_claim``) before it is read, and a claim older than ten minutes is
taken over (the worker died). Upload never waits for scanning.

Within one process ``SCAN_WORKERS`` files are scanned at once (each Tesseract
run limited to one thread, so they share the cores instead of fighting over
them), biggest files first so one slow photo does not hold up the end.
Measured on 15 Dec (23 files, 8 cores): 97 s one at a time, 44 s with 4.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..config import Settings
from ..receipt_storage import resolve_attachments_directory
from .scan import Candidates, ScanUnavailable, check_scan, configure_tesseract, scan_file

logger = logging.getLogger("tahmeed.chat_evidence.scan")

CLAIM_MINUTES = 10
SCANNABLE = ["jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff", "pdf", "xlsx", "xlsm"]

_OWNER = f"{socket.gethostname()}:{os.getpid()}"
_running: set[asyncio.Task] = set()
# One scan pool at a time per process; SCAN_WORKERS files at once inside it.
_locks: dict[int, asyncio.Lock] = {}


def _workers() -> int:
    raw = os.environ.get("PROOF_SCAN_WORKERS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return max(1, min(4, os.cpu_count() or 1))


SCAN_WORKERS = _workers()
if SCAN_WORKERS > 1:
    # Tesseract (OpenMP) would otherwise start a thread per core for every file.
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")


def scanner_status() -> dict[str, Any]:
    try:
        path = configure_tesseract()
    except ScanUnavailable as exc:
        return {"available": False, "reason": str(exc)}
    return {"available": True, "tesseract": path}


def _pending_filter(now: datetime, batch_id: str | None) -> dict[str, Any]:
    query: dict[str, Any] = {
        "stored": True,
        "scan": None,
        "extension": {"$in": [f".{e}" for e in SCANNABLE] + SCANNABLE},
        "$or": [
            {"scan_claim": None},
            {"scan_claim.until": {"$lte": now}},
        ],
    }
    if batch_id:
        query["batch_ids"] = batch_id
    return query


async def _claim(db: Any, batch_id: str | None) -> dict[str, Any] | None:
    now = datetime.now(timezone.utc)
    return await db.chat_files.find_one_and_update(
        _pending_filter(now, batch_id),
        {
            "$set": {
                "scan_claim": {
                    "owner": f"{_OWNER}:{uuid.uuid4().hex[:8]}",
                    "until": now + timedelta(minutes=CLAIM_MINUTES),
                }
            }
        },
        sort=[("size", -1), ("created_at", 1)],  # slowest (biggest) first
    )


async def day_candidates(db: Any, day: str) -> Candidates:
    """Control numbers, amounts and trucks of the day's payments and bills (±1 day)."""
    d = date.fromisoformat(day)
    days = [(d + timedelta(days=k)).isoformat() for k in (-1, 0, 1)]
    cands = Candidates()
    async for p in db.chat_payments.find(
        {"day": {"$in": days}}, {"control_no": 1, "amount": 1, "trucks_in_message": 1}
    ):
        cands.add(
            amount=p.get("amount"),
            controls=[p.get("control_no")],
            trucks=p.get("trucks_in_message") or [],
        )
    async for b in db.chat_bills.find(
        {"day": {"$in": days}}, {"controls": 1, "amount": 1, "unit": 1, "trucks": 1}
    ):
        cands.add(amount=b.get("amount"), controls=b.get("controls") or [], trucks=b.get("trucks") or [])
        if b.get("unit"):
            cands.add(amount=b.get("unit"), trucks=b.get("trucks") or [])
    return cands


async def scan_one(db: Any, base: Path, doc: dict[str, Any]) -> dict[str, Any]:
    """Scan one claimed file and store the result. Returns the scan document."""
    path = base / doc["path"]
    try:
        content = await asyncio.to_thread(path.read_bytes)
    except OSError as exc:
        result = {
            "engine": "none",
            "error": f"file not readable: {exc}"[:300],
            "outcome": "failed",
        }
    else:
        scanned = await asyncio.to_thread(scan_file, content, doc.get("extension") or "")
        result = scanned.to_doc()
    result["scanned_at"] = datetime.now(timezone.utc)
    check = check_scan(result, await day_candidates(db, doc["day"]))
    await db.chat_files.update_one(
        {"_id": doc["_id"]},
        {"$set": {"scan": result, "scan_check": check},
         "$unset": {"scan_claim": "", "search_v": ""}},  # re-keyed for search
    )
    return result


async def scan_pending(
    settings: Settings,
    db: Any,
    *,
    batch_id: str | None = None,
    limit: int | None = None,
) -> int:
    """Scan queued files, ``SCAN_WORKERS`` at once per process. Returns how many."""
    lock = _locks.setdefault(id(asyncio.get_running_loop()), asyncio.Lock())
    try:
        await asyncio.to_thread(configure_tesseract)
    except ScanUnavailable as exc:
        logger.warning("chat file scan skipped: %s", exc)
        return 0
    base = await resolve_attachments_directory(settings, db)
    done = 0
    stop = False

    async def worker() -> None:
        nonlocal done, stop
        while not stop and (limit is None or done < limit):
            doc = await _claim(db, batch_id)
            if doc is None:
                return
            done += 1
            try:
                await scan_one(db, base, doc)
            except ScanUnavailable as exc:
                await db.chat_files.update_one({"_id": doc["_id"]}, {"$unset": {"scan_claim": ""}})
                done -= 1
                stop = True
                logger.warning("chat file scan stopped: %s", exc)
                return
            except Exception:
                logger.exception("chat file scan failed for %s", doc.get("sha256"))
                await db.chat_files.update_one(
                    {"_id": doc["_id"]},
                    {
                        "$set": {
                            "scan": {
                                "engine": "none",
                                "error": "scan crashed",
                                "outcome": "failed",
                                "scanned_at": datetime.now(timezone.utc),
                            },
                            "scan_check": {
                                "matched": False,
                                "outcome": "failed",
                                "needs_you": True,
                                "note": "Could not open: check by hand",
                            },
                        },
                        "$unset": {"scan_claim": ""},
                    },
                )

    async with lock:
        n = SCAN_WORKERS if limit is None else max(1, min(SCAN_WORKERS, limit))
        await asyncio.gather(*(worker() for _ in range(n)))
    return done


def start_background_scan(settings: Settings, db: Any, *, batch_id: str | None = None) -> None:
    """Scan after the response is sent; the task is kept alive until done."""
    task = asyncio.get_running_loop().create_task(
        scan_pending(settings, db, batch_id=batch_id)
    )
    _running.add(task)
    task.add_done_callback(_running.discard)


async def scan_progress(db: Any, batch_id: str) -> dict[str, Any]:
    files = db.chat_files.find(
        {"batch_ids": batch_id, "stored": True},
        {"extension": 1, "scan.engine": 1, "scan.error": 1, "scan_check": 1},
    )
    total = scanned = failed = matched = needs_you = 0
    async for f in files:
        ext = (f.get("extension") or "").lstrip(".").lower()
        if ext not in SCANNABLE:
            continue
        total += 1
        scan = f.get("scan")
        if scan is None:
            continue
        scanned += 1
        if scan.get("error"):
            failed += 1
        check = f.get("scan_check") or {}
        if check.get("matched"):
            matched += 1
        if check.get("needs_you", bool(scan.get("error"))):
            needs_you += 1
    return {
        "total": total,
        "scanned": scanned,
        "pending": total - scanned,
        "failed": failed,
        "matched": matched,
        "needs_you": needs_you,  # unclear or unread: left for the desk
    }
