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
from concurrent.futures import ThreadPoolExecutor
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
# Stale-session sweep walks every staging folder: at most once a minute per
# worker, not on every new session (a 200-file batch opened 200 sessions).
_SWEEP_INTERVAL = 60.0
_last_sweep = 0.0

# Bundles: many small files in ONE request (see ``parse_bundle``). Each
# request through Cloudflare + auth costs a few hundred ms no matter how small
# the body, so 200 covernotes as 400 requests were latency-bound (~2 MB/s on a
# 50 Mbps line). Raw body (not multipart) so nothing spools to the 64 MB /tmp.
BUNDLE_MAGIC = b"TBND1\n"
BUNDLE_MAX_BYTES = 24 * 1024 * 1024
BUNDLE_MAX_FILES = 128
_BUNDLE_MANIFEST_MAX = 256 * 1024
# Files of one bundle written + fsynced at once (parallel fsyncs share
# disk journal commits instead of waiting for one each).
_BUNDLE_FSYNC_THREADS = 16


def api_workers() -> int:
    """API worker processes (same setting the start command uses).

    Sent to the desktop with every upload session so it runs as many
    "save these files" requests at once as there are workers to serve them.
    """
    for key in ("TAHMEED_API_WORKERS", "WEB_CONCURRENCY"):
        raw = (os.environ.get(key) or "").strip()
        if raw.isdigit() and int(raw) > 0:
            return min(int(raw), 64)
    return 3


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


def _maybe_sweep(base: Path) -> None:
    global _last_sweep
    now = time.monotonic()
    if _last_sweep and now - _last_sweep < _SWEEP_INTERVAL:
        return
    _last_sweep = now
    sweep_stale_sessions(base)


