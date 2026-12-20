"""Desktop API client for Paperwork → Records (Phase 2+)."""

from __future__ import annotations

from typing import Any

from tahmeed.services.api_client import api_client


async def list_destinations() -> dict[str, Any]:
    return await api_client.request("GET", "v1/receipts/records/destinations")


async def list_custom_folders() -> list[dict[str, Any]]:
    payload = await api_client.request("GET", "v1/receipts/records/folders")
    return list((payload or {}).get("items") or [])


async def create_custom_folder(
    label: str, *, parent_id: str | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"label": label}
    if parent_id:
        body["parent_id"] = parent_id
    return await api_client.request(
        "POST",
        "v1/receipts/records/folders",
        json=body,
    )


async def rename_custom_folder(folder_id: str, label: str) -> dict[str, Any]:
    return await api_client.request(
        "PATCH",
        f"v1/receipts/records/folders/{folder_id}",
        json={"label": label},
    )


async def delete_custom_folder(
    folder_id: str, *, cascade: bool = False
) -> dict[str, Any]:
    return await api_client.request(
        "DELETE",
        f"v1/receipts/records/folders/{folder_id}",
        params={"cascade": "true" if cascade else "false"},
    )


async def move_custom_folder(folder_id: str, parent_id: str = "") -> dict[str, Any]:
    """Relocate a custom folder (and everything in it) under *parent_id*.

    Empty *parent_id* = top level of Custom.
    """
    return await api_client.request(
        "POST",
        f"v1/receipts/records/folders/{folder_id}/move",
        json={"parent_id": parent_id or ""},
    )


async def list_record_files(
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    q: str = "",
    date_from: str = "",
    date_to: str = "",
    limit: int = 200,
    offset: int = 0,
    include_subfolders: bool = False,
    grouping: str = "",
) -> list[dict[str, Any]]:
    """*grouping*: comma list of ``day,month,year,flat`` to limit by mode."""
    params: dict[str, Any] = {
        "limit": max(1, min(int(limit), 2000)),
        "offset": max(0, int(offset or 0)),
    }
    if include_subfolders:
        params["include_subfolders"] = "true"
    if kind:
        params["kind"] = kind
    if ref_key:
        params["ref_key"] = ref_key
    if folder_id:
        params["folder_id"] = folder_id
    if q:
        params["q"] = q
    if date_from:
        params["date_from"] = date_from
    if date_to:
        params["date_to"] = date_to
    if grouping:
        params["grouping"] = grouping
    payload = await api_client.request(
        "GET", "v1/receipts/records/files", params=params
    )
    return list((payload or {}).get("items") or [])


async def list_all_record_files(
    *, page_size: int = 2000, max_rows: int = 50_000, **filters: Any
) -> list[dict[str, Any]]:
    """Every file matching ``filters``: follows offset pages past the 2000 cap."""
    out: list[dict[str, Any]] = []
    offset = 0
    while len(out) < max_rows:
        page = await list_record_files(limit=page_size, offset=offset, **filters)
        out.extend(page)
        if len(page) < page_size:
            break
        offset += page_size
    return out


async def list_record_months(
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    include_subfolders: bool = False,
) -> list[dict[str, Any]]:
    """Filing months (``month_key``, ``year``, ``file_count``, ``total_size``)."""
    params: dict[str, Any] = {}
    if kind:
        params["kind"] = kind
    if ref_key:
        params["ref_key"] = ref_key
    if folder_id:
        params["folder_id"] = folder_id
    if include_subfolders:
        params["include_subfolders"] = "true"
    payload = await api_client.request(
        "GET", "v1/receipts/records/months", params=params
    )
    return list((payload or {}).get("items") or [])


async def list_record_periods(
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    include_subfolders: bool = False,
) -> list[dict[str, Any]]:
    """(``grouping``, ``period_key``, ``file_count``, ``total_size``) buckets.

    ``period_key``: ``YYYY-MM-DD`` (day), ``YYYY-MM`` (month), ``YYYY`` (year),
    ``""`` (flat) or ``unknown``.
    """
    params: dict[str, Any] = {}
    if kind:
        params["kind"] = kind
    if ref_key:
        params["ref_key"] = ref_key
    if folder_id:
        params["folder_id"] = folder_id
    if include_subfolders:
        params["include_subfolders"] = "true"
    payload = await api_client.request(
        "GET", "v1/receipts/records/periods", params=params
    )
    return list((payload or {}).get("items") or [])


