"""Desktop chase / inbox / link helpers for receipt follow-up."""

from __future__ import annotations

from typing import Any

from tahmeed.services.api_client import api_client


async def list_chase() -> list[dict[str, Any]]:
    payload = await api_client.request("GET", "v1/receipts/chase")
    return list(payload.get("items") or [])


async def list_requests(
    *,
    preset: str = "open",
    ownership: str = "",
    q: str = "",
    overdue_hours: float = 48.0,
    reminder_threshold: int = 3,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "preset": preset,
        "overdue_hours": overdue_hours,
        "reminder_threshold": reminder_threshold,
    }
    needle = (q or ownership or "").strip()
    if needle:
        params["q"] = needle
    payload = await api_client.request(
        "GET",
        "v1/receipts/requests",
        params=params,
    )
    return list(payload.get("items") or [])


async def get_compliance(
    *,
    overdue_hours: float = 48.0,
    reminder_threshold: int = 3,
    ownership: str = "",
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "overdue_hours": overdue_hours,
        "reminder_threshold": reminder_threshold,
    }
    if ownership.strip():
        params["ownership"] = ownership.strip()
    return await api_client.request(
        "GET",
        "v1/receipts/compliance",
        params=params,
    )


async def get_person_receipt_dossier(
    ownership: str,
    *,
    date_from: str = "",
    date_to: str = "",
    overdue_hours: float = 48.0,
    reminder_threshold: int = 3,
    entry_limit: int = 500,
    request_limit: int = 400,
    file_limit: int = 200,
) -> dict[str, Any]:
    """Person dossier: stats + needed + entries + submitted + parked + rejected."""
    name = (ownership or "").strip()
    if not name:
        raise ValueError("ownership is required")
    from urllib.parse import quote

    params: dict[str, Any] = {
        "overdue_hours": overdue_hours,
        "reminder_threshold": reminder_threshold,
        "entry_limit": max(1, min(int(entry_limit or 500), 2000)),
        "request_limit": max(1, min(int(request_limit or 400), 1000)),
        "file_limit": max(1, min(int(file_limit or 200), 500)),
    }
    if date_from.strip():
        params["date_from"] = date_from.strip()
    if date_to.strip():
        params["date_to"] = date_to.strip()
    return await api_client.request(
        "GET",
        f"v1/receipts/people/{quote(name, safe='')}",
        params=params,
    )


async def list_receipt_day_summaries(
    *,
    date_from: str = "",
    date_to: str = "",
    cashier_id: str = "",
    limit: int = 40,
    offset: int = 0,
) -> dict[str, Any]:
    """Main tab day rows page: ``items``, ``total``, ``has_more``, ``offset``."""
    params: dict[str, Any] = {
        "limit": max(1, min(int(limit or 40), 500)),
        "offset": max(0, int(offset or 0)),
    }
    if date_from.strip():
        params["date_from"] = date_from.strip()
    if date_to.strip():
        params["date_to"] = date_to.strip()
    if cashier_id.strip():
        params["cashier_id"] = cashier_id.strip()
    payload = await api_client.request(
        "GET", "v1/receipts/day-summaries", params=params
    )
    return dict(payload or {})


