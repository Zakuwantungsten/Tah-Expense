"""Local file archive for the receipt / Records viewer.

Files are immutable once stored on the server (a new upload gets a new id),
so a copy kept on this PC can be shown instantly the next time. Each copy
is stored with its SHA-256 and re-checked before use; a copy that does not
match (disk damage, or the listing's hash differs) is thrown away and the
file is downloaded again.

Layout: ``%LOCALAPPDATA%\\<app>\\file_cache\\<id>.bin`` + ``<id>.json``.
The archive is capped (oldest-opened files are removed first).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from tahmeed.config import APP_NAME

logger = logging.getLogger("tahmeed.file_cache")

CACHE_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB per PC
# Highlight-to-prefetch only fetches files up to this size.
PREFETCH_MAX_BYTES = 40 * 1024 * 1024
_PREFETCH_PARALLEL = 2
_EVICT_EVERY_S = 30.0

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_inflight: dict[str, asyncio.Task] = {}
_prefetch_gate: asyncio.Semaphore | None = None
_last_evict = 0.0


def cache_root() -> Path:
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME / "file_cache"


def _paths(file_id: str) -> tuple[Path, Path] | None:
    fid = (file_id or "").strip()
    if not _SAFE_ID.match(fid):
        return None
    root = cache_root()
    return root / f"{fid}.bin", root / f"{fid}.json"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_cached(file_id: str, sha256_hint: str) -> tuple[bytes, dict[str, str]] | None:
    paths = _paths(file_id)
    if paths is None:
        return None
    bin_path, meta_path = paths
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        data = bin_path.read_bytes()
    except (OSError, ValueError):
        return None
    stored_sha = str(meta.get("sha256") or "")
    hint = (sha256_hint or "").strip().lower()
    if (
        len(data) != int(meta.get("size") or -1)
        or _sha256(data) != stored_sha
        or (hint and hint != stored_sha)
    ):
        _drop(file_id)
        return None
    try:  # mark as recently used (eviction removes the oldest first)
        os.utime(bin_path, None)
    except OSError:
        pass
    return data, {
        "content_type": str(meta.get("content_type") or "application/octet-stream"),
        "filename": str(meta.get("filename") or ""),
        "content_length": str(len(data)),
        "cached": "1",
    }


def _write_cached(
    file_id: str, data: bytes, headers: dict[str, str], sha256_hint: str
) -> None:
    paths = _paths(file_id)
    if paths is None or not data:
        return
    digest = _sha256(data)
    hint = (sha256_hint or "").strip().lower()
    if hint and hint != digest:
        # Server bytes differ from the index — show them, but do not archive.
        logger.warning("file_cache: sha mismatch for %s, not cached", file_id)
        return
    bin_path, meta_path = paths
    try:
        bin_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = bin_path.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, bin_path)
        meta_path.write_text(
            json.dumps(
                {
                    "sha256": digest,
                    "size": len(data),
                    "content_type": headers.get("content_type") or "",
                    "filename": headers.get("filename") or "",
                    "cached_at": time.time(),
                }
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("file_cache: could not store %s: %s", file_id, exc)
        _drop(file_id)
        return
    _maybe_evict()


def _drop(file_id: str) -> None:
    paths = _paths(file_id)
    if paths is None:
        return
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _maybe_evict(*, force: bool = False) -> None:
    global _last_evict
    now = time.monotonic()
    if not force and now - _last_evict < _EVICT_EVERY_S:
        return
    _last_evict = now
    evict_to(CACHE_MAX_BYTES)


def evict_to(max_bytes: int) -> int:
    """Remove least-recently-opened copies until the archive fits; returns bytes freed."""
    root = cache_root()
    try:
        entries = [(p, p.stat()) for p in root.glob("*.bin")]
    except OSError:
        return 0
    total = sum(st.st_size for _p, st in entries)
    freed = 0
    for path, st in sorted(entries, key=lambda e: e[1].st_mtime):
        if total <= max_bytes:
            break
        _drop(path.stem)
        total -= st.st_size
        freed += st.st_size
    return freed


def clear_cache() -> int:
    """Delete every archived copy on this PC; returns bytes freed."""
    return evict_to(0)


def is_cached(file_id: str) -> bool:
    paths = _paths(file_id)
    return bool(paths and paths[0].is_file() and paths[1].is_file())


async def get_receipt_file(
    file_id: str,
    *,
    size_hint: int = 0,
    sha256_hint: str = "",
    on_bytes: Callable[[int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[bytes, dict[str, str]]:
    """Bytes + headers for *file_id*: local archive first, else swarm download.

    A download already running for the same file (e.g. a highlight prefetch)
    is joined instead of started twice.
    """
    fid = (file_id or "").strip()
    if not fid:
        raise ValueError("File id is required")
    hit = await asyncio.to_thread(_read_cached, fid, sha256_hint)
    if hit is not None:
        return hit
    running = _inflight.get(fid)
    if running is not None and not running.done():
        return await asyncio.shield(running)
    task = asyncio.ensure_future(
        _download(fid, size_hint, sha256_hint, on_bytes, should_cancel)
    )
    _inflight[fid] = task
    try:
        return await task
    finally:
        if _inflight.get(fid) is task:
            _inflight.pop(fid, None)


async def _download(
    fid: str,
    size_hint: int,
    sha256_hint: str,
    on_bytes: Callable[[int], None] | None,
    should_cancel: Callable[[], bool] | None,
) -> tuple[bytes, dict[str, str]]:
    from tahmeed.services.receipt_chase_service import fetch_receipt_file_bytes

    data, headers = await fetch_receipt_file_bytes(
        fid, on_bytes=on_bytes, should_cancel=should_cancel, size_hint=size_hint
    )
    await asyncio.to_thread(_write_cached, fid, data, headers, sha256_hint)
    return data, headers


def prefetch(file_id: str, *, size_hint: int = 0, sha256_hint: str = "") -> None:
    """Quietly archive one highlighted file so View opens it instantly."""
    fid = (file_id or "").strip()
    if not fid or fid in _inflight or is_cached(fid):
        return
    if size_hint <= 0 or size_hint > PREFETCH_MAX_BYTES:
        return

    async def _run() -> None:
        global _prefetch_gate
        if _prefetch_gate is None:
            _prefetch_gate = asyncio.Semaphore(_PREFETCH_PARALLEL)
        async with _prefetch_gate:
            if is_cached(fid):
                return
            try:
                await get_receipt_file(fid, size_hint=size_hint, sha256_hint=sha256_hint)
            except Exception as exc:  # best effort — View will retry
                logger.debug("file_cache: prefetch %s failed: %s", fid, exc)

    try:
        asyncio.ensure_future(_run())
    except RuntimeError:
        pass  # no running loop


def row_hints(row: dict[str, Any] | None) -> dict[str, Any]:
    """``size_hint`` / ``sha256_hint`` from a file listing row."""
    row = row or {}
    try:
        size = int(row.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {"size_hint": size, "sha256_hint": str(row.get("sha256") or "")}