async def discard_record_upload_batch(file_ids: list[str]) -> dict[str, Any]:
    """Roll back Records file ids after a failed / cancelled multi-upload."""
    ids = [str(x).strip() for x in file_ids if str(x or "").strip()]
    if not ids:
        return {"discarded": 0, "requested": 0}
    return await api_client.request(
        "POST",
        "v1/receipts/records/discard-batch",
        json={"file_ids": ids},
    )


async def move_record_files(
    file_ids: list[str],
    *,
    kind: str,
    ref_key: str = "",
    folder_id: str = "",
    file_date: str = "",
) -> dict[str, Any]:
    """Cut → Paste: move Records files into another destination.

    *file_date* (YYYY-MM-DD) also re-files them under that filing month.
    """
    ids = [str(x).strip() for x in file_ids if str(x or "").strip()]
    if not ids:
        return {"moved": 0, "skipped": 0, "requested": 0}
    body: dict[str, Any] = {
        "file_ids": ids,
        "kind": kind,
        "ref_key": ref_key,
        "folder_id": folder_id,
    }
    if file_date:
        body["file_date"] = file_date
    return await api_client.request("POST", "v1/receipts/records/move", json=body)


async def trash_record_files(file_ids: list[str]) -> dict[str, Any]:
    """Move Records / receipt files to Trash (soft delete)."""
    from tahmeed.services.receipt_storage_service import trash_receipt_files

    return await trash_receipt_files(file_ids)


# Bounded parallel POSTs for the old-server multipart fallback.
UPLOAD_CONCURRENCY = 6
# Staged files are filed in groups so each finalize request stays well
# inside Cloudflare's ~100 s response window.
FINALIZE_MAX_FILES = 25
FINALIZE_MAX_BYTES = 256 * 1024 * 1024
# Groups saved in parallel (3 uvicorn workers serve them side by side).
FINALIZE_CONCURRENCY = 3


def _finalize_groups(upload_ids: list[str], sizes: list[int]) -> list[list[str]]:
    groups: list[list[str]] = []
    current: list[str] = []
    current_bytes = 0
    for uid, size in zip(upload_ids, sizes):
        if current and (
            len(current) >= FINALIZE_MAX_FILES
            or current_bytes + size > FINALIZE_MAX_BYTES
        ):
            groups.append(current)
            current, current_bytes = [], 0
        current.append(uid)
        current_bytes += size
    if current:
        groups.append(current)
    return groups


async def upload_record_file(
    path: str,
    *,
    kind: str,
    ref_key: str = "",
    folder_id: str = "",
    note: str = "",
    file_date: str = "",
    grouping: str = "",
) -> dict[str, Any]:
    """Upload a single file into a Records destination (multipart)."""
    import mimetypes
    from pathlib import Path

    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError(f"File not found: {path}")
    mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    with file_path.open("rb") as handle:
        return await api_client.request(
            "POST",
            "v1/receipts/records/upload",
            data={
                "kind": kind,
                "ref_key": ref_key or "",
                "folder_id": folder_id or "",
                "note": note or "",
                "file_date": (file_date or "").strip(),
                "grouping": (grouping or "").strip(),
            },
            files=[("files", (file_path.name, handle, mime))],
        )


async def upload_record_files(
    paths: list[str],
    *,
    kind: str,
    ref_key: str = "",
    folder_id: str = "",
    note: str = "",
    file_date: str = "",
    on_progress: Any | None = None,
    should_cancel: Any | None = None,
    grouping: str = "",
    connections: int | None = None,
) -> dict[str, Any]:
    """Parallel chunked Records upload with live progress + all-or-nothing rollback.

    ``on_progress(TransferSnapshot)`` gets bytes sent, speed and ETA while
    chunks are on the wire. ``should_cancel()`` returning True aborts in-flight
    work and discards anything already staged or saved. No per-file size cap.
    """
    staged = await stage_record_files(
        paths,
        on_progress=on_progress,
        should_cancel=should_cancel,
        connections=connections,
    )
    if staged.upload_ids is None:
        return await _upload_record_files_multipart(
            staged.paths,
            kind=kind,
            ref_key=ref_key,
            folder_id=folder_id,
            note=note,
            file_date=file_date,
            grouping=grouping,
            progress=staged.progress,
            should_cancel=should_cancel,
        )
    return await finalize_record_files(
        staged,
        kind=kind,
        ref_key=ref_key,
        folder_id=folder_id,
        note=note,
        file_date=file_date,
        grouping=grouping,
        should_cancel=should_cancel,
    )