async def list_receipt_day_entries(
    *,
    day: str,
    cashier_id: str = "",
    ownership: str = "",
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Main drill: entries for one register day (status + attachment refs)."""
    day_key = (day or "").strip()
    if not day_key:
        raise ValueError("day is required (YYYY-MM-DD)")
    params: dict[str, Any] = {
        "day": day_key,
        "limit": max(1, min(int(limit or 500), 2000)),
    }
    if cashier_id.strip():
        params["cashier_id"] = cashier_id.strip()
    if ownership.strip():
        params["ownership"] = ownership.strip()
    payload = await api_client.request(
        "GET", "v1/receipts/day-entries", params=params
    )
    return list(payload.get("items") or [])


async def list_receipt_entries(
    *,
    date_from: str = "",
    date_to: str = "",
    status: str = "all",
    cashier_id: str = "",
    ownership: str = "",
    limit: int = 500,
) -> list[dict[str, Any]]:
    """View all: flat entries across a date range with optional status/ownership."""
    params: dict[str, Any] = {
        "status": (status or "all").strip() or "all",
        "limit": max(1, min(int(limit or 500), 2000)),
    }
    if date_from.strip():
        params["date_from"] = date_from.strip()
    if date_to.strip():
        params["date_to"] = date_to.strip()
    if cashier_id.strip():
        params["cashier_id"] = cashier_id.strip()
    if ownership.strip():
        params["ownership"] = ownership.strip()
    payload = await api_client.request("GET", "v1/receipts/entries", params=params)
    return list(payload.get("items") or [])


async def list_inbox(
    *,
    status: str = "parked",
    unmatched_only: bool = False,
    ownership: str = "",
) -> list[dict[str, Any]]:
    if status == "quarantine":
        payload = await api_client.request("GET", "v1/receipts/quarantine")
        return list(payload.get("items") or [])
    params: dict[str, Any] = {
        "status": status,
        "unmatched_only": "true" if unmatched_only else "false",
    }
    if ownership.strip():
        params["ownership"] = ownership.strip()
    payload = await api_client.request(
        "GET",
        "v1/receipts/inbox",
        params=params,
    )
    return list(payload.get("items") or [])


async def list_receipt_library(
    *,
    date_from: str = "",
    date_to: str = "",
    item: str = "",
    payee: str = "",
    ownership: str = "",
    status: str = "all",
    limit: int = 200,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "status": status or "all",
        "limit": limit,
    }
    if date_from.strip():
        params["date_from"] = date_from.strip()
    if date_to.strip():
        params["date_to"] = date_to.strip()
    if item.strip():
        params["item"] = item.strip()
    if payee.strip():
        params["payee"] = payee.strip()
    if ownership.strip():
        params["ownership"] = ownership.strip()
    payload = await api_client.request("GET", "v1/receipts/library", params=params)
    return list(payload.get("items") or [])


async def fetch_receipt_file_meta(file_id: str) -> dict[str, Any]:
    """Viewer chrome for a receipt file (filename, mime, status, links)."""
    fid = (file_id or "").strip()
    if not fid:
        raise ValueError("File id is required")
    return await api_client.request("GET", f"v1/receipts/files/{fid}/meta")


async def fetch_receipt_file_bytes(
    file_id: str,
    *,
    on_bytes: Any | None = None,
    should_cancel: Any | None = None,
    size_hint: int = 0,
) -> tuple[bytes, dict[str, str]]:
    """Return raw bytes + useful headers for the shared desk viewer.

    Files come down as parallel ``Range`` pieces; with *size_hint* (size from
    the listing) every piece is requested at once. ``on_bytes(n)`` is called
    as each piece lands.
    """
    from tahmeed.services.chunked_transfer import download_segmented

    fid = (file_id or "").strip()
    if not fid:
        raise ValueError("File id is required")
    body, headers = await download_segmented(
        f"v1/receipts/files/{fid}/open",
        on_bytes=on_bytes,
        should_cancel=should_cancel,
        size_hint=int(size_hint or 0),
    )
    filename = ""
    disposition = headers.get("content-disposition") or ""
    if "filename=" in disposition:
        filename = disposition.split("filename=", 1)[-1].strip().strip('"')
    meta = {
        "content_type": headers.get("content-type") or "application/octet-stream",
        "filename": filename,
        "content_length": headers.get("content-length") or "",
    }
    return body, meta


async def approve_files(file_ids: list[str]) -> dict[str, Any]:
    return await api_client.request(
        "POST",
        "v1/receipts/files/approve",
        json={"file_ids": file_ids},
    )


async def reject_files(file_ids: list[str], reason: str) -> dict[str, Any]:
    return await api_client.request(
        "POST",
        "v1/receipts/files/reject",
        json={"file_ids": file_ids, "reason": reason},
    )


async def still_request_linked_entries(
    file_id: str,
    transaction_ids: list[str],
    *,
    note: str,
    notify: bool = True,
) -> dict[str, Any]:
    """Carve out linked row(s): reopen chase + optional re-notify."""
    return await api_client.request(
        "POST",
        f"v1/receipts/files/{file_id}/still-request",
        json={
            "transaction_ids": list(transaction_ids),
            "note": note,
            "notify": bool(notify),
        },
    )


async def search_link_candidates(
    *,
    ownership: str = "",
    amount: float | None = None,
    needed_only: bool = False,
    today: bool = False,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {}
    if ownership.strip():
        params["ownership"] = ownership.strip()
    if amount is not None:
        params["amount"] = amount
    if needed_only:
        params["needed_only"] = "true"
    if today:
        params["today"] = "true"
    payload = await api_client.request(
        "GET", "v1/receipts/link-candidates", params=params or None
    )
    return list(payload.get("items") or [])


async def link_files(
    file_ids: list[str],
    transaction_ids: list[str],
    *,
    partial: bool = False,
    partial_note: str = "",
) -> dict[str, Any]:
    return await api_client.request(
        "POST",
        "v1/receipts/link",
        json={
            "file_ids": file_ids,
            "transaction_ids": transaction_ids,
            "partial": partial,
            "partial_note": partial_note,
        },
    )


def _multipart_files(paths: list[str]) -> tuple[list[Any], list[Any]]:
    """Open local paths as httpx multipart ``files``; caller must close handles."""
    import mimetypes
    from pathlib import Path

    files: list[Any] = []
    handles: list[Any] = []
    for raw in paths:
        path = Path(raw)
        if not path.is_file():
            continue
        handle = path.open("rb")
        handles.append(handle)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        files.append(("files", (path.name, handle, mime)))
    return files, handles


def _new_progress(paths: list[str], on_progress: Any | None) -> Any | None:
    from pathlib import Path

    from tahmeed.services.chunked_transfer import TransferProgress

    if on_progress is None:
        return None
    sizes = [Path(p).stat().st_size for p in paths if Path(p).is_file()]
    return TransferProgress(
        bytes_total=sum(sizes), files_total=len(sizes), on_progress=on_progress
    )


async def _post_receipt_upload(
    path: str,
    paths: list[str],
    data: dict[str, str],
    *,
    on_progress: Any | None,
    should_cancel: Any | None,
) -> dict[str, Any]:
    """Stage files in parallel chunks, then POST ``upload_ids`` to *path*.

    Falls back to one multipart POST when the server predates chunked uploads.
    ``on_progress(TransferSnapshot)`` gets live byte counts, speed and ETA.
    """
    import httpx

    from tahmeed.services.chunked_transfer import (
        progress_heartbeat,
        stage_files,
        staged_form,
    )

    from pathlib import Path

    readable = [p for p in paths if Path(p).is_file()]
    if not readable:
        raise ValueError("No readable files selected")
    progress = _new_progress(readable, on_progress)
    upload_ids, uploader = await stage_files(
        readable, progress=progress, should_cancel=should_cancel
    )
    if upload_ids is None:
        files, handles = _multipart_files(readable)
        try:
            if progress is not None:
                progress.set_phase("uploading", current="sending as one request")
            result = await api_client.request(
                "POST",
                path,
                files=files,
                data=data,
                timeout=httpx.Timeout(600.0, connect=10.0),
            )
        finally:
            for handle in handles:
                handle.close()
        if progress is not None:
            progress.add_bytes(progress.bytes_total - progress.bytes_done)
            progress.set_phase("done")
        return result

    if should_cancel is not None and should_cancel():
        await uploader.discard_all()
        raise InterruptedError("Upload cancelled")
    if progress is not None:
        progress.set_phase("finishing")
    try:
        async with progress_heartbeat(progress):
            result = await api_client.request(
                "POST",
                path,
                data={**data, "upload_ids": staged_form(upload_ids)},
                # Server reads + validates + stores every file in this call.
                timeout=httpx.Timeout(600.0, connect=10.0),
            )
    except Exception:
        await uploader.discard_all()
        raise
    if progress is not None:
        progress.set_phase("done")
    return result


async def upload_parked_files(
    paths: list[str],
    *,
    ownership: str = "",
    on_progress: Any | None = None,
    should_cancel: Any | None = None,
) -> dict[str, Any]:
    """Early drop into parked inbox (no request/tx). Atomic on server.

    Optional ``ownership`` stamps intended_ownership for person-scoped Inbox.
    Large files are sent as parallel chunks (no size cap).
    """
    data: dict[str, str] = {}
    own = (ownership or "").strip()
    if own:
        data["ownership"] = own
    return await _post_receipt_upload(
        "v1/receipts/files/upload",
        paths,
        data,
        on_progress=on_progress,
        should_cancel=should_cancel,
    )


async def upload_and_link_files(
    paths: list[str],
    transaction_ids: list[str],
    *,
    partial: bool = False,
    partial_note: str = "",
    on_progress: Any | None = None,
    should_cancel: Any | None = None,
) -> dict[str, Any]:
    """Atomic park + link (server rolls back parked files if link fails).

    Large files are sent as parallel chunks (no size cap).
    """
    import json

    tx_ids = [str(t).strip() for t in transaction_ids if str(t).strip()]
    if not tx_ids:
        raise ValueError("No transactions selected")
    return await _post_receipt_upload(
        "v1/receipts/upload-and-link",
        paths,
        {
            "transaction_ids": json.dumps(tx_ids),
            "partial": "true" if partial else "false",
            "partial_note": partial_note or "",
        },
        on_progress=on_progress,
        should_cancel=should_cancel,
    )


async def mark_reminded(
    *, ownership: str = "", request_ids: list[str] | None = None
) -> int:
    payload = await api_client.request(
        "POST",
        "v1/receipts/mark-reminded",
        json={"ownership": ownership, "request_ids": list(request_ids or [])},
    )
    return int(payload.get("updated") or 0)


async def waive_receipts(
    *,
    reason: str,
    request_ids: list[str] | None = None,
    transaction_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Desk waive — accept no receipt / lost for selected entries or requests."""
    return await api_client.request(
        "POST",
        "v1/receipts/waive",
        json={
            "reason": reason,
            "request_ids": list(request_ids or []),
            "transaction_ids": list(transaction_ids or []),
        },
    )


async def undo_waive_receipts(
    *,
    request_ids: list[str] | None = None,
    transaction_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Desk undo-waive — reopen selected waived entries or requests."""
    return await api_client.request(
        "POST",
        "v1/receipts/undo-waive",
        json={
            "request_ids": list(request_ids or []),
            "transaction_ids": list(transaction_ids or []),
        },
    )


def _pack_item_list(item: str = "", items: list[str] | None = None) -> list[str]:
    item_list = [p.strip() for p in (items or []) if p and p.strip()]
    if item.strip() and item.strip() not in item_list:
        for part in item.split(","):
            part = part.strip()
            if part and part not in item_list:
                item_list.append(part)
    return item_list


def _pack_response_meta(response: Any) -> dict[str, str]:
    meta = {
        "sha256": response.headers.get("x-pack-sha256") or "",
        "export_id": response.headers.get("x-export-id") or "",
        "rows": response.headers.get("x-pack-rows") or "",
        "with_file": response.headers.get("x-pack-with-file") or "",
        "without_file": response.headers.get("x-pack-without-file") or "",
        "files": response.headers.get("x-pack-files") or "",
        "missing": response.headers.get("x-pack-missing") or "",
        "filename": "",
    }
    disposition = response.headers.get("content-disposition") or ""
    if "filename=" in disposition:
        meta["filename"] = disposition.split("filename=", 1)[-1].strip().strip('"')
    return meta


async def download_evidence_pack(
    *,
    date_from: str,
    date_to: str,
    item: str = "",
    items: list[str] | None = None,
    payee: str = "",
    ownership: str = "",
    approved_only: bool = False,
) -> tuple[bytes, dict[str, str]]:
    """Return ZIP bytes and response header metadata (sha256, export id, counts)."""
    import httpx

    item_list = _pack_item_list(item, items)
    response = await api_client.request_response(
        "POST",
        "v1/receipts/evidence-pack",
        json={
            "date_from": date_from,
            "date_to": date_to,
            "item": item_list[0] if len(item_list) == 1 else "",
            "items": item_list,
            "payee": payee,
            "ownership": ownership,
            "approved_only": approved_only,
        },
        timeout=httpx.Timeout(180.0, connect=5.0),
    )
    return response.content, _pack_response_meta(response)


async def rematerialize_files(
    *, file_ids: list[str] | None = None, transaction_id: str = ""
) -> dict[str, Any]:
    """Refresh approved/ browse copies for file ids and/or one transaction."""
    return await api_client.request(
        "POST",
        "v1/receipts/files/rematerialize",
        json={
            "file_ids": list(file_ids or []),
            "transaction_id": (transaction_id or "").strip(),
        },
    )


async def download_consolidate_pack(
    *,
    date_from: str,
    date_to: str,
    item: str = "",
    items: list[str] | None = None,
    payee: str = "",
    ownership: str = "",
    approved_only: bool = True,
) -> tuple[bytes, dict[str, str]]:
    """Files-only consolidate ZIP for Library / inquiry downloads."""
    import httpx

    item_list = _pack_item_list(item, items)
    response = await api_client.request_response(
        "POST",
        "v1/receipts/files/consolidate",
        json={
            "date_from": date_from,
            "date_to": date_to,
            "item": item_list[0] if len(item_list) == 1 else "",
            "items": item_list,
            "payee": payee,
            "ownership": ownership,
            "approved_only": approved_only,
        },
        timeout=httpx.Timeout(180.0, connect=5.0),
    )
    return response.content, _pack_response_meta(response)


async def list_evidence_exports() -> list[dict[str, Any]]:
    payload = await api_client.request("GET", "v1/receipts/evidence-exports")
    return list(payload.get("items") or [])
