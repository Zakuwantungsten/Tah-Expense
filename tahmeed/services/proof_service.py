"""Payment Proof (accountant desk): WhatsApp exports matched to the register.

Thin client for ``/v1/proof/*``. The analysis of a range is cached for a
short while so the Proof page, the register PROOF column and the sidebar
badge share one server call per date.
"""

from __future__ import annotations

import time
from datetime import date
from typing import Any, Callable

from tahmeed.services.api_client import api_client

MAX_RANGE_DAYS = 4
_CACHE_SECONDS = 60.0
_cache: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}


def _iso(d: date | str) -> str:
    return d if isinstance(d, str) else d.isoformat()


def invalidate(day_from: date | str | None = None, day_to: date | str | None = None) -> None:
    """Forget cached analyses (all, or those overlapping ``day_from..day_to``)."""
    if day_from is None:
        _cache.clear()
        return
    lo, hi = _iso(day_from), _iso(day_to or day_from)
    # Chat days or reconciled day overlapping: both change with a register edit.
    for key in [k for k in _cache if not (k[1] < lo or k[0] > hi) or (k[3] and lo <= k[3][:10] <= hi)]:
        _cache.pop(key, None)


async def get_analysis(
    day_from: date | str,
    day_to: date | str,
    *,
    report_id: str | None = None,
    fresh: bool = False,
    sheet: date | str | None = None,
    unsaved: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Chat of ``day_from..day_to`` (the WhatsApp export) against the register
    rows of the reconciled day ``sheet`` (default: the same days).
    ``unsaved``: register rows not saved yet (this PC's draft), counted too."""
    key = (_iso(day_from), _iso(day_to), report_id or "", _iso(sheet) if sheet else "")
    if unsaved:
        import hashlib
        import json

        digest = hashlib.sha1(json.dumps(unsaved, sort_keys=True, default=str).encode()).hexdigest()[:12]
        key = (*key[:3], f"{key[3]}#{digest}")
    hit = _cache.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < _CACHE_SECONDS:
        return hit[1]
    params: dict[str, Any] = {"from": key[0], "to": key[1]}
    if report_id:
        params["report_id"] = report_id
    if sheet:
        params["sheet_from"] = params["sheet_to"] = _iso(sheet)
    if unsaved:
        remember_drafts(unsaved)
        body = {"range_from": key[0], "range_to": key[1], "report_id": report_id,
                "sheet_from": params.get("sheet_from"), "sheet_to": params.get("sheet_to"), "unsaved": unsaved}
        result = await api_client.request("POST", "v1/proof/analysis", json=body)
    else:
        result = await api_client.request("GET", "v1/proof/analysis", params=params)
    _cache[key] = (time.monotonic(), result)
    return result


# This PC's unsaved register rows last sent with an analysis (client_row_id → row):
# a link or unlink on them carries them, so the server knows their amounts.
_drafts: dict[str, dict[str, Any]] = {}


def remember_drafts(rows: list[dict[str, Any]]) -> None:
    for r in rows:
        if r.get("client_row_id"):
            _drafts[str(r["client_row_id"])] = r


def drafts_for(*id_lists: list[str] | None) -> list[dict[str, Any]]:
    """The draft rows to send with a link or unlink: all known, when any id is a draft."""
    if any(str(i).startswith("unsaved:") for ids in id_lists for i in ids or []):
        return list(_drafts.values())
    return []


async def list_batches(day_from: date | str, day_to: date | str) -> list[dict[str, Any]]:
    payload = await api_client.request(
        "GET", "v1/proof/batches", params={"from": _iso(day_from), "to": _iso(day_to)}
    )
    return list((payload or {}).get("items") or [])


async def get_batch(batch_id: str) -> dict[str, Any]:
    return await api_client.request("GET", f"v1/proof/batches/{batch_id}")


async def create_batch(
    upload_ids: list[str],
    day_from: date | str,
    day_to: date | str,
    *,
    lookback_hours: int,
    scan: bool,
) -> dict[str, Any]:
    result = await api_client.request(
        "POST",
        "v1/proof/batches",
        json={
            "upload_ids": upload_ids,
            "range_from": _iso(day_from),
            "range_to": _iso(day_to),
            "lookback_hours": lookback_hours,
            "scan": scan,
        },
        timeout=600.0,
    )
    invalidate(day_from, day_to)
    return result


async def list_reports(day_from: date | str, day_to: date | str) -> list[dict[str, Any]]:
    payload = await api_client.request(
        "GET", "v1/proof/reports", params={"from": _iso(day_from), "to": _iso(day_to)}
    )
    return list((payload or {}).get("items") or [])


async def preview_report(upload_id: str, day_from: date | str, day_to: date | str) -> dict[str, Any]:
    """Read an uploaded report Excel without keeping it: summary and the
    problem lines (no date / no description) to fix or skip first."""
    return await api_client.request(
        "POST", "v1/proof/reports/preview",
        json={"upload_id": upload_id, "range_from": _iso(day_from), "range_to": _iso(day_to)},
        timeout=300.0,
    )


async def create_report(upload_id: str, day_from: date | str, day_to: date | str, *,
                        fixes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    result = await api_client.request(
        "POST",
        "v1/proof/reports",
        json={"upload_id": upload_id, "range_from": _iso(day_from), "range_to": _iso(day_to),
              "fixes": list(fixes or [])},
        timeout=300.0,
    )
    invalidate(day_from, day_to)
    return result


async def get_context(
    message_id: str, *, around: int = 5, whole_day: bool = False
) -> dict[str, Any]:
    params: dict[str, Any] = {"around": around}
    if whole_day:
        params["whole_day"] = "true"
    return await api_client.request(
        "GET", f"v1/proof/messages/{message_id}/context", params=params
    )


async def get_transaction_proof(transaction_id: str) -> dict[str, Any]:
    return await api_client.request("GET", f"v1/proof/transactions/{transaction_id}")


async def get_file(sha256: str) -> dict[str, Any]:
    return await api_client.request("GET", f"v1/proof/files/{sha256}")


async def get_file_bytes(
    sha256: str, *, on_bytes: Callable[[int], None] | None = None
) -> tuple[bytes, dict[str, str]]:
    from tahmeed.services.chunked_transfer import download_segmented

    return await download_segmented(f"v1/proof/files/{sha256}/content", on_bytes=on_bytes)


async def rescan_file(sha256: str) -> None:
    await api_client.request("POST", f"v1/proof/files/{sha256}/rescan")
    invalidate()


# ── manual work (Phase 5) ────────────────────────────────────────────────

DIFF_REASONS = {
    "cash-out": "Cash-out / withdrawal fee",
    "deduction": "Deduction on bill",
    "partial": "Partial payment",
    "other": "Other (explain)",
}


def _changed(result: dict[str, Any]) -> dict[str, Any]:
    """Every manual action changes the days it touched: drop cached analyses
    and tell open proof views to reload."""
    invalidate()
    from tahmeed.ui.accountant.proof.events import proof_events

    proof_events.emit_changed(result.get("range_from"), result.get("range_to"))
    return result


# ── paid sheets: the Excel (or pasted list) a payment paid ─────────────────


def _sheet_source(*, path: str | None = None, text: str | None = None) -> dict[str, Any]:
    import base64
    from pathlib import Path

    if path:
        p = Path(path)
        return {"name": p.name, "content_b64": base64.b64encode(p.read_bytes()).decode("ascii")}
    return {"name": "Pasted list", "text": text or ""}


async def read_paid_sheet(*, path: str | None = None, text: str | None = None) -> list[dict[str, Any]]:
    """The blocks the server reads from an Excel or pasted lines (not kept)."""
    result = await api_client.request("POST", "v1/proof/paid-sheets/read",
                                      json=_sheet_source(path=path, text=text), timeout=120.0)
    return list((result or {}).get("blocks") or [])


async def create_paid_sheet(
    day_from: date | str, day_to: date | str, *, path: str | None = None, text: str | None = None,
    blocks: list[dict[str, Any]] | None = None, payment_refs: list[str] | None = None,
    message_id: str | None = None, name: str | None = None,
) -> dict[str, Any]:
    body = {**_sheet_source(path=path, text=text), "range_from": _iso(day_from), "range_to": _iso(day_to),
            "payment_refs": list(payment_refs or []), "message_id": message_id}
    if name:
        body["name"] = name
    if blocks is not None:
        body["blocks"] = blocks
    return _changed(await api_client.request("POST", "v1/proof/paid-sheets", json=body, timeout=300.0))


async def list_paid_sheets(day_from: date | str, day_to: date | str) -> list[dict[str, Any]]:
    payload = await api_client.request(
        "GET", "v1/proof/paid-sheets", params={"from": _iso(day_from), "to": _iso(day_to)})
    return list((payload or {}).get("items") or [])


async def delete_paid_sheet(sheet_id: str) -> dict[str, Any]:
    return _changed(await api_client.request("DELETE", f"v1/proof/paid-sheets/{sheet_id}", timeout=300.0))


async def create_link(
    transaction_ids: list[str],
    payment_refs: list[str],
    *,
    diff_reason: str | None = None,
    note: str = "",
    accepted: bool = False,
) -> dict[str, Any]:
    return _changed(await api_client.request("POST", "v1/proof/links", json={
        "transaction_ids": transaction_ids, "payment_refs": payment_refs,
        "diff_reason": diff_reason, "note": note, "accepted": accepted,
        "unsaved": drafts_for(transaction_ids),
    }))


async def unlink(link_id: str, transaction_ids: list[str], payment_refs: list[str], reason: str, *,
                 keep_ids: list[str] | None = None, keep_refs: list[str] | None = None) -> dict[str, Any]:
    """Unlink ``transaction_ids`` x ``payment_refs``. ``keep_ids`` x ``keep_refs``:
    the rest of the group, which stays linked (both empty: the whole group goes)."""
    return _changed(await api_client.request("POST", "v1/proof/unlink", json={
        "link_id": link_id, "transaction_ids": transaction_ids,
        "payment_refs": payment_refs, "reason": reason,
        "keep_ids": list(keep_ids or []), "keep_refs": list(keep_refs or []),
        "unsaved": drafts_for(transaction_ids, keep_ids),
    }))


async def set_status(target: str, ids: list[str], status: str, *, note: str = "",
                     file_sha256: str | None = None) -> dict[str, Any]:
    return _changed(await api_client.request("POST", "v1/proof/statuses", json={
        "target": target, "ids": ids, "status": status, "note": note, "file_sha256": file_sha256,
    }))


async def reopen(transaction_ids: list[str], reason: str) -> dict[str, Any]:
    return await api_client.request("POST", "v1/proof/reopen", json={
        "transaction_ids": transaction_ids, "reason": reason,
    })


async def history(*, transaction_id: str | None = None, ref: str | None = None) -> list[dict[str, Any]]:
    params = {k: v for k, v in (("transaction_id", transaction_id), ("ref", ref)) if v}
    payload = await api_client.request("GET", "v1/proof/history", params=params)
    return list(payload.get("events") or [])


async def candidates(ref: str, *, days: int = 3, report_id: str | None = None,
                     sheet: date | str | None = None) -> dict[str, Any]:
    """Rows around a payment, scored; the lines of a kept report when ``report_id``;
    the rows of the reconciled day ``sheet`` (back-dated ones too) when given."""
    params: dict[str, Any] = {"days": days}
    if report_id:
        params["report_id"] = report_id
    if sheet:
        params["sheet_from"] = params["sheet_to"] = _iso(sheet)
    return await api_client.request("GET", f"v1/proof/payments/{ref}/candidates", params=params)


# ── search and export (Phase 6) ──────────────────────────────────────────

_EXPORT_TIMEOUT = 300.0  # a pack builds thumbnails of every linked picture


async def search(q: str, *, limit: int = 20) -> dict[str, Any]:
    """Chat proof by ref, phone, truck, control no. or words, with the register
    rows each hit is linked to."""
    return await api_client.request("GET", "v1/proof/search", params={"q": q, "limit": limit})


def _filename(headers: Any, fallback: str) -> str:
    import re
    from urllib.parse import unquote

    cd = headers.get("content-disposition") or ""
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)"?', cd)
    return unquote(m.group(1)) if m else fallback


async def proof_pack(start: date, end: date, *, report_id: str | None = None,
                     sheet: date | None = None) -> tuple[bytes, str]:
    """The proof pack PDF of a range and its file name."""
    params: dict[str, Any] = {"from": start.isoformat(), "to": end.isoformat()}
    if report_id:
        params["report_id"] = report_id
    if sheet:
        params["sheet_from"] = params["sheet_to"] = sheet.isoformat()
    r = await api_client.request_response("GET", "v1/proof/pack.pdf", params=params, timeout=_EXPORT_TIMEOUT)
    return r.content, _filename(r.headers, "Proof pack.pdf")


async def files_zip(*, transaction_id: str | None = None, ref: str | None = None,
                    start: date | None = None, end: date | None = None) -> tuple[bytes, str]:
    """Every kept chat file of a register row, a payment, or a range, zipped."""
    params: dict[str, Any] = {}
    if transaction_id:
        params["transaction_id"] = transaction_id
    elif ref:
        params["ref"] = ref
    elif start and end:
        params.update({"from": start.isoformat(), "to": end.isoformat()})
    r = await api_client.request_response("GET", "v1/proof/files.zip", params=params, timeout=_EXPORT_TIMEOUT)
    return r.content, _filename(r.headers, "Proof files.zip")


__all__ = [
    "DIFF_REASONS",
    "files_zip",
    "proof_pack",
    "search",
    "MAX_RANGE_DAYS",
    "candidates",
    "preview_report",
    "create_link",
    "create_paid_sheet",
    "delete_paid_sheet",
    "list_paid_sheets",
    "read_paid_sheet",
    "history",
    "reopen",
    "set_status",
    "unlink",
    "create_batch",
    "create_report",
    "get_analysis",
    "get_batch",
    "get_context",
    "get_file",
    "get_file_bytes",
    "get_transaction_proof",
    "invalidate",
    "list_batches",
    "list_reports",
    "load_for_viewer",
    "rescan_file",
]


async def load_for_viewer(sha256: str) -> tuple[dict[str, Any], bytes | None, dict[str, Any] | None]:
    """``ReceiptFileViewer`` loader: meta in the receipt shape, then the bytes."""
    doc = await get_file(sha256)
    meta = {
        "original_filename": doc.get("name") or sha256[:12],
        "content_type": doc.get("content_type") or "",
        "size": doc.get("size") or 0,
        "file_present": bool(doc.get("stored")) and doc.get("on_disk", True),
    }
    if not meta["file_present"]:
        return meta, b"", {}
    payload, headers = await get_file_bytes(sha256)
    return meta, payload, headers