class StagedRecords:
    """Files sent to the server's holding area, not yet filed in Records.

    ``upload_ids`` is ``None`` when the server has no chunked API (then use
    :func:`upload_record_files`, which falls back to multipart). Call
    :func:`finalize_record_files` to file them, or :meth:`discard` to drop them.
    """

    def __init__(
        self,
        *,
        paths: list[str],
        sizes: list[int],
        upload_ids: list[str] | None,
        uploader: Any,
        progress: Any,
    ) -> None:
        self.paths = paths
        self.sizes = sizes
        self.upload_ids = upload_ids
        self.uploader = uploader
        self.progress = progress

    @property
    def bytes_total(self) -> int:
        return int(sum(self.sizes))

    async def discard(self) -> None:
        if self.uploader is not None:
            await self.uploader.discard_all()


async def stage_record_files(
    paths: list[str],
    *,
    on_progress: Any | None = None,
    should_cancel: Any | None = None,
    connections: int | None = None,
) -> StagedRecords:
    """Send *paths* to the server in parallel chunks / bundles (no filing yet)."""
    from pathlib import Path

    from tahmeed.services.chunked_transfer import (
        UPLOAD_CONNECTIONS,
        TransferProgress,
        stage_files,
    )

    readable = [str(p) for p in paths if Path(p).is_file()]
    if not readable:
        raise ValueError("No readable files selected")
    sizes = [Path(p).stat().st_size for p in readable]
    progress = TransferProgress(
        bytes_total=int(sum(sizes)), files_total=len(readable), on_progress=on_progress
    )
    progress.emit(force=True)
    upload_ids, uploader = await stage_files(
        readable,
        progress=progress,
        should_cancel=should_cancel,
        connections=connections or UPLOAD_CONNECTIONS,
    )
    return StagedRecords(
        paths=readable,
        sizes=sizes,
        upload_ids=upload_ids,
        uploader=uploader,
        progress=progress,
    )


def finalize_parallel(uploader: Any) -> int:
    """Filing requests to run at once: one per API worker the server reports."""
    reported = int(getattr(uploader, "server_workers", 0) or 0)
    return max(FINALIZE_CONCURRENCY, min(reported, 16))


async def finalize_record_files(
    staged: StagedRecords,
    *,
    kind: str,
    ref_key: str = "",
    folder_id: str = "",
    note: str = "",
    file_date: str = "",
    grouping: str = "",
    should_cancel: Any | None = None,
) -> dict[str, Any]:
    """File staged uploads into a Records folder — all or nothing."""
    import asyncio

    import httpx

    from tahmeed.services.chunked_transfer import progress_heartbeat, staged_form

    upload_ids = list(staged.upload_ids or [])
    uploader = staged.uploader
    progress = staged.progress
    groups = _finalize_groups(upload_ids, staged.sizes)
    saved_ids: list[str] = []
    saved_files: list[dict[str, Any]] = []
    destination: dict[str, Any] = {}
    filed = (file_date or "").strip()
    note_clean = (note or "").strip()
    note_file: dict[str, Any] | None = None
    committed = False

    def _cancelled() -> bool:
        return bool(should_cancel is not None and should_cancel())

    finalize_gate = asyncio.Semaphore(finalize_parallel(uploader))

    async def _finalize(group: list[str], *, last: bool) -> None:
        nonlocal destination, filed, note_file
        async with finalize_gate:
            if _cancelled():
                raise InterruptedError("Upload cancelled")
            result = await api_client.request(
                "POST",
                "v1/receipts/records/upload",
                data={
                    "kind": kind,
                    "ref_key": ref_key or "",
                    "folder_id": folder_id or "",
                    # Note only with the last group: a mid-batch failure never
                    # leaves a note without its companions.
                    "note": note_clean if last else "",
                    "file_date": filed,
                    "grouping": (grouping or "").strip(),
                    "upload_ids": staged_form(group),
                },
                timeout=httpx.Timeout(600.0, connect=10.0),
            )
        destination = dict(result.get("destination") or destination)
        filed = str(result.get("file_date") or filed)
        if result.get("note_file"):
            note_file = dict(result["note_file"])
        for meta in result.get("files") or []:
            saved_files.append(meta)
            fid = str(meta.get("id") or "").strip()
            if fid:
                saved_ids.append(fid)

    if progress is not None:
        progress.set_phase("finishing")
    try:
        async with progress_heartbeat(progress):
            # Server-side saving is per-file disk + DB work: run one group per
            # API worker, then the note-carrying last group once they landed.
            head, tail = groups[:-1], groups[-1]
            if head:
                results = await asyncio.gather(
                    *(_finalize(g, last=False) for g in head),
                    return_exceptions=True,
                )
                failure = next(
                    (r for r in results if isinstance(r, BaseException)), None
                )
                if failure is not None:
                    raise failure
            await _finalize(tail, last=True)
        committed = True
    finally:
        if not committed:
            await uploader.discard_all()
            if saved_ids:
                try:
                    await discard_record_upload_batch(saved_ids)
                except Exception:
                    pass
    if progress is not None:
        progress.set_phase("done")
    return {
        "files": saved_files,
        "total": len(saved_files),
        "destination": destination,
        "file_date": filed,
        "grouping": (grouping or "").strip(),
        "note_file": note_file,
        "atomic": True,
        "bytes_total": staged.bytes_total,
    }


