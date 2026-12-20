"""Payment proof: WhatsApp exports for a register range.

``POST /v1/proof/batches`` takes finished chunked uploads (``/v1/receipts/uploads``)
holding the web export and/or the phone export, parses them, keeps the
messages of the range (plus a look-back for bills posted before it), stores
the files they carry and returns the counts.

Manual work of the desk (Phase 5, ``manual.py``): ``POST /v1/proof/links``,
``/unlink``, ``/statuses``, ``/reopen``; ``GET /v1/proof/history`` and
``/payments/{ref}/candidates`` (rows suggested for a payment).

``POST /v1/proof/reports`` keeps a MATUMIZI report Excel for a range;
``GET /v1/proof/analysis`` compares the chat with the register (or a kept
report); the message, transaction and file endpoints feed the context view.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .audit_ops import record_operation_event
from .chat_evidence import manual, money_in, paid_sheet
from .chat_evidence import search as proof_search
from .chat_evidence.pack import PackInput, build_pdf, fmt_range, thumbnail
from .chat_evidence.analysis import PAID_SHEETS, analyse, analyse_rows, load_paid_sheets, register_day
from .chat_evidence.linker import QUOTE_SIMILARITY, _ratio
from .chat_evidence.payment_parsers import extract_payments
from .chat_evidence.register_match import _words
from .chat_evidence.textnorm import squash
from .chat_evidence.ingest import IngestError, build_batch, check_range
from .chat_evidence.report import (
    READER_VERSION,
    ReportError,
    apply_fixes,
    parse_report,
    report_money_in,
    report_rows,
    sheet_days,
    summarise,
)
from .chat_evidence.scan_jobs import scan_progress, scanner_status, start_background_scan
from .chat_evidence.store import STORE_DIR, ensure_indexes, save_batch, write_blob
from .chunked_upload_ops import ChunkedUploadError, discard_sessions, read_completed_uploads
from .dependencies import require_roles
from .errors import ApiError
from .receipt_storage import resolve_attachments_directory
from .serialization import json_safe

proof = APIRouter(prefix="/proof", tags=["proof"])

# Proof is for the accountant's desk only (D13).
DeskActor = Annotated[dict[str, Any], Depends(require_roles("admin", "accountant"))]


class ProofBatchCreate(BaseModel):
    upload_ids: list[str] = Field(min_length=1, max_length=8)
    range_from: str
    range_to: str
    lookback_hours: int = Field(default=24, ge=0, le=72)
    scan: bool = True  # "Scan images & PDFs" in the upload dialog


def _owner(actor: dict[str, Any]) -> str:
    return str(actor.get("_id") or actor.get("username") or "")


@proof.post("/batches", status_code=status.HTTP_201_CREATED)
async def post_proof_batch(
    body: ProofBatchCreate, request: Request, actor: DeskActor
) -> dict[str, Any]:
    settings = request.app.state.settings
    db = request.app.state.database.db
    base = await resolve_attachments_directory(settings, db)
    try:
        check_range(body.range_from, body.range_to, body.lookback_hours)
    except IngestError as exc:
        raise ApiError(422, exc.code, str(exc)) from None
    try:
        uploads = await asyncio.to_thread(
            read_completed_uploads, base, body.upload_ids, owner=_owner(actor)
        )
    except ChunkedUploadError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from None
    try:
        batch = await asyncio.to_thread(
            build_batch,
            uploads,
            range_from=body.range_from,
            range_to=body.range_to,
            lookback_hours=body.lookback_hours,
        )
    except IngestError as exc:
        raise ApiError(422, exc.code, str(exc)) from None
    del uploads
    try:
        doc = await save_batch(settings, db, batch, actor=actor)
    finally:
        batch.close()
    await asyncio.to_thread(discard_sessions, base, body.upload_ids, owner=_owner(actor))
    await record_operation_event(
        db,
        actor=actor,
        action="proof.batch_import",
        request=request,
        entity_type="chat_evidence_batch",
        entity_ids=[doc["_id"]],
        details={
            "range_from": body.range_from,
            "range_to": body.range_to,
            "stats": doc.get("stats"),
        },
    )
    if body.scan:
        start_background_scan(settings, db, batch_id=doc["_id"])
    doc["scan_progress"] = await scan_progress(db, doc["_id"])
    return json_safe(doc)


@proof.get("/batches/{batch_id}")
async def get_proof_batch(batch_id: str, request: Request, actor: DeskActor) -> dict[str, Any]:
    """One batch with its scan progress (polled by the upload dialog)."""
    del actor
    db = request.app.state.database.db
    doc = await db.chat_evidence_batches.find_one({"_id": batch_id})
    if doc is None:
        raise ApiError(404, "not_found", "No such upload")
    doc["scan_progress"] = await scan_progress(db, batch_id)
    doc["scanner"] = await asyncio.to_thread(scanner_status)
    return json_safe(doc)


@proof.post("/files/{sha256}/rescan", status_code=status.HTTP_202_ACCEPTED)
async def rescan_proof_file(sha256: str, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Forget a file's scan and scan it again (context view "Re-scan")."""
    settings = request.app.state.settings
    db = request.app.state.database.db
    result = await db.chat_files.update_one(
        {"sha256": sha256, "stored": True},
        {"$set": {"scan": None, "scan_check": None}, "$unset": {"scan_claim": ""}},
    )
    if result.matched_count == 0:
        raise ApiError(404, "not_found", "No such file")
    await record_operation_event(
        db,
        actor=actor,
        action="proof.file_rescan",
        request=request,
        entity_type="chat_file",
        entity_ids=[sha256],
    )
    start_background_scan(settings, db)
    return {"queued": True}


@proof.get("/batches")
async def list_proof_batches(
    request: Request,
    actor: DeskActor,
    range_from: Annotated[str, Query(alias="from")],
    range_to: Annotated[str, Query(alias="to")],
) -> dict[str, Any]:
    """Batches whose range overlaps ``from..to``, newest first."""
    del actor
    db = request.app.state.database.db
    cursor = (
        db.chat_evidence_batches.find(
            {"range_from": {"$lte": range_to}, "range_to": {"$gte": range_from}}
        )
        .sort("uploaded_at", -1)
        .limit(100)
    )
    items = [json_safe(doc) async for doc in cursor]
    return {"items": items}


# ------------------------------------------------------------ report Excel


class ReportFix(BaseModel):
    """The desk's choice on a problem line of a report (no date / no description)."""
    line: int
    skip: bool = False
    description: str = Field(default="", max_length=500)
    day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class ProofReportCreate(BaseModel):
    upload_id: str
    range_from: str
    range_to: str
    fixes: list[ReportFix] = Field(default_factory=list, max_length=5000)


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_INLINE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif", "application/pdf"}
_CONTEXT_MAX = 50


def _range(range_from: str, range_to: str) -> tuple[date, date]:
    try:
        return check_range(range_from, range_to, 0)
    except IngestError as exc:
        raise ApiError(422, exc.code, str(exc)) from None


def _report_sheets(report: dict[str, Any], sheet_from: str | None, sheet_to: str | None,
                   range_from: str, range_to: str) -> tuple[date, date]:
    """Reconciled days of a report analysis: every line of the report,
    whatever its date, unless the caller names the days."""
    if sheet_from:
        return _range(sheet_from, sheet_to or sheet_from)
    days = sorted(set(sheet_days(report.get("rows") or []).values()))
    if days:
        return date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    return _range(report.get("range_from") or range_from, report.get("range_to") or range_to)


async def _read_report(content: bytes, filename: str, fixes: list[dict[str, Any]]) -> Any:
    try:
        parsed = await asyncio.to_thread(parse_report, content, filename)
    except ReportError as exc:
        raise ApiError(422, exc.code, str(exc)) from None
    return apply_fixes(parsed, fixes)


def _report_in_range(summary: dict[str, Any], range_from: str, range_to: str) -> None:
    if not summary["rows_in_range"]:
        raise ApiError(
            422, "report_out_of_range",
            f"The report has no lines between {range_from} and {range_to}"
            + (f" (it covers {summary['days'][0]} to {summary['days'][-1]})" if summary["days"] else ""),
        )


