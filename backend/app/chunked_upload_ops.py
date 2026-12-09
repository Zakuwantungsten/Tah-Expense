"""Resumable, parallel chunked uploads (IDM-style) staged on the receipt disk.

Why this exists
---------------
* Cloudflare's edge rejects any single request body over 100 MB, so a large
  receipt can never arrive as one multipart POST.
* The API container mounts ``/tmp`` as a 64 MB tmpfs and Starlette spools
  multipart files there, so big multipart bodies fail on the server too.

The desktop therefore splits each file into fixed-size chunks and PUTs them
as raw bodies, several at a time, straight into a staging file on the
receipt disk. Each chunk is retried on its own. Once every chunk is in, the
normal upload endpoints accept ``upload_ids`` in place of multipart ``files``
and run the usual validation / storage path on the assembled bytes.

All state lives on disk (not in memory) because uvicorn runs several worker
processes and consecutive chunks may land on different workers.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

from .attachment_ops import staging_root

# 8 MiB: far below Cloudflare's 100 MB request cap, large enough that the
# per-request overhead is small, small enough that a retry is cheap.
CHUNK_SIZE = 8 * 1024 * 1024
# Abandoned sessions (closed app, lost network) are swept after this.
SESSION_TTL_SECONDS = 24 * 60 * 60
# Keep this much free space on the receipt disk after a new session.
DISK_HEADROOM_BYTES = 512 * 1024 * 1024
_META = "meta.json"
_DATA = "data.part"
_CHUNKS = "chunks"
# Buffer this much of a chunk body before each (threaded) disk write.
_WRITE_BATCH = 1024 * 1024


class ChunkedUploadError(ValueError):
    def __init__(self, message: str, *, code: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def chunked_root(base: Path) -> Path:
    return staging_root(base) / "chunked"


def _session_dir(base: Path, upload_id: str) -> Path:
    clean = (upload_id or "").strip().lower()
    if len(clean) != 32 or any(c not in "0123456789abcdef" for c in clean):
        raise ChunkedUploadError(
            "Unknown upload id", code="upload_not_found", status=404
        )
    return chunked_root(base) / clean


def _read_meta(folder: Path) -> dict[str, Any]:
    try:
        return json.loads((folder / _META).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ChunkedUploadError(
            "Upload session not found or expired",
            code="upload_not_found",
            status=404,
        ) from None


def _load_owned(base: Path, upload_id: str, owner: str) -> tuple[Path, dict[str, Any]]:
    folder = _session_dir(base, upload_id)
    meta = _read_meta(folder)
    if str(meta.get("owner") or "") != owner:
        # Same answer as a missing id: do not reveal other users' sessions.
        raise ChunkedUploadError(
            "Upload session not found or expired",
            code="upload_not_found",
            status=404,
        )
    return folder, meta


def chunk_count(size: int, chunk_size: int | None = None) -> int:
    step = int(chunk_size or CHUNK_SIZE)
    return max(1, -(-int(size) // step))


def expected_chunk_length(meta: dict[str, Any], index: int) -> int:
    size = int(meta["size"])
    step = int(meta["chunk_size"])
    start = index * step
    return max(0, min(step, size - start))


def received_chunks(folder: Path) -> list[int]:
    out: list[int] = []
    try:
        for child in (folder / _CHUNKS).iterdir():
            if child.name.isdigit():
                out.append(int(child.name))
    except OSError:
        return []
    return sorted(out)


def sweep_stale_sessions(base: Path, *, now: float | None = None) -> int:
    """Delete sessions untouched for ``SESSION_TTL_SECONDS``. Best effort."""
    root = chunked_root(base)
    if not root.is_dir():
        return 0
    cutoff = (now if now is not None else time.time()) - SESSION_TTL_SECONDS
    removed = 0
    for child in root.iterdir():
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def create_session(
    base: Path, *, filename: str, size: int, owner: str
) -> dict[str, Any]:
    name = Path(str(filename or "")).name.strip() or "file"
    try:
        total = int(size)
    except (TypeError, ValueError):
        raise ChunkedUploadError("size must be a whole number", code="invalid_size") from None
    if total <= 0:
        raise ChunkedUploadError("Empty file rejected", code="empty_file")

    root = chunked_root(base)
    root.mkdir(parents=True, exist_ok=True)
    sweep_stale_sessions(base)
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        free = None
    if free is not None and total + DISK_HEADROOM_BYTES > free:
        raise ChunkedUploadError(
            "Not enough free space on the receipt disk for this file "
            f"({total / (1024 * 1024):.0f} MB needed).",
            code="disk_full",
            status=507,
        )

    upload_id = uuid.uuid4().hex
    folder = root / upload_id
    (folder / _CHUNKS).mkdir(parents=True)
    with (folder / _DATA).open("wb") as handle:
        handle.truncate(total)
    meta = {
        "upload_id": upload_id,
        "filename": name,
        "size": total,
        "chunk_size": CHUNK_SIZE,
        "chunk_count": chunk_count(total, CHUNK_SIZE),
        "owner": owner,
        "created_at": time.time(),
    }
    (folder / _META).write_text(json.dumps(meta), encoding="utf-8")
    return {
        "upload_id": upload_id,
        "filename": name,
        "size": total,
        "chunk_size": CHUNK_SIZE,
        "chunk_count": meta["chunk_count"],
        "received": [],
    }


def session_status(base: Path, upload_id: str, *, owner: str) -> dict[str, Any]:
    folder, meta = _load_owned(base, upload_id, owner)
    got = received_chunks(folder)
    return {
        "upload_id": meta["upload_id"],
        "filename": meta["filename"],
        "size": meta["size"],
        "chunk_size": meta["chunk_size"],
        "chunk_count": meta["chunk_count"],
        "received": got,
        "complete": len(got) == int(meta["chunk_count"]),
    }


async def write_chunk(
    base: Path,
    upload_id: str,
    index: int,
    body: AsyncIterator[bytes],
    *,
    owner: str,
) -> dict[str, Any]:
    """Stream one chunk body into place at its offset; idempotent per index."""
    folder, meta = _load_owned(base, upload_id, owner)
    count = int(meta["chunk_count"])
    if index < 0 or index >= count:
        raise ChunkedUploadError(
            f"Chunk index {index} out of range (0..{count - 1})",
            code="bad_chunk_index",
        )
    want = expected_chunk_length(meta, index)
    offset = index * int(meta["chunk_size"])
    got = 0
    # Disk writes + fsync run in a worker thread: done inline they block the
    # event loop, stalling every other parallel chunk (and request) on this
    # worker until the disk catches up.
    handle = await asyncio.to_thread((folder / _DATA).open, "r+b")
    try:
        await asyncio.to_thread(handle.seek, offset)
        pending: list[bytes] = []
        pending_len = 0
        async for piece in body:
            if not piece:
                continue
            got += len(piece)
            if got > want:
                raise ChunkedUploadError(
                    f"Chunk {index} is larger than expected ({want} bytes)",
                    code="bad_chunk_length",
                )
            pending.append(piece)
            pending_len += len(piece)
            if pending_len >= _WRITE_BATCH:
                await asyncio.to_thread(handle.write, b"".join(pending))
                pending, pending_len = [], 0
        if pending:
            await asyncio.to_thread(handle.write, b"".join(pending))

        def _sync() -> None:
            handle.flush()
            os.fsync(handle.fileno())

        await asyncio.to_thread(_sync)
    finally:
        await asyncio.to_thread(handle.close)
    if got != want:
        raise ChunkedUploadError(
            f"Chunk {index} arrived incomplete ({got} of {want} bytes)",
            code="bad_chunk_length",
        )
    # Marker written only after the bytes are durable: a crash mid-write
    # leaves the chunk "missing" so the client simply resends it.
    def _mark() -> None:
        (folder / _CHUNKS / str(index)).write_bytes(b"")
        os.utime(folder, None)

    await asyncio.to_thread(_mark)
    return {"index": index, "bytes": got}


def discard_session(base: Path, upload_id: str, *, owner: str) -> bool:
    try:
        folder, _meta = _load_owned(base, upload_id, owner)
    except ChunkedUploadError:
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return True


def parse_upload_ids(raw: str) -> list[str]:
    """Accept a JSON list or comma-separated ids from a form field."""
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            loaded = json.loads(text)
        except ValueError:
            raise ChunkedUploadError(
                "upload_ids must be JSON or comma-separated", code="invalid_upload_ids"
            ) from None
        if not isinstance(loaded, list):
            raise ChunkedUploadError(
                "upload_ids must be a list", code="invalid_upload_ids"
            )
        return [str(x).strip() for x in loaded if str(x).strip()]
    return [part.strip() for part in text.split(",") if part.strip()]


def read_completed_uploads(
    base: Path, upload_ids: list[str], *, owner: str
) -> list[tuple[str, bytes]]:
    """Read finished sessions as ``(filename, bytes)``; does not delete them.

    Every id is checked before any is read, so a missing chunk leaves all
    sessions in place for the client to resume. Call ``discard_sessions``
    once the files are stored (or permanently rejected).
    """
    sessions: list[tuple[Path, dict[str, Any]]] = []
    for upload_id in upload_ids:
        folder, meta = _load_owned(base, upload_id, owner)
        got = received_chunks(folder)
        need = int(meta["chunk_count"])
        if len(got) != need:
            raise ChunkedUploadError(
                f"Upload of '{meta['filename']}' is incomplete "
                f"({len(got)} of {need} parts received)",
                code="upload_incomplete",
                status=409,
            )
        sessions.append((folder, meta))
    return [
        (str(meta["filename"]), (folder / _DATA).read_bytes())
        for folder, meta in sessions
    ]


def discard_sessions(base: Path, upload_ids: list[str], *, owner: str) -> int:
    return sum(1 for uid in upload_ids if discard_session(base, uid, owner=owner))