async def _upload_record_files_multipart(
    paths: list[str],
    *,
    kind: str,
    ref_key: str = "",
    folder_id: str = "",
    note: str = "",
    file_date: str = "",
    progress: Any | None = None,
    should_cancel: Any | None = None,
    concurrency: int = UPLOAD_CONCURRENCY,
    grouping: str = "",
) -> dict[str, Any]:
    """Old-server fallback: one multipart POST per file (whole-file progress).

    All-or-nothing: on failure / cancel any files already saved are discarded.
    """
    import asyncio
    from pathlib import Path

    readable = [str(p) for p in paths if Path(p).is_file()]
    if not readable:
        raise ValueError("No readable files selected")

    total = len(readable)
    sizes = [Path(p).stat().st_size for p in readable]
    bytes_total = int(sum(sizes))
    workers = max(1, min(int(concurrency or 1), total))

    saved_ids: list[str] = []
    destination: dict[str, Any] = {}
    filed = (file_date or "").strip()
    note_clean = (note or "").strip()
    note_file: dict[str, Any] | None = None
    # Preserve selection order in the returned file list.
    slot_files: list[list[dict[str, Any]]] = [[] for _ in range(total)]

    files_done = 0
    bytes_done = 0
    lock = asyncio.Lock()
    sem = asyncio.Semaphore(workers)
    abort_exc: BaseException | None = None

    def _emit(filename: str = "") -> None:
        if progress is not None:
            progress.add_bytes(bytes_done - progress.bytes_done, current=filename)
            progress.files_done = files_done
            progress.emit(force=True)

    def _ingest(index: int, result: dict[str, Any]) -> None:
        nonlocal destination, filed, note_file
        destination = dict(result.get("destination") or destination)
        filed = str(result.get("file_date") or filed)
        batch = list(result.get("files") or [])
        slot_files[index] = batch
        if result.get("note_file"):
            note_file = dict(result["note_file"])
        for meta in batch:
            fid = str(meta.get("id") or "").strip()
            if fid:
                saved_ids.append(fid)

    async def _one(index: int, raw: str, *, attach_note: str) -> None:
        nonlocal files_done, bytes_done
        async with sem:
            if abort_exc is not None:
                return
            if should_cancel is not None and should_cancel():
                raise InterruptedError("Upload cancelled")
            name = Path(raw).name
            result = await upload_record_file(
                raw,
                kind=kind,
                ref_key=ref_key,
                folder_id=folder_id,
                note=attach_note,
                file_date=filed,
                grouping=grouping,
            )
            async with lock:
                if abort_exc is not None:
                    # Sibling already failed/cancelled — still track ids for discard.
                    for meta in result.get("files") or []:
                        fid = str(meta.get("id") or "").strip()
                        if fid:
                            saved_ids.append(fid)
                    return
                _ingest(index, result)
                files_done += 1
                bytes_done += sizes[index]
                _emit(name)

    # Attach optional note only on the last path so a mid-batch failure
    # never leaves a note without its companions. Upload that path after
    # the others when a note is present; otherwise all paths run in parallel.
    if note_clean and total > 1:
        early = list(range(total - 1))
        late_index = total - 1
    else:
        early = list(range(total))
        late_index = -1

    committed = False
    _emit("")
    try:
        if early:
            tasks = [
                asyncio.create_task(
                    _one(
                        i,
                        readable[i],
                        attach_note=(
                            note_clean
                            if (late_index < 0 and i == total - 1)
                            else ""
                        ),
                    )
                )
                for i in early
            ]
            done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_EXCEPTION
            )
            for task in done:
                # Always retrieve exceptions so they are not left unhandled.
                exc = task.exception()
                if exc is not None and abort_exc is None:
                    abort_exc = exc
            if abort_exc is not None:
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                raise abort_exc

        if should_cancel is not None and should_cancel():
            raise InterruptedError("Upload cancelled")

        if late_index >= 0:
            await _one(late_index, readable[late_index], attach_note=note_clean)

        saved_files = [meta for batch in slot_files for meta in batch]
        if progress is not None:
            files_done = total
            bytes_done = bytes_total
            _emit("")
        committed = True
        return {
            "files": saved_files,
            "total": len(saved_files),
            "destination": destination,
            "file_date": filed,
            "grouping": (grouping or "").strip(),
            "note_file": note_file,
            "atomic": True,
            "bytes_total": bytes_total,
        }
    finally:
        if not committed and saved_ids:
            try:
                await discard_record_upload_batch(saved_ids)
            except Exception:
                pass