def parse_bundle(body: bytes) -> list[tuple[str, bytes]]:
    """Split a bundle body into ``(filename, bytes)``.

    Layout: ``BUNDLE_MAGIC`` · 4-byte big-endian manifest length · manifest
    JSON ``{"files": [{"name": str, "size": int}, ...]}`` · file bytes back to
    back in manifest order. Sizes must account for every byte exactly.
    """

    def bad(msg: str) -> ChunkedUploadError:
        return ChunkedUploadError(msg, code="bad_bundle")

    head = len(BUNDLE_MAGIC)
    if not body.startswith(BUNDLE_MAGIC) or len(body) < head + 4:
        raise bad("Not an upload bundle")
    mlen = int.from_bytes(body[head : head + 4], "big")
    if mlen <= 0 or mlen > _BUNDLE_MANIFEST_MAX or head + 4 + mlen > len(body):
        raise bad("Bundle manifest length is invalid")
    try:
        manifest = json.loads(body[head + 4 : head + 4 + mlen].decode("utf-8"))
        entries = list(manifest["files"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise bad("Bundle manifest is not valid JSON") from None
    if not entries:
        raise bad("Bundle has no files")
    if len(entries) > BUNDLE_MAX_FILES:
        raise bad(f"Bundle has more than {BUNDLE_MAX_FILES} files")
    out: list[tuple[str, bytes]] = []
    pos = head + 4 + mlen
    for entry in entries:
        try:
            name = Path(str(entry["name"] or "")).name.strip() or "file"
            size = int(entry["size"])
        except (KeyError, TypeError, ValueError):
            raise bad("Bundle entry needs name and size") from None
        if size <= 0:
            raise ChunkedUploadError(f"Empty file rejected: {name}", code="empty_file")
        if pos + size > len(body):
            raise bad(f"Bundle is truncated at '{name}'")
        out.append((name, body[pos : pos + size]))
        pos += size
    if pos != len(body):
        raise bad("Bundle has trailing bytes")
    return out


def _check_free_space(root: Path, total: int) -> None:
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        return
    if total + DISK_HEADROOM_BYTES > free:
        raise ChunkedUploadError(
            "Not enough free space on the receipt disk for this file "
            f"({total / (1024 * 1024):.0f} MB needed).",
            code="disk_full",
            status=507,
        )


def _session_meta(upload_id: str, name: str, total: int, owner: str) -> dict[str, Any]:
    return {
        "upload_id": upload_id,
        "filename": name,
        "size": total,
        "chunk_size": CHUNK_SIZE,
        "chunk_count": chunk_count(total, CHUNK_SIZE),
        "owner": owner,
        "created_at": time.time(),
    }


def _write_durable(path: Path, data: bytes) -> None:
    """Write *data* and fsync it (runs in the bundle's thread pool)."""
    with path.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def stage_bundle(
    base: Path, files: list[tuple[str, bytes]], *, owner: str
) -> list[dict[str, Any]]:
    """Stage each file as a finished session (all parts present).

    Same on-disk shape as a chunked session, so ``read_completed_uploads`` and
    every ``upload_ids`` endpoint accept them unchanged. All-or-nothing: on
    any failure the sessions created so far are removed.

    Fast path: one free-space check for the whole bundle, and the files are
    written + fsynced in parallel. Done one after another, every fsync waited
    for its own disk journal commit: a 300-file folder batch took minutes on
    the server while the desktop showed "Waiting for the server to confirm".
    Parallel fsyncs share commits. Part markers are written only once every
    file's bytes are durable, so a crash leaves sessions "incomplete" (the
    desktop resends), never complete with missing bytes.
    """
    if not files:
        return []
    root = chunked_root(base)
    root.mkdir(parents=True, exist_ok=True)
    _maybe_sweep(base)
    _check_free_space(root, sum(len(data) for _name, data in files))
    folders: list[Path] = []
    made: list[dict[str, Any]] = []
    try:
        jobs: list[tuple[Path, bytes]] = []
        metas: list[dict[str, Any]] = []
        for raw_name, data in files:
            name = Path(str(raw_name or "")).name.strip() or "file"
            if not data:
                raise ChunkedUploadError("Empty file rejected", code="empty_file")
            upload_id = uuid.uuid4().hex
            folder = root / upload_id
            (folder / _CHUNKS).mkdir(parents=True)
            folders.append(folder)
            metas.append(_session_meta(upload_id, name, len(data), owner))
            jobs.append((folder / _DATA, data))
        workers = max(1, min(_BUNDLE_FSYNC_THREADS, len(jobs)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for _ in pool.map(lambda job: _write_durable(*job), jobs):
                pass
        for folder, meta in zip(folders, metas):
            (folder / _META).write_text(json.dumps(meta), encoding="utf-8")
            for index in range(int(meta["chunk_count"])):
                (folder / _CHUNKS / str(index)).write_bytes(b"")
            made.append(
                {
                    "upload_id": meta["upload_id"],
                    "filename": meta["filename"],
                    "size": meta["size"],
                }
            )
    except BaseException:
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    return made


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
    _maybe_sweep(base)
    _check_free_space(root, total)

    upload_id = uuid.uuid4().hex
    folder = root / upload_id
    (folder / _CHUNKS).mkdir(parents=True)
    with (folder / _DATA).open("wb") as handle:
        handle.truncate(total)
    meta = _session_meta(upload_id, name, total, owner)
    (folder / _META).write_text(json.dumps(meta), encoding="utf-8")
    return {
        "upload_id": upload_id,
        "filename": name,
        "size": total,
        "chunk_size": CHUNK_SIZE,
        "chunk_count": meta["chunk_count"],
        "received": [],
        "workers": api_workers(),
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


def staged_data_path(base: Path, upload_id: str, *, owner: str) -> Path:
    """The assembled bytes of a finished session (to move, not re-write)."""
    folder, _meta = _load_owned(base, upload_id, owner)
    return folder / _DATA


def discard_sessions(base: Path, upload_ids: list[str], *, owner: str) -> int:
    return sum(1 for uid in upload_ids if discard_session(base, uid, owner=owner))