@proof.post("/reports/preview")
async def preview_proof_report(body: ProofReportCreate, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Read an uploaded report without keeping it: its summary and the lines
    to fix or skip (no date / no description), shown before it is kept."""
    start, end = _range(body.range_from, body.range_to)
    base = await resolve_attachments_directory(request.app.state.settings, request.app.state.database.db)
    try:
        ((filename, content),) = await asyncio.to_thread(
            read_completed_uploads, base, [body.upload_id], owner=_owner(actor)
        )
    except ChunkedUploadError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from None
    parsed = await _read_report(content, filename, [])
    summary = summarise(parsed, start, end)
    _report_in_range(summary, body.range_from, body.range_to)
    return json_safe({"filename": filename, "summary": summary, "problems": parsed.problems})


@proof.post("/reports", status_code=status.HTTP_201_CREATED)
async def post_proof_report(
    body: ProofReportCreate, request: Request, actor: DeskActor
) -> dict[str, Any]:
    """Keep a cashier's MATUMIZI report for a range (upload dialog, optional file)."""
    settings = request.app.state.settings
    db = request.app.state.database.db
    start, end = _range(body.range_from, body.range_to)
    base = await resolve_attachments_directory(settings, db)
    try:
        ((filename, content),) = await asyncio.to_thread(
            read_completed_uploads, base, [body.upload_id], owner=_owner(actor)
        )
    except ChunkedUploadError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from None
    fixes = [f.model_dump() for f in body.fixes]
    parsed = await _read_report(content, filename, fixes)
    summary = summarise(parsed, start, end)
    _report_in_range(summary, body.range_from, body.range_to)
    sha = hashlib.sha256(content).hexdigest()
    safe = _SAFE_NAME.sub("_", filename).strip("._")[:80] or "report.xlsx"
    rel = f"{STORE_DIR}/reports/{sha[:2]}/{sha}_{safe}"
    await asyncio.to_thread(write_blob, base, rel, content)
    await ensure_indexes(db)
    doc = {
        "_id": uuid.uuid4().hex,
        "sha256": sha,
        "filename": filename,
        "path": rel,
        "range_from": body.range_from,
        "range_to": body.range_to,
        "uploaded_at": datetime.now(timezone.utc),
        "uploaded_by": _owner(actor),
        "uploaded_by_name": actor.get("full_name") or actor.get("username") or "",
        "summary": summary,
        "rows": parsed.rows,
        "fixes": fixes,
        "reader": READER_VERSION,
    }
    await db.proof_reports.insert_one(doc)
    await asyncio.to_thread(discard_sessions, base, [body.upload_id], owner=_owner(actor))
    await record_operation_event(
        db, actor=actor, action="proof.report_import", request=request,
        entity_type="proof_report", entity_ids=[doc["_id"]],
        details={"filename": filename, "range_from": body.range_from,
                 "range_to": body.range_to, "summary": summary},
    )
    doc.pop("rows")
    return json_safe(doc)


@proof.get("/reports")
async def list_proof_reports(
    request: Request,
    actor: DeskActor,
    range_from: Annotated[str, Query(alias="from")],
    range_to: Annotated[str, Query(alias="to")],
) -> dict[str, Any]:
    del actor
    db = request.app.state.database.db
    cursor = (
        db.proof_reports.find(
            {"range_from": {"$lte": range_to}, "range_to": {"$gte": range_from}}, {"rows": 0}
        )
        .sort("uploaded_at", -1)
        .limit(50)
    )
    return {"items": [json_safe(doc) async for doc in cursor]}


# ------------------------------------------------------------ analysis


@proof.get("/analysis")
async def get_proof_analysis(
    request: Request,
    actor: DeskActor,
    range_from: Annotated[str, Query(alias="from")],
    range_to: Annotated[str, Query(alias="to")],
    report_id: str | None = None,
    sheet_from: str | None = None,
    sheet_to: str | None = None,
) -> dict[str, Any]:
    """Totals, links and checks: chat of ``from..to`` (the WhatsApp export,
    at most 4 days) against the register rows of the reconciled days
    ``sheet_from..sheet_to`` (default: the same days), back-dated rows
    included.

    Compares with the register rows, or with a kept report when
    ``report_id`` is given. Nothing is stored.
    """
    del actor
    return await _analysis(request.app.state.database.db, range_from, range_to, report_id,
                           sheet_from, sheet_to, settings=request.app.state.settings)


class ProofUnsavedRow(BaseModel):
    client_row_id: str = Field(min_length=1, max_length=80)
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    sheet: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    serial: int | None = None
    item: str = Field(default="", max_length=200)
    description: str = Field(max_length=500)
    truck: str = Field(default="", max_length=100)
    amount: float
    approver: str = Field(default="", max_length=100)


class ProofAnalysisQuery(BaseModel):
    range_from: str
    range_to: str
    report_id: str | None = None
    sheet_from: str | None = None
    sheet_to: str | None = None
    unsaved: list[ProofUnsavedRow] = Field(default_factory=list, max_length=5000)


@proof.post("/analysis")
async def post_proof_analysis(body: ProofAnalysisQuery, request: Request, actor: DeskActor) -> dict[str, Any]:
    """The analysis, with register rows not saved yet (the desk PC's draft of
    the reconciled day) counted beside the saved ones. Nothing is stored."""
    del actor
    return await _analysis(request.app.state.database.db, body.range_from, body.range_to, body.report_id,
                           body.sheet_from, body.sheet_to,
                           unsaved=[u.model_dump() for u in body.unsaved] if not body.report_id else None,
                           settings=request.app.state.settings)


async def _load_report(db: Any, report_id: str, settings: Any = None) -> dict[str, Any]:
    """A kept report; one read by an older reader is read again from its kept
    file (a line without a date used to be dropped)."""
    report = await db.proof_reports.find_one({"_id": report_id})
    if report is None:
        raise ApiError(404, "not_found", "No such report")
    if report.get("reader", 1) >= READER_VERSION or not report.get("path") or settings is None:
        return report
    try:
        base = (await resolve_attachments_directory(settings, db)).resolve()
        path = (base / report["path"]).resolve()
        if base not in path.parents or not path.is_file():
            return report
        content = await asyncio.to_thread(path.read_bytes)
        parsed = apply_fixes(await asyncio.to_thread(parse_report, content, report.get("filename") or ""),
                             report.get("fixes") or [])
    except (OSError, ReportError):
        return report
    start, end = _range(report["range_from"], report["range_to"])
    update = {"rows": parsed.rows, "summary": summarise(parsed, start, end), "reader": READER_VERSION}
    await db.proof_reports.update_one({"_id": report_id}, {"$set": update})
    return {**report, **update}


async def _analysis(db: Any, range_from: str, range_to: str, report_id: str | None,
                    sheet_from: str | None, sheet_to: str | None, *,
                    unsaved: list[dict[str, Any]] | None = None, settings: Any = None) -> dict[str, Any]:
    _range(range_from, range_to)
    rows = money = None
    if report_id:
        report = await _load_report(db, report_id, settings)
        s_start, s_end = _report_sheets(report, sheet_from, sheet_to, range_from, range_to)
        rows = report_rows(report, s_start, s_end)
        money = report_money_in(report, s_start, s_end)
    else:
        s_start, s_end = _range(sheet_from or range_from, sheet_to or sheet_from or range_to)
    result = await analyse(
        db, range_from=range_from, range_to=range_to, rows=rows, use_register=report_id is None,
        sheet_from=s_start.isoformat(), sheet_to=s_end.isoformat(), money=money, unsaved=unsaved,
    )
    if report_id:
        result["report_id"] = report_id
    return json_safe(result)


# ------------------------------------------------------------ paid sheets

PAID_SHEET_MAX_BYTES = 4 * 1024 * 1024


class PaidSheetLineIn(BaseModel):
    truck: str = Field(min_length=1, max_length=40)
    label: str = Field(default="", max_length=60)
    amount: float | None = None


class PaidSheetBlockIn(BaseModel):
    title: str = Field(default="", max_length=200)
    phone: str | None = Field(default=None, max_length=30)
    total: float | None = None
    unit: float | None = None
    lines: list[PaidSheetLineIn] = Field(min_length=1, max_length=2000)


class PaidSheetRead(BaseModel):
    name: str = Field(default="", max_length=200)
    content_b64: str | None = Field(default=None, max_length=PAID_SHEET_MAX_BYTES * 4 // 3 + 8)
    text: str | None = Field(default=None, max_length=200_000)


class PaidSheetCreate(PaidSheetRead):
    blocks: list[PaidSheetBlockIn] | None = Field(default=None, max_length=200)  # edited by hand
    range_from: str
    range_to: str
    payment_refs: list[str] = Field(default_factory=list, max_length=50)  # chosen in the drawer
    message_id: str | None = Field(default=None, max_length=64)


def _read_sheet(body: PaidSheetRead) -> tuple[list[Any], bytes | None]:
    import base64

    if body.content_b64:
        try:
            content = base64.b64decode(body.content_b64, validate=True)
        except ValueError:
            raise ApiError(422, "bad_file", "The file could not be read") from None
        if len(content) > PAID_SHEET_MAX_BYTES:
            raise ApiError(413, "too_large", "A paid sheet may be at most 4 MB")
        try:
            return paid_sheet.parse_excel(content, body.name), content
        except paid_sheet.SheetError as exc:
            raise ApiError(422, "bad_file", str(exc)) from None
    if body.text and body.text.strip():
        return paid_sheet.parse_text(body.text), None
    raise ApiError(422, "empty", "Choose an Excel file or paste the lines")


@proof.post("/paid-sheets/read")
async def read_paid_sheet(body: PaidSheetRead, actor: DeskActor) -> dict[str, Any]:
    """Read an Excel or pasted lines into blocks (nothing is kept): the
    dialog shows them to be checked or corrected before saving."""
    del actor
    blocks, _content = await asyncio.to_thread(_read_sheet, body)
    return {"blocks": [b.to_doc() for b in blocks]}


@proof.post("/paid-sheets", status_code=status.HTTP_201_CREATED)
async def create_paid_sheet(body: PaidSheetCreate, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Keep the sheet a payment (or several) paid: its blocks are tied to
    the confirmations and its lines to the register rows by the analysis."""
    settings = request.app.state.settings
    db = request.app.state.database.db
    start, end = _range(body.range_from, body.range_to)
    content: bytes | None = None
    if body.blocks is not None:
        blocks = [paid_sheet.block_from_doc(b.model_dump()) for b in body.blocks]
        if body.content_b64:
            _parsed, content = await asyncio.to_thread(_read_sheet, body)
    else:
        blocks, content = await asyncio.to_thread(_read_sheet, body)
    blocks = [b for b in blocks if b.lines]
    if not blocks:
        raise ApiError(422, "no_lines", "No truck lines were found in it")
    doc: dict[str, Any] = {
        "_id": uuid.uuid4().hex,
        "name": (body.name or "").strip() or ("Pasted list" if content is None else "Paid sheet.xlsx"),
        "source": "excel" if content is not None else ("edited" if body.blocks is not None else "paste"),
        "blocks": [b.to_doc() for b in blocks],
        "day_from": start.isoformat(),
        "day_to": end.isoformat(),
        "payment_refs": list(dict.fromkeys(body.payment_refs)),
        "message_id": body.message_id,
        "text": body.text if content is None else None,
        "deleted_at": None,
        **manual.actor_fields(actor),
    }
    if content is not None:
        base = await resolve_attachments_directory(settings, db)
        sha = hashlib.sha256(content).hexdigest()
        safe = _SAFE_NAME.sub("_", doc["name"]).strip("._")[:80] or "sheet.xlsx"
        rel = f"{STORE_DIR}/paid_sheets/{sha[:2]}/{sha}_{safe}"
        await asyncio.to_thread(write_blob, base, rel, content)
        doc.update(sha256=sha, path=rel)
    await ensure_indexes(db)
    await db[PAID_SHEETS].insert_one(doc)
    info = await _refresh_days(db, start.isoformat(), end.isoformat(), actor)
    await record_operation_event(
        db, actor=actor, action="proof.paid_sheet", request=request, entity_type="proof_paid_sheet",
        entity_ids=[doc["_id"]],
        details={"name": doc["name"], "source": doc["source"], "blocks": len(blocks),
                 "lines": sum(len(b.lines) for b in blocks), "range_from": doc["day_from"],
                 "range_to": doc["day_to"], "payment_refs": doc["payment_refs"]},
    )
    return json_safe({"sheet": doc, **info})


async def _refresh_days(db: Any, lo: str, hi: str, actor: dict[str, Any]) -> dict[str, Any]:
    """Rebuild the register's proof cache of the days a sheet touches."""
    async def nothing(_session: Any) -> None:
        return None

    try:
        return await _rebuild(db, [lo, hi], manual.Overlay(), nothing, actor)
    except manual.ProofActionError as exc:
        raise _action_error(exc) from None


@proof.get("/paid-sheets")
async def list_paid_sheets(
    request: Request,
    actor: DeskActor,
    range_from: Annotated[str, Query(alias="from")],
    range_to: Annotated[str, Query(alias="to")],
) -> dict[str, Any]:
    del actor
    db = request.app.state.database.db
    _range(range_from, range_to)
    return {"items": [json_safe(d) for d in await load_paid_sheets(db, range_from, range_to)]}


@proof.delete("/paid-sheets/{sheet_id}")
async def delete_paid_sheet(sheet_id: str, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Remove a paid sheet (kept, marked removed): its links go with it."""
    db = request.app.state.database.db
    doc = await db[PAID_SHEETS].find_one({"_id": sheet_id, "deleted_at": None})
    if doc is None:
        raise ApiError(404, "not_found", "No such paid sheet")
    await db[PAID_SHEETS].update_one({"_id": sheet_id}, {"$set": {
        "deleted_at": datetime.now(timezone.utc), "deleted_by": _owner(actor),
        "deleted_by_name": actor.get("full_name") or actor.get("username") or ""}})
    info = await _refresh_days(db, doc["day_from"], doc["day_to"], actor)
    await record_operation_event(
        db, actor=actor, action="proof.paid_sheet_remove", request=request,
        entity_type="proof_paid_sheet", entity_ids=[sheet_id], details={"name": doc.get("name")},
    )
    return json_safe({"removed": sheet_id, **info})


# ------------------------------------------------------------ context view


def _oid(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        raise ApiError(404, "not_found", "Not found") from None


def _file_doc(doc: dict[str, Any]) -> dict[str, Any]:
    scan = doc.get("scan") or {}
    return {
        "sha256": doc["sha256"],
        "name": doc.get("name"),
        "names": doc.get("names") or [],
        "day": doc.get("day"),
        "size": doc.get("size"),
        "content_type": doc.get("content_type"),
        "stored": bool(doc.get("stored")),
        "status": doc.get("status"),
        "reason": doc.get("reason"),
        "backed_up": bool(doc.get("s3_key")),
        "scan": {
            "outcome": scan.get("outcome"),
            "engine": scan.get("engine"),
            "confidence": scan.get("confidence"),
            "trucks": scan.get("trucks") or [],
            "amounts": scan.get("amounts") or [],
            "control_nos": scan.get("control_nos") or [],
            "text": scan.get("text") or "",
            "invoice_nos": scan.get("invoice_nos") or [],
            "tins": scan.get("tins") or [],
            "rotation": scan.get("rotation") or 0,
            # Each value with its box (fractions of the original image), so
            # the context view can outline it on the picture.
            "found": [
                {k: f.get(k) for k in ("kind", "value", "page", "box", "labelled")}
                for f in scan.get("found") or []
            ],
        } if scan else None,
        "scan_check": doc.get("scan_check"),
        "message_ids": [str(m) for m in doc.get("message_ids") or []],
    }


QUOTE_LOOKBACK = timedelta(days=10)


_IMG = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif")
MEDIA_QUOTES: dict[str, tuple[str, ...]] = {
    # quoted placeholder -> file endings it can be ("" = any file)
    "image": _IMG, "photo": _IMG, "picture": _IMG, "picha": _IMG,
    "video": (".mp4", ".3gp", ".mov"), "gif": (".gif", ".mp4"),
    "sticker": (".webp",), "audio": (".opus", ".mp3", ".m4a", ".aac", ".ogg"),
    "voice message": (".opus", ".ogg"), "document": ("",), "file": ("",),
}


def _quote_target(m: dict[str, Any], cands: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The earlier message ``m`` replies to: same sender, its caption ≈ the quote."""
    q = m.get("quote") or {}
    ts = m.get("ts")
    if ts is None:
        return None
    body = squash(q.get("body") or "").lower()
    media = MEDIA_QUOTES.get(body)
    if media is not None:
        body = ""  # WhatsApp quotes a caption-less file by its kind: "Image", "Video"…
    best, best_score = None, 0.0
    for c in cands:
        if not (ts - QUOTE_LOOKBACK <= c["ts"] <= ts) or c["_id"] == m["_id"]:  # same minute is fine
            continue
        caption = squash(c.get("body") or "").lower()
        if body and body in {squash(n).lower() for n in c.get("files") or []}:
            s = 1.0  # a document quoted by its name
            if s > best_score or c["ts"] > best["ts"]:
                best, best_score = c, s
            continue
        if not body:  # a file sent without a caption: the latest one before (of that kind)
            files = c.get("files") or []
            if media and not any(str(f).lower().endswith(media) for f in files):
                continue
            if files and not caption and (best is None or c["ts"] > best["ts"]):
                best = c
            continue
        if len(body) >= 12 and caption.startswith(body):
            s = 1.0  # WhatsApp shortens long quotes
        else:
            s = _ratio(q.get("body") or "", c.get("body") or "", max(best_score, QUOTE_SIMILARITY))
        if s > best_score or (s == best_score and s and c["ts"] > best["ts"]):
            best, best_score = c, s
    return best if (not body or best_score >= QUOTE_SIMILARITY) else None


QUOTE_HOPS = 2  # payment -> "PARKING 7K EACH…" -> PARKING_KURASINI_14_DEC.xlsx


async def _quoted_files(db: Any, msgs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Message id -> {reply_to, message_id, files, file_names} for replies.

    ``reply_to`` is the message quoted (click the quote to go there); the
    rest is set when the reply leads to a file.

    A reply to a file message gets that file; a reply to a message that
    itself replied to a file (the bill answering an Excel, then the payment
    answering the bill) follows the chain, up to ``QUOTE_HOPS``. ``files`` are
    the stored ones; ``file_names`` all the message named (a file missing from
    the phone export is still named)."""
    quoting = [m for m in msgs if (m.get("quote") or {}).get("sender") and m.get("ts")]
    if not quoting:
        return {}
    lo = min(m["ts"] for m in quoting) - QUOTE_LOOKBACK * QUOTE_HOPS
    hi = max(m["ts"] for m in quoting)
    pool: dict[str, list[dict[str, Any]]] = {}  # sender -> their messages in the window

    async def cands(sender: str) -> list[dict[str, Any]]:
        if sender not in pool:
            pool[sender] = [c async for c in db.chat_messages.find(
                {"sender": sender, "ts": {"$gte": lo, "$lte": hi}},
                {"ts": 1, "body": 1, "files": 1, "quote": 1})]
        return pool[sender]

    targets: dict[str, dict[str, Any]] = {}
    reply_to: dict[str, str] = {}
    for m in quoting:
        cur = m
        for hop in range(QUOTE_HOPS):
            sender = (cur.get("quote") or {}).get("sender")
            if not sender:
                break
            t = _quote_target(cur, await cands(sender))
            if t is None:
                break
            if hop == 0:
                reply_to[str(m["_id"])] = str(t["_id"])
            if t.get("files"):
                targets[str(m["_id"])] = t
                break
            cur = t  # a reply to a reply: follow it
    files: dict[str, list[dict[str, Any]]] = {}
    if targets:
        async for f in db.chat_files.find({"message_ids": {"$in": [t["_id"] for t in targets.values()]}}):
            for mid in f.get("message_ids") or []:
                files.setdefault(str(mid), []).append(_file_doc(f))
    out: dict[str, dict[str, Any]] = {mid: {"reply_to": rid} for mid, rid in reply_to.items()}
    for mid, t in targets.items():
        out.setdefault(mid, {}).update({"message_id": str(t["_id"]), "files": files.get(str(t["_id"]), []),
                                        "file_names": list(t.get("files") or [])})
    return out


async def _messages_with_evidence(db: Any, msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = [m["_id"] for m in msgs]
    files: dict[str, list[dict[str, Any]]] = {}
    async for f in db.chat_files.find({"message_ids": {"$in": ids}}):
        for mid in f.get("message_ids") or []:
            files.setdefault(str(mid), []).append(_file_doc(f))
    quoted = await _quoted_files(db, msgs)
    pays: dict[str, list[dict[str, Any]]] = {}
    async for p in db.chat_payments.find({"message_ids": {"$in": ids}}):
        row = {k: p.get(k) for k in ("ref", "amount", "fee", "payee", "acct", "phone",
                                      "channel", "control_no", "txn_time")}
        row["first_message_id"] = str(p.get("first_message_id") or "")
        for mid in p.get("message_ids") or []:
            pays.setdefault(str(mid), []).append(row)
    bills: dict[str, dict[str, Any]] = {}
    async for b in db.chat_bills.find({"message_id": {"$in": ids}}):
        bills[str(b["message_id"])] = {k: b.get(k) for k in (
            "amount", "amount_rule", "unit", "trucks", "phones", "controls", "approved",
            "cash_out", "category", "arithmetic_note")}
    out = []
    for m in msgs:
        mid = str(m["_id"])
        quote = m.get("quote")
        pays_here = pays.get(mid, [])
        if len(pays_here) > 1:
            # Where each confirmation sits in the text, so several in one
            # message are shown one by one.
            spans = {p.ref: (p.start, p.end) for p in extract_payments(m.get("body") or "")}
            pays_here = sorted(
                ({**p, "start": spans.get(p["ref"], (None, None))[0], "end": spans.get(p["ref"], (None, None))[1]}
                 for p in pays_here),
                key=lambda p: (p["start"] is None, p["start"] or 0))
        if quote and mid in quoted:  # a reply to a file: the file it answers
            quote = {**quote, **quoted[mid]}
        out.append({
            "id": mid, "ts": m.get("ts"), "day": m.get("day"), "time": m.get("local_time"),
            "sender": m.get("sender"), "body": m.get("body"), "quote": quote,
            "kind": m.get("kind"), "edited": bool(m.get("edited")),
            "deleted": bool(m.get("deleted")), "media_omitted": bool(m.get("media_omitted")),
            "file_names": m.get("files") or [], "files": files.get(mid, []),
            "payments": pays_here, "bill": bills.get(mid),
        })
    return out


@proof.get("/messages/{message_id}/context")
async def get_message_context(
    message_id: str,
    request: Request,
    actor: DeskActor,
    around: Annotated[int, Query(ge=0, le=_CONTEXT_MAX)] = 5,
    whole_day: bool = False,
) -> dict[str, Any]:
    """A message with the ones around it (or its whole day), files and payments."""
    del actor
    db = request.app.state.database.db
    target = await db.chat_messages.find_one({"_id": _oid(message_id)})
    if target is None:
        raise ApiError(404, "not_found", "No such message")
    if whole_day:
        cursor = db.chat_messages.find({"day": target["day"]}).sort([("ts", 1), ("_id", 1)])
        msgs = [m async for m in cursor]
    else:
        before = [m async for m in db.chat_messages.find(
            {"$or": [{"ts": {"$lt": target["ts"]}},
                     {"ts": target["ts"], "_id": {"$lt": target["_id"]}}]}
        ).sort([("ts", -1), ("_id", -1)]).limit(around)]
        after = [m async for m in db.chat_messages.find(
            {"$or": [{"ts": {"$gt": target["ts"]}},
                     {"ts": target["ts"], "_id": {"$gt": target["_id"]}}]}
        ).sort([("ts", 1), ("_id", 1)]).limit(around)]
        msgs = [*reversed(before), target, *after]
    return json_safe({
        "message_id": message_id,
        "day": target["day"],
        "whole_day": whole_day,
        "messages": await _messages_with_evidence(db, msgs),
    })


@proof.get("/transactions/{transaction_id}")
async def get_transaction_proof(
    transaction_id: str, request: Request, actor: DeskActor
) -> dict[str, Any]:
    """The chat proof of one register row: its link, payments, bill and checks."""
    del actor
    db = request.app.state.database.db
    tx = await db.transactions.find_one({"_id": _oid(transaction_id)})
    if tx is None or not isinstance(tx.get("date"), datetime):
        raise ApiError(404, "not_found", "No such transaction")
    names = await _user_names(db, [tx.get("cashier_id"), tx.get("verified_by")])
    register = {
        "id": transaction_id,
        "date": tx["date"],
        "serial": tx.get("day_order"),
        "description": tx.get("description") or "",
        "truck": tx.get("truck_number") or "",
        "amount": tx.get("amount"),
        "currency": tx.get("currency") or "TZS",
        "item": tx.get("category_name") or tx.get("item") or "",
        "payee": tx.get("payee") or "",
        "cashier": names.get(str(tx.get("cashier_id")), ""),
        "approver": tx.get("approver") or "",
        "receipt_status": tx.get("receipt_status") or "",
        "verified": bool(tx.get("verified")),
        "verified_by": names.get(str(tx.get("verified_by")), ""),
        "verified_at": tx.get("verified_at"),
    }
    day = register_day(tx)
    result = await analyse(db, range_from=day, range_to=day)
    row = next((r for r in result["rows"] if r["id"] == transaction_id), None)
    if row is None:
        return json_safe({"transaction_id": transaction_id, "day": day, "row": None,
                          "register": register,
                          "note": "Not a petty-cash payment (money in, USD or removed)"})
    link = next((lk for lk in result["links"] if lk["id"] == row["link_id"]), None)
    refs = set(row["payment_refs"])
    return json_safe({
        "transaction_id": transaction_id,
        "day": day,
        "register": register,
        "row": row,
        "link": link,
        "group_rows": [r for r in result["rows"] if link and r["id"] in link["row_ids"]],
        "payments": [p for p in result["payments"] if p["ref"] in refs],
        "bill": next((b for b in result["bills"] if b["id"] == row["bill_id"]), None),
        "checks": [c for c in result["checks"]
                   if transaction_id in c.get("row_ids", []) or refs & set(c.get("payment_refs", []))],
    })


async def _user_names(db: Any, ids: list[Any]) -> dict[str, str]:
    wanted = [i for i in ids if isinstance(i, ObjectId)]
    if not wanted:
        return {}
    out = {}
    async for u in db.users.find({"_id": {"$in": wanted}}, {"full_name": 1, "username": 1}):
        out[str(u["_id"])] = u.get("full_name") or u.get("username") or ""
    return out


async def _stored_file(request: Request, sha256: str) -> tuple[dict[str, Any], Path | None]:
    db = request.app.state.database.db
    doc = await db.chat_files.find_one({"sha256": sha256})
    if doc is None:
        raise ApiError(404, "not_found", "No such file")
    if not doc.get("stored") or not doc.get("path"):
        return doc, None
    base = (await resolve_attachments_directory(request.app.state.settings, db)).resolve()
    path = (base / doc["path"]).resolve()
    if base not in path.parents or not path.is_file():
        return doc, None
    return doc, path


@proof.get("/files/{sha256}")
async def get_proof_file(sha256: str, request: Request, actor: DeskActor) -> dict[str, Any]:
    del actor
    doc, path = await _stored_file(request, sha256)
    out = _file_doc(doc)
    out["on_disk"] = path is not None
    return json_safe(out)


@proof.get("/files/{sha256}/content")
async def get_proof_file_content(sha256: str, request: Request, actor: DeskActor) -> FileResponse:
    del actor
    doc, path = await _stored_file(request, sha256)
    if path is None:
        raise ApiError(404, "file_missing", "The file is not on the server")
    content_type = doc.get("content_type") or "application/octet-stream"
    inline = content_type in _INLINE_TYPES
    return FileResponse(
        path,
        filename=str(doc.get("name") or path.name),
        media_type=content_type if inline else "application/octet-stream",
        content_disposition_type="inline" if inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"},
    )


# ------------------------------------------------------------ manual work (Phase 5)


def _action_error(exc: manual.ProofActionError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


def _tx_sheet(tx: dict[str, Any]) -> str:
    """Reconciled day (the sheet the row is on), so back-dated rows rebuild there."""
    return register_day(tx)


async def _rebuild(
    db: Any, days: list[str], overlay: manual.Overlay, writes_first, actor: dict[str, Any],
    *, sheets: list[str] | None = None,
) -> dict[str, Any]:
    """Analyse the touched days with the change laid over, then write the change
    and the row cache of those days in one transaction (when the server can).
    ``days``: chat (payment) days; ``sheets``: reconciled days of the rows."""
    lo, hi = manual.day_span(days or sheets or [])
    s_lo, s_hi = manual.day_span(sheets) if sheets else (lo, hi)
    result, loaded = await analyse_rows(db, range_from=lo, range_to=hi, overlay=overlay,
                                        sheet_from=s_lo, sheet_to=s_hi)
    meta = {r.id: {"verified": r.verified, "proof": r.proof} for r in loaded}
    updates = manual.cache_updates(result, meta)

    async def writes(session: Any) -> None:
        await writes_first(session)
        if updates:
            await db.transactions.bulk_write(updates, ordered=False, session=session)

    used = await manual.atomic(db, writes)
    return {"range_from": lo, "range_to": hi, "transaction": used, "rows_updated": len(updates)}


async def _active_manual(db: Any, tx_ids: list[str], refs: list[str]) -> list[dict[str, Any]]:
    ors: list[dict[str, Any]] = [{"transaction_ids": {"$in": tx_ids}}]
    if refs:
        ors.append({"payment_refs": {"$in": refs}})
    return [d async for d in db[manual.LINKS].find({"status": "active", "kind": "manual", "$or": ors})]


class ProofLinkCreate(BaseModel):
    transaction_ids: list[str] = Field(min_length=1, max_length=200)
    payment_refs: list[str] = Field(min_length=1, max_length=50)
    diff_reason: str | None = None
    note: str = Field(default="", max_length=500)
    accepted: bool = False  # accepting a suggested (weak) link as it is
    # This PC's unsaved register rows: a link may hold them (``unsaved:<id>``).
    unsaved: list[ProofUnsavedRow] = Field(default_factory=list, max_length=5000)


@proof.post("/links", status_code=status.HTTP_201_CREATED)
async def create_proof_link(body: ProofLinkCreate, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Link register rows to chat payments (D6: many to many). Older manual
    links sharing a row or payment are superseded, never deleted (D7)."""
    db = request.app.state.database.db
    tx_ids = list(dict.fromkeys(body.transaction_ids))
    refs = list(dict.fromkeys(body.payment_refs))
    try:
        await manual.ensure_indexes(db)
        drafts = _drafts(body)
        txs = await manual.load_transactions(db, tx_ids, unsaved=drafts)
        if any(float(t.get("amount") or 0) >= 0 for t in txs):
            # Money in (deposit / refund / deduct) is never a chat payment.
            raise manual.ProofActionError(
                422, "not_a_payment", "Only payment lines (money out) can be linked to chat payments")
        pays = await manual.load_payments(db, refs)
        old = await _active_manual(db, tx_ids, refs)
        old_tx_ids = sorted({t for d in old for t in d["transaction_ids"]} - set(tx_ids))
        old_txs = await manual.load_transactions(db, old_tx_ids, unsaved=drafts, strict=False) \
            if old_tx_ids else []
        holders = [h for h in await manual.frozen_holders(db, refs) if str(h["_id"]) not in tx_ids]
        guarded = txs + old_txs + holders
        manual.check_frozen(guarded, await manual.active_reopens(db, [str(t["_id"]) for t in guarded]))
        rows_total = round(sum(-float(t.get("amount") or 0) for t in txs), 2)
        paid_total = round(sum(float(p.get("amount") or 0) for p in pays), 2)
        difference = round(paid_total - rows_total, 2)
        reason = body.diff_reason or None
        if abs(difference) >= 0.5:
            # A difference is kept on the link (and flagged by the checks); why is optional.
            if reason is not None and reason not in manual.DIFF_REASONS:
                raise manual.ProofActionError(422, "bad_reason", "Unknown reason for the difference")
            if reason == "other" and not body.note.strip():
                raise manual.ProofActionError(422, "note_required", "Explain the difference in the note")
        else:
            reason = None
        doc = {
            "_id": ObjectId(), "kind": "manual", "status": "active",
            "transaction_ids": tx_ids, "payment_refs": refs,
            "rows_total": rows_total, "paid_total": paid_total, "difference": difference,
            "diff_reason": reason, "note": body.note.strip(), "accepted": body.accepted,
            "replaces": [d["_id"] for d in old], **manual.actor_fields(actor),
        }
        sheets = [_tx_sheet(t) for t in txs + old_txs]
        days = [p["day"] for p in pays if p.get("day")]
        overlay = manual.Overlay(add=[doc], drop={d["_id"] for d in old})

        async def writes(session: Any) -> None:
            await db[manual.LINKS].insert_one(doc, session=session)
            if old:
                await db[manual.LINKS].update_many(
                    {"_id": {"$in": [d["_id"] for d in old]}},
                    {"$set": manual.supersede_set(doc["_id"], "replaced by a new link", actor)},
                    session=session,
                )

        info = await _rebuild(db, days, overlay, writes, actor, sheets=sheets)
    except manual.ProofActionError as exc:
        raise _action_error(exc) from None
    await record_operation_event(
        db, actor=actor, action="proof.link", request=request, entity_type="proof_link",
        entity_ids=[str(doc["_id"])],
        details={"transaction_ids": tx_ids, "payment_refs": refs, "difference": difference,
                 "diff_reason": reason, "replaces": [str(d["_id"]) for d in old]},
    )
    return json_safe({"link": doc, **info})


class ProofUnlink(BaseModel):
    link_id: str = Field(min_length=1, max_length=64)
    transaction_ids: list[str] = Field(min_length=1, max_length=200)
    payment_refs: list[str] = Field(default_factory=list, max_length=50)
    reason: str = Field(min_length=1, max_length=500)
    # Take only part of a group out: the rest stays linked (a manual link of
    # keep_ids x keep_refs). Both empty: the whole group is unlinked.
    keep_ids: list[str] = Field(default_factory=list, max_length=200)
    keep_refs: list[str] = Field(default_factory=list, max_length=50)
    unsaved: list[ProofUnsavedRow] = Field(default_factory=list, max_length=5000)


def _drafts(body: Any) -> dict[str, dict[str, Any]]:
    return {u.client_row_id: u.model_dump() for u in body.unsaved}


def _link_doc(txs: list[dict[str, Any]], pays: list[dict[str, Any]], tx_ids: list[str], refs: list[str],
              actor: dict[str, Any], *, note: str = "", replaces: list[Any] = ()) -> dict[str, Any]:
    rows_total = round(sum(-float(t.get("amount") or 0) for t in txs), 2)
    paid_total = round(sum(float(p.get("amount") or 0) for p in pays), 2)
    return {
        "_id": ObjectId(), "kind": "manual", "status": "active",
        "transaction_ids": tx_ids, "payment_refs": refs,
        "rows_total": rows_total, "paid_total": paid_total, "difference": round(paid_total - rows_total, 2),
        "diff_reason": None, "note": note, "accepted": False, "replaces": list(replaces),
        **manual.actor_fields(actor),
    }


@proof.post("/unlink")
async def unlink_proof(body: ProofUnlink, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Undo a link. A manual link is superseded; for any link the pair is
    recorded as rejected, so the matching never puts it back (D7)."""
    db = request.app.state.database.db
    tx_ids = list(dict.fromkeys(body.transaction_ids))
    refs = list(dict.fromkeys(body.payment_refs))
    try:
        await manual.ensure_indexes(db)
        if not refs:
            raise manual.ProofActionError(422, "nothing_to_unlink", "This row has no payment to unlink")
        drafts = _drafts(body)
        txs = await manual.load_transactions(db, tx_ids, unsaved=drafts, strict=False)
        pays = await manual.load_payments(db, refs)
        manual.check_frozen(txs, await manual.active_reopens(db, tx_ids))
        man = None
        if ObjectId.is_valid(body.link_id):
            man = await db[manual.LINKS].find_one(
                {"_id": ObjectId(body.link_id), "status": "active", "kind": "manual"})
        keep_ids = list(dict.fromkeys(body.keep_ids))
        keep_refs = list(dict.fromkeys(body.keep_refs))
        keep = None
        if keep_ids and keep_refs:
            keep_txs = await manual.load_transactions(db, keep_ids, unsaved=drafts, strict=False)
            if any(float(t.get("amount") or 0) >= 0 and not t.get("unsaved") for t in keep_txs):
                raise manual.ProofActionError(
                    422, "not_a_payment", "Only payment lines (money out) can stay linked to chat payments")
            manual.check_frozen(keep_txs, await manual.active_reopens(db, keep_ids))
            others = [d for d in await _active_manual(db, keep_ids, keep_refs) if not man or d["_id"] != man["_id"]]
            keep = _link_doc(keep_txs, await manual.load_payments(db, keep_refs), keep_ids, keep_refs, actor,
                             note=f"rest of the group after: {body.reason.strip()}"[:500],
                             replaces=[d["_id"] for d in others] + ([man["_id"]] if man else []))
        reject = {
            "_id": ObjectId(), "kind": "reject", "status": "active",
            "transaction_ids": tx_ids, "payment_refs": refs, "link_id": body.link_id,
            "reason": body.reason.strip(), **manual.actor_fields(actor),
        }
        sheets = [_tx_sheet(t) for t in txs]
        days = [p["day"] for p in pays if p.get("day")]
        if man is not None:
            more = await manual.load_transactions(db, [t for t in man["transaction_ids"] if t not in tx_ids],
                                                  unsaved=drafts, strict=False)
            sheets += [_tx_sheet(t) for t in more]
        dropped = set(keep["replaces"]) if keep else ({man["_id"]} if man else set())
        overlay = manual.Overlay(add=[reject] + ([keep] if keep else []), drop=dropped)

        async def writes(session: Any) -> None:
            await db[manual.LINKS].insert_one(reject, session=session)
            if keep is not None:
                await db[manual.LINKS].insert_one(keep, session=session)
            if dropped:
                await db[manual.LINKS].update_many(
                    {"_id": {"$in": list(dropped)}},
                    {"$set": manual.supersede_set(reject["_id"], body.reason.strip(), actor)},
                    session=session,
                )

        info = await _rebuild(db, days, overlay, writes, actor, sheets=sheets)
    except manual.ProofActionError as exc:
        raise _action_error(exc) from None
    await record_operation_event(
        db, actor=actor, action="proof.unlink", request=request, entity_type="proof_link",
        entity_ids=[str(reject["_id"])],
        details={"link_id": body.link_id, "manual": man is not None, "transaction_ids": tx_ids,
                 "payment_refs": refs, "reason": body.reason.strip(),
                 "kept": {"transaction_ids": keep["transaction_ids"], "payment_refs": keep["payment_refs"],
                          "link_id": str(keep["_id"])} if keep else None},
    )
    return json_safe({"reject": reject, "superseded": str(man["_id"]) if man else None,
                      "kept": keep, **info})


class ProofStatusSet(BaseModel):
    target: Literal["row", "payment"]
    ids: list[str] = Field(min_length=1, max_length=200)
    status: Literal["outside", "not_ours", "deposit", "refund", "deduct", "clear"]
    note: str = Field(default="", max_length=500)
    file_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


@proof.post("/statuses")
async def set_proof_status(body: ProofStatusSet, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Row *paid outside group* (note + optional file); money-in row
    *deposit*, *refund* or *deduct*; payment *not ours*; ``clear`` ends a
    status. History is kept."""
    db = request.app.state.database.db
    ids = list(dict.fromkeys(body.ids))
    allowed = {"row": {"outside", "clear", *money_in.KINDS},
               "payment": {"not_ours", "clear"}}[body.target]
    try:
        await manual.ensure_indexes(db)
        if body.status not in allowed:
            raise manual.ProofActionError(422, "bad_status", f"{body.status} is not a {body.target} status")
        if body.status == "outside" and not body.note.strip():
            raise manual.ProofActionError(422, "note_required", "Say how it was paid (note)")
        if body.file_sha256 and not await db.chat_files.find_one({"sha256": body.file_sha256}, {"_id": 1}):
            raise manual.ProofActionError(404, "file_not_found", "No such chat file")
        if body.target == "row":
            txs = await manual.load_transactions(db, ids, money_in=True)
            positive = [t for t in txs if float(t.get("amount") or 0) > 0]
            if body.status in money_in.KINDS and len(positive) != len(txs):
                raise manual.ProofActionError(
                    422, "not_money_in", "Only money-in lines (positive amounts) are deposits, refunds or deducts")
            if body.status == "outside" and positive:
                raise manual.ProofActionError(422, "money_in", "A money-in line is not a payment")
            manual.check_frozen(txs, await manual.active_reopens(db, ids))
            if body.status == "outside" and await _active_manual(db, ids, []):
                raise manual.ProofActionError(409, "row_linked", "A row is linked to a payment: unlink it first")
            days, sheets = [], [_tx_sheet(t) for t in txs]
        else:
            pays = await manual.load_payments(db, ids)
            holders = await manual.frozen_holders(db, ids)
            manual.check_frozen(holders, await manual.active_reopens(db, [str(h["_id"]) for h in holders]))
            linked = await db[manual.LINKS].find_one(
                {"status": "active", "kind": "manual", "payment_refs": {"$in": ids}}, {"_id": 1})
            if linked and body.status != "clear":
                raise manual.ProofActionError(409, "payment_linked", "A payment is linked to rows: unlink it first")
            days, sheets = [p["day"] for p in pays if p.get("day")], None
        previous = [o async for o in db[manual.OVERRIDES].find(
            {"kind": "status", "active": True, "target": body.target, "target_id": {"$in": ids}})]
        fields = manual.actor_fields(actor)
        docs = [{
            "_id": ObjectId(), "kind": "status", "target": body.target, "target_id": i,
            "status": body.status, "note": body.note.strip(), "file_sha256": body.file_sha256,
            # A "clear" stays in history but carries no status.
            "active": body.status != "clear", **fields,
        } for i in ids]
        overlay = manual.Overlay(add=[d for d in docs if d["active"]], drop={o["_id"] for o in previous})

        async def writes(session: Any) -> None:
            await db[manual.OVERRIDES].insert_many(docs, session=session)
            if previous:
                await db[manual.OVERRIDES].update_many(
                    {"_id": {"$in": [o["_id"] for o in previous]}},
                    {"$set": {"active": False, "superseded_at": manual.now(),
                              "superseded_by_name": fields["created_by_name"]}},
                    session=session,
                )

        info = await _rebuild(db, days, overlay, writes, actor, sheets=sheets)
    except manual.ProofActionError as exc:
        raise _action_error(exc) from None
    await record_operation_event(
        db, actor=actor, action="proof.status", request=request, entity_type="proof_override",
        entity_ids=[str(d["_id"]) for d in docs],
        details={"target": body.target, "ids": ids, "status": body.status, "note": body.note.strip()},
    )
    return json_safe({"overrides": docs, **info})


class ProofReopen(BaseModel):
    transaction_ids: list[str] = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3, max_length=500)


@proof.post("/reopen")
async def reopen_proof(body: ProofReopen, request: Request, actor: DeskActor) -> dict[str, Any]:
    """Unfreeze verified rows for a while so their proof can change (D8, logged)."""
    db = request.app.state.database.db
    tx_ids = list(dict.fromkeys(body.transaction_ids))
    try:
        await manual.ensure_indexes(db)
        txs = await manual.load_transactions(db, tx_ids)
    except manual.ProofActionError as exc:
        raise _action_error(exc) from None
    docs = [manual.reopen_doc(str(t["_id"]), body.reason.strip(), actor) for t in txs if t.get("verified")]
    if docs:
        await db[manual.OVERRIDES].insert_many(docs)
    await record_operation_event(
        db, actor=actor, action="proof.reopen", request=request, entity_type="transaction",
        entity_ids=tx_ids, details={"reason": body.reason.strip(), "reopened": len(docs),
                                    "hours": manual.REOPEN_HOURS},
    )
    return json_safe({"reopened": [d["target_id"] for d in docs],
                      "expires_at": docs[0]["expires_at"] if docs else None})


_HISTORY_LABELS = {
    ("manual", "active"): "Linked by hand",
    ("manual", "superseded"): "Linked by hand (later replaced)",
    ("reject", "active"): "Unlinked",
    ("status", "outside"): "Marked paid outside group",
    ("status", "internal"): "Marked internal transfer",
    ("status", "not_ours"): "Marked not ours",
    ("status", "clear"): "Status cleared",
    ("reopen", ""): "Reopened for changes",
}


@proof.get("/history")
async def proof_history(
    request: Request,
    actor: DeskActor,
    transaction_id: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Every manual action on a row or payment, oldest first (D7)."""
    del actor
    db = request.app.state.database.db
    if not transaction_id and not ref:
        raise ApiError(422, "missing_target", "Give transaction_id or ref")
    link_or: list[dict[str, Any]] = []
    ov_or: list[dict[str, Any]] = []
    if transaction_id:
        link_or.append({"transaction_ids": transaction_id})
        ov_or.append({"target": "row", "target_id": transaction_id})
    if ref:
        link_or.append({"payment_refs": ref})
        ov_or.append({"target": "payment", "target_id": ref})
    events: list[dict[str, Any]] = []
    async for d in db[manual.LINKS].find({"$or": link_or}):
        label = _HISTORY_LABELS.get((d["kind"], d.get("status", "")), d["kind"])
        if d.get("accepted"):
            label = "Accepted suggested link"
        events.append({
            "at": d.get("created_at"), "by": d.get("created_by_name"), "action": label,
            "detail": ", ".join(d.get("payment_refs", [])) + (
                f" · {len(d.get('transaction_ids', []))} row(s)" if d.get("transaction_ids") else ""),
            "reason": d.get("reason") or d.get("note") or "",
            "diff_reason": manual.DIFF_REASONS.get(d.get("diff_reason") or "", ""),
        })
        if d.get("status") == "superseded":
            events.append({"at": d.get("superseded_at"), "by": d.get("superseded_by_name"),
                           "action": "Link replaced or unlinked", "detail": "",
                           "reason": d.get("superseded_reason") or "", "diff_reason": ""})
    async for o in db[manual.OVERRIDES].find({"$or": ov_or}):
        key = ("reopen", "") if o["kind"] == "reopen" else ("status", o.get("status"))
        events.append({"at": o.get("created_at"), "by": o.get("created_by_name"),
                       "action": _HISTORY_LABELS.get(key, o.get("status") or o["kind"]),
                       "detail": "", "reason": o.get("note") or o.get("reason") or "", "diff_reason": ""})
    events.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return json_safe({"events": events})


@proof.get("/payments/{ref}/candidates")
async def payment_candidates(
    ref: str,
    request: Request,
    actor: DeskActor,
    days: Annotated[int, Query(ge=0, le=3)] = 3,
    report_id: str | None = None,
    sheet_from: str | None = None,
    sheet_to: str | None = None,
) -> dict[str, Any]:
    """Register rows around a payment, scored for the manual link dialog
    (the lines of a kept report instead, when ``report_id`` is given).
    With ``sheet_from``, the rows of those reconciled days (back-dated
    ones included) instead of the rows dated around the payment."""
    del actor
    db = request.app.state.database.db
    pay_doc = await db.chat_payments.find_one({"ref": ref})
    if pay_doc is None or not pay_doc.get("day"):
        raise ApiError(404, "not_found", "No such chat payment")
    day = date.fromisoformat(pay_doc["day"])
    lo, hi = (day - timedelta(days=days)).isoformat(), (day + timedelta(days=days)).isoformat()
    s_lo, s_hi = lo, hi
    if sheet_from:
        a, b = _range(sheet_from, sheet_to or sheet_from)
        s_lo, s_hi = a.isoformat(), b.isoformat()
    rows = None
    if report_id:
        report = await _load_report(db, report_id, request.app.state.settings)
        a, b = _report_sheets(report, sheet_from, sheet_to, s_lo, s_hi)
        s_lo, s_hi = a.isoformat(), b.isoformat()
        rows = report_rows(report, a, b)
    result, _rows = await analyse_rows(db, range_from=lo, range_to=hi, rows=rows,
                                       use_register=report_id is None,
                                       sheet_from=s_lo, sheet_to=s_hi)
    pay = next((p for p in result["payments"] if p["ref"] == ref), None)
    texts: list[str] = []
    msg = await db.chat_messages.find_one({"_id": pay_doc.get("first_message_id")}, {"body": 1, "quote": 1, "files": 1})
    files = 0
    if msg:
        texts.append(msg.get("body") or "")
        texts.append(((msg.get("quote") or {}).get("body")) or "")
        files += len(msg.get("files") or [])
    bill = next((b for b in result["bills"] if pay and b["id"] == pay.get("bill_id")), None)
    if bill:
        texts.append(bill.get("text") or "")
    text = " ".join(texts).upper()
    words = _words(text)
    amount = float(pay_doc.get("amount") or 0)
    out = []
    for r in result["rows"]:
        score, why = 0, []
        hit = len(words & _words(r["description"]))
        if hit:
            score += min(45, 15 * hit)
            why.append("words")
        truck = (r.get("truck") or "").replace(" ", "")
        if truck and truck in text.replace(" ", ""):
            score += 30
            why.append("truck")
        if abs(float(r["amount"]) - amount) < 0.5:
            score += 30
            why.append("amount")
        gap = abs((date.fromisoformat(r["day"]) - day).days)
        score += {0: 20, 1: 10}.get(gap, 0)
        if gap <= 1 and score:
            why.append("date")
        out.append({**{k: r.get(k) for k in ("id", "day", "sheet", "serial", "truck", "description", "amount",
                                               "payee", "status", "status_label", "link_id", "payment_refs",
                                               "verified", "approver")},
                    "score": min(99, score), "reasons": why})
    out.sort(key=lambda r: (-r["score"], r["day"], r["description"]))
    body = (msg or {}).get("body") or ""
    found = extract_payments(body)
    if len(found) > 1:
        # Several confirmations in the message: only this payment's own text.
        starts = sorted(p.start for p in found)
        mine = next((p for p in found if p.ref == ref), None)
        if mine is not None:
            nxt = next((s for s in starts if s > mine.start), len(body))
            body = body[mine.start:nxt].strip()
    return json_safe({
        "payment": pay or {"ref": ref, "amount": amount, "day": pay_doc["day"], "payee": pay_doc.get("payee")},
        "message": body,
        "files": files,
        "bill": bill,
        "rows": out,
        # Every link these rows sit in, whole: moving one row out of a group
        # must keep the others (they may be dated outside this window).
        "links": {lk["id"]: {"row_ids": list(lk.get("row_ids") or []),
                             "payment_refs": list(lk.get("payment_refs") or []), "kind": lk.get("kind")}
                  for lk in result.get("links") or []
                  if lk["id"] in {r.get("link_id") for r in out if r.get("link_id")}},
        "range_from": lo,
        "range_to": hi,
    })


# ------------------------------------------------------------ search and export (Phase 6)

_SEARCH_DAYS = 6          # days mapped to register rows per search
_PACK_THUMB_TYPES = ("image/", "application/pdf")


def _oids(ids: list[Any]) -> list[ObjectId]:
    out = []
    for i in ids:
        if isinstance(i, ObjectId):
            out.append(i)
            continue
        try:
            out.append(ObjectId(str(i)))
        except (InvalidId, TypeError):
            continue
    return out


def _row_brief(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r.get(k) for k in ("id", "day", "truck", "description", "amount", "status", "status_label")}


async def _day_maps(db: Any, days: list[str]) -> dict[str, Any]:
    """Payments and register rows of some days, by ref and by bill message."""
    by_ref: dict[str, list[dict[str, Any]]] = {}
    by_bill: dict[str, list[dict[str, Any]]] = {}
    pays: dict[str, dict[str, Any]] = {}
    for d in days:
        result, _rows = await analyse_rows(db, range_from=d, range_to=d)
        for p in result["payments"]:
            pays[p["ref"]] = p
        for r in result["rows"]:
            for ref in r.get("payment_refs") or []:
                by_ref.setdefault(ref, []).append(_row_brief(r))
            if r.get("bill_id"):
                by_bill.setdefault(str(r["bill_id"]), []).append(_row_brief(r))
    return {"by_ref": by_ref, "by_bill": by_bill, "pays": pays}


@proof.get("/search")
async def search_proof(
    request: Request,
    actor: DeskActor,
    q: Annotated[str, Query(min_length=2, max_length=80)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    """Find chat proof by ref, phone, truck, control no. or words (D4), with
    the register rows each hit is linked to."""
    del actor
    db = request.app.state.database.db
    await ensure_indexes(db)
    await proof_search.refresh_keys(db)
    q = q.strip()
    msgs = await proof_search.find_messages(db, q, limit=limit * 2)
    files = await proof_search.find_files(db, q, limit=limit)
    mids = proof_search.unique([m["_id"] for m in msgs] + [i for f in files for i in f.get("message_ids") or []])
    keys = proof_search.query_keys(q)
    pay_docs: dict[str, dict[str, Any]] = {}
    pay_of_msg: dict[str, str] = {}
    ors: list[dict[str, Any]] = [{"message_ids": {"$in": mids}}] if mids else []
    if keys:
        ors.append({"ref": {"$in": keys}})
        ors.append({"control_no": {"$in": keys}})
    if ors:
        async for p in db.chat_payments.find({"$or": ors}).sort([("posted_at", -1)]).limit(limit * 2):
            pay_docs[p["ref"]] = p
            for mid in p.get("message_ids") or []:
                pay_of_msg.setdefault(str(mid), p["ref"])
    days = proof_search.unique(sorted(
        [p.get("day") for p in pay_docs.values() if p.get("day")]
        + [m.get("day") for m in msgs if m.get("day")]
        + [f.get("day") for f in files if f.get("day")], reverse=True))
    maps = await _day_maps(db, days[:_SEARCH_DAYS])

    def rows_for(mid: str | None, ref: str | None) -> list[dict[str, Any]]:
        out = list(maps["by_ref"].get(ref or "", [])) + list(maps["by_bill"].get(mid or "", []))
        seen: set[str] = set()
        return [r for r in out if not (r["id"] in seen or seen.add(r["id"]))]

    payments = []
    for ref, p in pay_docs.items():
        a = maps["pays"].get(ref) or {}
        first = str(p.get("first_message_id") or "")
        payments.append({
            "ref": ref, "day": p.get("day"), "time": a.get("time"), "amount": p.get("amount"),
            "payee": p.get("payee"), "posted_by": a.get("posted_by"), "status": a.get("status"),
            "link_label": a.get("link_label"), "message_id": first,
            "rows": rows_for(None, ref),
        })
    payments.sort(key=lambda x: (x.get("day") or "", x.get("time") or ""), reverse=True)

    messages = []
    for m in msgs:
        mid = str(m["_id"])
        ref = pay_of_msg.get(mid)
        if ref and ref in pay_docs:
            continue  # shown as its payment
        messages.append({
            "id": mid, "day": m.get("day"), "time": m.get("local_time"), "sender": m.get("sender"),
            "snippet": proof_search.snippet(m.get("body"), q), "payment_ref": ref,
            "rows": rows_for(mid, ref),
        })

    file_hits = []
    for f in files:
        fm = [str(i) for i in f.get("message_ids") or []]
        ref = next((pay_of_msg[i] for i in fm if i in pay_of_msg), None)
        rows = [r for i in fm for r in rows_for(i, ref)]
        file_hits.append({
            "sha256": f["sha256"], "name": f.get("name"), "day": f.get("day"),
            "content_type": f.get("content_type"), "stored": bool(f.get("stored")),
            "message_id": fm[0] if fm else None, "payment_ref": ref,
            "snippet": proof_search.snippet(((f.get("scan") or {}).get("text")) or "", q)
            if (f.get("scan") or {}).get("text") else "",
            "rows": list({r["id"]: r for r in rows}.values()),
        })
    return json_safe({
        "q": q,
        "payments": payments[:limit],
        "messages": messages[:limit],
        "files": file_hits[:limit],
        "days_mapped": days[:_SEARCH_DAYS],
        "more_days": max(0, len(days) - _SEARCH_DAYS),
    })


def _read_file(base: Path, doc: dict[str, Any]) -> bytes | None:
    if not doc.get("stored") or not doc.get("path"):
        return None
    path = (base / doc["path"]).resolve()
    if base not in path.parents or not path.is_file():
        return None
    return path.read_bytes()


def _actor_name(actor: dict[str, Any]) -> str:
    return actor.get("full_name") or actor.get("username") or ""


@proof.get("/pack.pdf")
async def proof_pack(
    request: Request,
    actor: DeskActor,
    range_from: Annotated[str, Query(alias="from")],
    range_to: Annotated[str, Query(alias="to")],
    report_id: str | None = None,
    sheet_from: str | None = None,
    sheet_to: str | None = None,
) -> Response:
    """Proof pack of a day or range: KPIs, checks, each linked pair with its
    text and thumbnails, and what is not linked."""
    try:
        import fitz  # noqa: F401 — PyMuPDF, part of the server's "scan" extras
    except ImportError:
        raise ApiError(503, "pack_unavailable",
                       "The server cannot make PDFs (PyMuPDF is not installed)") from None
    db = request.app.state.database.db
    _range(range_from, range_to)
    rows = money = None
    if report_id:
        report = await _load_report(db, report_id, request.app.state.settings)
        start, end = _report_sheets(report, sheet_from, sheet_to, range_from, range_to)
        rows = report_rows(report, start, end)
        money = report_money_in(report, start, end)
    else:
        start, end = _range(sheet_from or range_from, sheet_to or sheet_from or range_to)
    result = await analyse(db, range_from=range_from, range_to=range_to, rows=rows,
                           use_register=report_id is None,
                           sheet_from=start.isoformat(), sheet_to=end.isoformat(), money=money)
    pays = {p["ref"]: p for p in result["payments"]}
    mids: list[str] = []
    for lk in result["links"]:
        for ref in lk.get("payment_refs") or []:
            mids += (pays.get(ref) or {}).get("message_ids", [])  # every posting, as the PROOF column
        if lk.get("bill_id"):
            mids.append(str(lk["bill_id"]))
    oids = _oids(proof_search.unique(mids))
    base = (await resolve_attachments_directory(request.app.state.settings, db)).resolve()
    file_docs = [f async for f in db.chat_files.find(
        {"message_ids": {"$in": oids}, "stored": True},
        {"sha256": 1, "name": 1, "path": 1, "stored": 1, "content_type": 1, "message_ids": 1},
    ).sort([("name", 1)])]
    bodies = {str(m["_id"]): m.get("body") or "" async for m in db.chat_messages.find(
        {"_id": {"$in": oids}}, {"body": 1})}

    def _thumbs() -> dict[str, list[tuple[str, bytes]]]:
        out: dict[str, list[tuple[str, bytes]]] = {}
        wanted = {str(o) for o in oids}
        for f in file_docs:
            ctype = str(f.get("content_type") or "")
            if not ctype.startswith(_PACK_THUMB_TYPES):
                continue
            data = _read_file(base, f)
            jpg = thumbnail(data, ctype) if data else None
            if jpg is None:
                continue
            for mid in f.get("message_ids") or []:
                if str(mid) in wanted:
                    out.setdefault(str(mid), []).append((f.get("name") or "", jpg))
        return out

    thumbs = await asyncio.to_thread(_thumbs)
    batches = [b async for b in db.chat_evidence_batches.find(
        {"range_from": {"$lte": range_to}, "range_to": {"$gte": range_from}},
        {"sources": 1, "uploaded_by_name": 1}).sort([("uploaded_at", -1)]).limit(4)]
    sources = []
    for b in batches:
        for src in b.get("sources") or []:
            kind = "web export" if src.get("kind") == "web" else "phone export"
            sources.append(f"{kind} ({src.get('messages', 0)} messages)")
    inp = PackInput(
        analysis=result, range_from=range_from, range_to=range_to,
        generated_by=_actor_name(actor), generated_at=datetime.now(timezone.utc) + timedelta(hours=3),
        thumbs=thumbs, bodies=bodies, sources=proof_search.unique(sources),
    )
    pdf = await asyncio.to_thread(build_pdf, inp)
    await record_operation_event(
        db, actor=actor, action="proof.pack", request=request, entity_type="proof_range",
        entity_ids=[f"{range_from}..{range_to}"],
        details={"range_from": range_from, "range_to": range_to, "links": len(result["links"]),
                 "thumbnails": sum(len(v) for v in thumbs.values()), "bytes": len(pdf)},
    )
    name = f"Proof pack {fmt_range(range_from, range_to)}.pdf"
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def _safe(text: str | None, n: int = 40) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", (text or "").strip())[:n].strip("-") or "file"


@proof.get("/files.zip")
async def proof_files_zip(
    request: Request,
    actor: DeskActor,
    transaction_id: str | None = None,
    ref: str | None = None,
    range_from: Annotated[str | None, Query(alias="from")] = None,
    range_to: Annotated[str | None, Query(alias="to")] = None,
) -> Response:
    """Every kept chat file of a register row, a payment, or a day / range."""
    db = request.app.state.database.db
    label = ""
    mids: list[Any] = []
    if transaction_id or ref:
        if transaction_id:
            tx = await db.transactions.find_one(
                {"_id": _oid(transaction_id)}, {"date": 1, "import_primary_date": 1}
            )
            if tx is None or not isinstance(tx.get("date"), datetime):
                raise ApiError(404, "not_found", "No such transaction")
            day = register_day(tx)
        else:
            pay_doc = await db.chat_payments.find_one({"ref": ref}, {"day": 1})
            if pay_doc is None or not pay_doc.get("day"):
                raise ApiError(404, "not_found", "No such chat payment")
            day = pay_doc["day"]
        result, _rows = await analyse_rows(db, range_from=day, range_to=day)
        pays = {p["ref"]: p for p in result["payments"]}
        if transaction_id:
            row = next((r for r in result["rows"] if r["id"] == transaction_id), None)
            if row is None:
                raise ApiError(404, "no_proof", "This row has no chat proof")
            refs, bill_ids = list(row.get("payment_refs") or []), [row.get("bill_id")]
            label = f"{day} {row.get('truck') or ''} {row.get('description') or ''}"
        else:
            p = pays.get(ref or "") or {}
            refs, bill_ids = [ref], [p.get("bill_id")]
            label = f"{day} {ref}"
        for r in refs:
            mids += (pays.get(r) or {}).get("message_ids") or []
        mids += [b for b in bill_ids if b]
        query: dict[str, Any] = {"message_ids": {"$in": _oids(mids)}}
    elif range_from and range_to:
        _range(range_from, range_to)
        query = {"day": {"$gte": range_from, "$lte": range_to}}
        label = fmt_range(range_from, range_to)
    else:
        raise ApiError(422, "bad_request", "Give a transaction, a payment ref or a date range")

    files = [f async for f in db.chat_files.find(query, {"sha256": 1, "name": 1, "path": 1, "stored": 1,
                                                          "message_ids": 1, "day": 1})]
    if not files:
        raise ApiError(404, "no_files", "No chat files for this")
    all_mids = _oids(proof_search.unique([m for f in files for m in f.get("message_ids") or []]))
    times = {str(m["_id"]): m async for m in db.chat_messages.find(
        {"_id": {"$in": all_mids}}, {"day": 1, "local_time": 1, "sender": 1})}
    ref_of = {}
    async for p in db.chat_payments.find({"message_ids": {"$in": all_mids}}, {"ref": 1, "message_ids": 1}):
        for m in p.get("message_ids") or []:
            ref_of.setdefault(str(m), p["ref"])
    base = (await resolve_attachments_directory(request.app.state.settings, db)).resolve()

    def _zip() -> tuple[bytes, int, list[str]]:
        import zipfile

        buf = io.BytesIO()
        used: set[str] = set()
        missing: list[str] = []
        n = 0
        with zipfile.ZipFile(buf, "w") as zf:
            for f in sorted(files, key=lambda f: (f.get("day") or "", f.get("name") or "")):
                mid = str((f.get("message_ids") or [""])[0])
                m = times.get(mid) or {}
                hhmm = str(m.get("local_time") or "").replace(":", "")[:4]
                who = ref_of.get(mid) or m.get("sender") or ""
                name = "_".join(x for x in (f.get("day") or m.get("day") or "", hhmm, _safe(who, 24),
                                            _safe(f.get("name"), 80)) if x)
                while name in used:
                    name = "1-" + name
                used.add(name)
                data = _read_file(base, f)
                if data is None:
                    missing.append(f.get("name") or f["sha256"])
                    continue
                packed = name.lower().endswith((".jpg", ".jpeg", ".png", ".zip", ".mp4", ".opus"))
                zf.writestr(name, data, compress_type=zipfile.ZIP_STORED if packed else zipfile.ZIP_DEFLATED)
                n += 1
            if missing:
                zf.writestr("NOT_ON_SERVER.txt", "Files named in the chat but not kept on the server:\n"
                            + "\n".join(missing) + "\n")
        return buf.getvalue(), n, missing

    data, n, missing = await asyncio.to_thread(_zip)
    await record_operation_event(
        db, actor=actor, action="proof.files_zip", request=request, entity_type="proof_files",
        entity_ids=[transaction_id or ref or f"{range_from}..{range_to}"],
        details={"files": n, "missing": len(missing), "bytes": len(data)},
    )
    name = f"Proof files {_safe(label, 60)}.zip"
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