def _pack_response_meta(response: Any) -> dict[str, str]:
    headers = getattr(response, "headers", {}) or {}
    disposition = str(headers.get("content-disposition") or "")
    filename = ""
    if "filename=" in disposition:
        filename = disposition.split("filename=", 1)[1].strip().strip('"')
    return {
        "filename": filename or "tahmeed-records.zip",
        "sha256": str(headers.get("x-pack-sha256") or ""),
        "file_count": str(headers.get("x-pack-files") or ""),
        "missing": str(headers.get("x-pack-missing") or ""),
    }


# Parallel connections for audit packs (IDM-style multi-source saturation).
PACK_DOWNLOAD_CONCURRENCY = 8
# List/download page size — when a page fills, we fetch the next (no hard ceiling).
PACK_BATCH_SIZE = 400
_ZIP_STORE_SUFFIXES = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".tif",
        ".tiff",
        ".heic",
        ".heif",
        ".zip",
        ".docx",
        ".xlsx",
        ".pptx",
        ".odt",
        ".ods",
        ".mp4",
        ".mov",
        ".avi",
    }
)


def records_zip_stem(*parts: str) -> str:
    """Safe ZIP basename fragment (folder / month labels)."""
    bad = '<>:"/\\|?*'
    chunks: list[str] = []
    for raw in parts:
        text = str(raw or "").strip()
        if not text:
            continue
        cleaned = "".join("_" if ch in bad else ch for ch in text)
        cleaned = cleaned.strip(" .")
        if cleaned:
            chunks.append(cleaned)
    return "_".join(chunks) if chunks else "tahmeed-records"


def _zip_compress_type_for(name: str) -> int:
    import zipfile
    from pathlib import Path

    suf = Path(name or "").suffix.lower()
    if suf in _ZIP_STORE_SUFFIXES:
        return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED


async def download_records_pack(
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    q: str = "",
    date_from: str = "",
    date_to: str = "",
    grouping: str = "",
) -> tuple[bytes, dict[str, str]]:
    """ZIP pack for the active Records filters (single server-built response)."""
    import httpx

    body: dict[str, Any] = {
        "kind": kind or "",
        "ref_key": ref_key or "",
        "folder_id": folder_id or "",
        "q": q or "",
    }
    if date_from:
        body["date_from"] = date_from
    if date_to:
        body["date_to"] = date_to
    if grouping:
        body["grouping"] = grouping
    response = await api_client.request_response(
        "POST",
        "v1/receipts/records/pack",
        json=body,
        timeout=httpx.Timeout(600.0, connect=5.0),
    )
    return response.content, _pack_response_meta(response)


async def export_records_zip_fast(
    dest_zip: str,
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    q: str = "",
    date_from: str = "",
    date_to: str = "",
    on_progress: Any | None = None,
    should_cancel: Any | None = None,
    concurrency: int = PACK_DOWNLOAD_CONCURRENCY,
    grouping: str = "",
    batch_size: int = PACK_BATCH_SIZE,
) -> dict[str, Any]:
    """IDM-style pack with dynamic paging — no hard file-count ceiling.

    Lists in pages of ``batch_size``, downloads each page with N parallel
    connections (large files split into parallel ``Range`` segments), appends
    into one ZIP, then fetches the next page until empty.

    ``on_progress(files_done, files_total, bytes_done, bytes_total, phase, detail)``
    ``files_total`` grows as pages arrive (``0`` means still discovering).
    phases: ``listing`` | ``downloading`` | ``zipping`` | ``done``.
    """
    import asyncio
    import tempfile
    import zipfile
    from pathlib import Path

    from tahmeed.services.chunked_transfer import download_segmented

    def _emit(
        files_done: int,
        files_total: int,
        bytes_done: int,
        bytes_total: int,
        phase: str,
        detail: str = "",
    ) -> None:
        if on_progress is not None:
            on_progress(
                files_done, files_total, bytes_done, bytes_total, phase, detail
            )

    def _cancelled() -> bool:
        return bool(should_cancel is not None and should_cancel())

    def _arcname(row: dict[str, Any], used: set[str]) -> str:
        from tahmeed.services.download_names import display_name, unique_name

        rec = row.get("record") if isinstance(row.get("record"), dict) else {}
        preferred = str((rec or {}).get("path") or "").replace("\\", "/").lstrip("/")
        # Real names only: the disk copy is "<id>_<name>".
        original = str(row.get("original_filename") or "").strip()
        leaf = display_name(original or preferred or str(row.get("id") or "file"))
        if preferred.startswith("records/") and "/" in preferred:
            name = f"{preferred.rsplit('/', 1)[0]}/{leaf}"
        else:
            name = leaf
        return unique_name(name, used)

    page = max(50, min(int(batch_size or PACK_BATCH_SIZE), 2000))
    workers = max(1, int(concurrency or PACK_DOWNLOAD_CONCURRENCY))
    # One connection budget shared by every Range segment of every file:
    # many small files and one huge file both keep all connections busy.
    segment_sem = asyncio.Semaphore(workers)
    out = Path(dest_zip)
    if out.suffix.lower() != ".zip":
        out = out.with_suffix(".zip")
    out.parent.mkdir(parents=True, exist_ok=True)

    used_names: set[str] = set()
    files_done = 0
    bytes_done = 0
    bytes_total = 0
    known_total = 0  # grows as pages are listed
    missing = 0
    copied = 0
    offset = 0
    batch_index = 0

    _emit(0, 0, 0, 0, "listing", "Listing files…")

    try:
        with zipfile.ZipFile(
            out, "w", compression=zipfile.ZIP_STORED, allowZip64=True
        ) as zf:
            while True:
                if _cancelled():
                    raise InterruptedError("Download cancelled")

                _emit(
                    files_done,
                    known_total,
                    bytes_done,
                    max(bytes_total, bytes_done),
                    "listing",
                    f"Listing batch {batch_index + 1}…",
                )
                rows = await list_record_files(
                    kind=kind,
                    ref_key=ref_key,
                    folder_id=folder_id,
                    q=q,
                    date_from=date_from,
                    date_to=date_to,
                    limit=page,
                    offset=offset,
                    grouping=grouping,
                )
                if not rows:
                    break

                batch_index += 1
                known_total += len(rows)
                batch_bytes = sum(max(0, int(r.get("size") or 0)) for r in rows)
                bytes_total += batch_bytes
                arcnames = [_arcname(row, used_names) for row in rows]
                _emit(
                    files_done,
                    known_total,
                    bytes_done,
                    max(bytes_total, bytes_done),
                    "downloading",
                    f"Batch {batch_index} · 0/{len(rows)}",
                )

                slots: list[tuple[Path | None, str]] = [(None, "")] * len(rows)
                lock = asyncio.Lock()
                sem = asyncio.Semaphore(min(workers, len(rows)))
                abort_exc: BaseException | None = None
                batch_done = 0

                async def _one(
                    index: int,
                    row: dict[str, Any],
                    tmp_dir: Path,
                    *,
                    _batch_len: int = len(rows),
                ) -> None:
                    nonlocal files_done, bytes_done, missing, batch_done
                    async with sem:
                        if abort_exc is not None:
                            return
                        if _cancelled():
                            raise InterruptedError("Download cancelled")
                        fid = str(row.get("id") or "").strip()
                        name = arcnames[index]
                        if not fid:
                            async with lock:
                                missing += 1
                                files_done += 1
                                batch_done += 1
                                _emit(
                                    files_done,
                                    known_total,
                                    bytes_done,
                                    max(bytes_total, bytes_done),
                                    "downloading",
                                    name,
                                )
                            return
                        dest = (
                            tmp_dir
                            / f"{batch_index:04d}_{index:05d}_{Path(name).name}"
                        )
                        counted = 0

                        def _on_bytes(n: int, _name: str = name) -> None:
                            nonlocal bytes_done, counted
                            counted += n
                            bytes_done += n
                            _emit(
                                files_done,
                                known_total,
                                bytes_done,
                                max(bytes_total, bytes_done),
                                "downloading",
                                f"Batch {batch_index} · {batch_done}/{_batch_len} · {_name}",
                            )

                        try:
                            body, _hdr = await download_segmented(
                                f"v1/receipts/files/{fid}/open",
                                on_bytes=_on_bytes,
                                should_cancel=should_cancel,
                                semaphore=segment_sem,
                            )
                            await asyncio.to_thread(dest.write_bytes, body)
                            got = len(body)
                        except InterruptedError:
                            raise
                        except Exception:
                            bytes_done -= counted
                            async with lock:
                                missing += 1
                                files_done += 1
                                batch_done += 1
                                _emit(
                                    files_done,
                                    known_total,
                                    bytes_done,
                                    max(bytes_total, bytes_done),
                                    "downloading",
                                    name,
                                )
                            return
                        async with lock:
                            if abort_exc is not None:
                                try:
                                    dest.unlink(missing_ok=True)
                                except OSError:
                                    pass
                                return
                            slots[index] = (dest, name)
                            files_done += 1
                            batch_done += 1
                            # Bytes were counted live per segment; fix any drift.
                            bytes_done += got - counted
                            _emit(
                                files_done,
                                known_total,
                                bytes_done,
                                max(bytes_total, bytes_done),
                                "downloading",
                                f"Batch {batch_index} · {batch_done}/{_batch_len} · {name}",
                            )

                with tempfile.TemporaryDirectory(
                    prefix=f"tahmeed-pack-b{batch_index}-"
                ) as tmp:
                    tmp_path = Path(tmp)
                    tasks = [
                        asyncio.create_task(_one(i, row, tmp_path))
                        for i, row in enumerate(rows)
                    ]
                    done, pending = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_EXCEPTION
                    )
                    for task in done:
                        exc = task.exception()
                        if exc is not None and abort_exc is None:
                            abort_exc = exc
                    if abort_exc is not None:
                        for task in pending:
                            task.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                        raise abort_exc

                    if _cancelled():
                        raise InterruptedError("Download cancelled")

                    _emit(
                        files_done,
                        known_total,
                        bytes_done,
                        max(bytes_total, bytes_done),
                        "zipping",
                        f"Writing batch {batch_index}…",
                    )
                    for path, arc in slots:
                        if path is None or not path.is_file():
                            continue
                        zf.write(
                            path,
                            arcname=arc,
                            compress_type=_zip_compress_type_for(arc),
                        )
                        copied += 1

                offset += len(rows)
                if len(rows) < page:
                    break

            if known_total == 0:
                raise ValueError("No files match this folder / month to pack")

            zf.writestr(
                "README.txt",
                (
                    "Tahmeed Paperwork → Records pack (parallel batched export)\n"
                    f"kind={kind or 'any'} ref_key={ref_key or '-'} "
                    f"folder_id={folder_id or '-'} q={q or '-'}\n"
                    f"files_copied={copied} missing={missing} batches={batch_index}\n"
                ),
            )
    except BaseException:
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    _emit(
        copied,
        max(known_total, copied),
        bytes_done,
        max(bytes_total, bytes_done),
        "done",
        out.name,
    )
    return {
        "path": str(out),
        "file_count": copied,
        "missing": missing,
        "bytes": out.stat().st_size if out.is_file() else 0,
        "requested": known_total,
        "batches": batch_index,
    }
