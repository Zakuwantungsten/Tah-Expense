"""IDM-style transfers for receipts: parallel chunked upload + segmented download.

Upload
    Each file is split into server-sized chunks (8 MiB) and PUT as raw bodies
    over several connections at once. Chunks from different files share one
    connection pool, so a mix of one big scan and many small photos keeps
    every connection busy. A failed chunk is retried on its own; nothing is
    re-sent from the start. Progress is counted per 256 KiB slice as it goes
    out, so the bar moves smoothly even for a single file.

    This also removes the hard size limits: Cloudflare refuses any single
    request over 100 MB, and the API container cannot spool big multipart
    bodies, but neither applies to 8 MiB chunks.

Download
    The first request asks for the opening segment with ``Range``. If the
    server answers ``206`` the rest of the file is fetched as parallel range
    segments and written at their offsets; otherwise the single response is
    used as-is.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from tahmeed.services.api_client import ApiConnectionError, ApiError, api_client

# Parallel connections shared by every chunk of every file in one batch.
UPLOAD_CONNECTIONS = 6
DOWNLOAD_CONNECTIONS = 6
DOWNLOAD_SEGMENT = 4 * 1024 * 1024
# Progress granularity while a chunk is on the wire.
_SLICE = 256 * 1024
_MAX_ATTEMPTS = 5
_RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 522, 523, 524})
_CHUNK_TIMEOUT = httpx.Timeout(180.0, connect=10.0)
_sleep = asyncio.sleep  # retry back-off (tests patch this)


# ---------------------------------------------------------------- progress


@dataclass(frozen=True)
class TransferSnapshot:
    files_done: int
    files_total: int
    bytes_done: int
    bytes_total: int
    current: str = ""
    rate_bps: float = 0.0
    phase: str = "uploading"  # uploading | finishing | downloading | done

    @property
    def eta_seconds(self) -> float | None:
        left = self.bytes_total - self.bytes_done
        if self.rate_bps <= 1 or left <= 0:
            return None
        return left / self.rate_bps


ProgressCallback = Callable[[TransferSnapshot], None]


class TransferProgress:
    """Byte / file counters with a rolling speed and throttled callbacks."""

    def __init__(
        self,
        *,
        bytes_total: int,
        files_total: int,
        on_progress: ProgressCallback | None = None,
        phase: str = "uploading",
        min_interval: float = 0.1,
        window: float = 3.0,
    ) -> None:
        self.bytes_total = max(0, int(bytes_total))
        self.files_total = max(0, int(files_total))
        self.bytes_done = 0
        self.files_done = 0
        self.current = ""
        self.phase = phase
        self._cb = on_progress
        self._min_interval = min_interval
        self._window = window
        self._last_emit = 0.0
        self._samples: deque[tuple[float, int]] = deque()
        self.callback_error: BaseException | None = None

    def rate_bps(self) -> float:
        now = time.monotonic()
        samples = self._samples
        while len(samples) > 2 and now - samples[0][0] > self._window:
            samples.popleft()
        if len(samples) < 2:
            return 0.0
        (t0, b0), (t1, b1) = samples[0], samples[-1]
        span = max(now, t1) - t0
        return max(0.0, (b1 - b0) / span) if span > 0.2 else 0.0

    def snapshot(self) -> TransferSnapshot:
        return TransferSnapshot(
            files_done=self.files_done,
            files_total=self.files_total,
            bytes_done=min(self.bytes_done, self.bytes_total or self.bytes_done),
            bytes_total=self.bytes_total,
            current=self.current,
            rate_bps=self.rate_bps(),
            phase=self.phase,
        )

    def add_bytes(self, delta: int, *, current: str = "") -> None:
        self.bytes_done = max(0, self.bytes_done + int(delta))
        if current:
            self.current = current
        self._samples.append((time.monotonic(), self.bytes_done))
        self.emit()

    def file_finished(self, name: str = "") -> None:
        self.files_done = min(self.files_total, self.files_done + 1)
        if name:
            self.current = name
        self.emit(force=True)

    def set_phase(self, phase: str, *, current: str = "") -> None:
        self.phase = phase
        if current:
            self.current = current
        self.emit(force=True)

    def emit(self, *, force: bool = False) -> None:
        if self._cb is None:
            return
        now = time.monotonic()
        if not force and now - self._last_emit < self._min_interval:
            return
        self._last_emit = now
        try:
            self._cb(self.snapshot())
        except BaseException as exc:  # e.g. UploadCancelled from the dialog
            if self.callback_error is None:
                self.callback_error = exc


class RateMeter:
    """Rolling bytes/second from a growing byte counter."""

    def __init__(self, window: float = 3.0) -> None:
        self._window = window
        self._samples: deque[tuple[float, int]] = deque()

    def update(self, bytes_done: int) -> float:
        now = time.monotonic()
        self._samples.append((now, int(bytes_done)))
        while len(self._samples) > 2 and now - self._samples[0][0] > self._window:
            self._samples.popleft()
        (t0, b0), (t1, b1) = self._samples[0], self._samples[-1]
        span = t1 - t0
        return max(0.0, (b1 - b0) / span) if span > 0.2 else 0.0


def format_bytes(n: int | float) -> str:
    mb = max(0.0, float(n)) / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    if mb >= 100:
        return f"{mb:.0f} MB"
    return f"{mb:.1f} MB"


def format_eta(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = int(round(seconds))
    if s < 60:
        return f"about {max(1, s)} s left"
    m, s = divmod(s, 60)
    if m < 60:
        return f"about {m} min {s:02d} s left"
    h, m = divmod(m, 60)
    return f"about {h} h {m:02d} min left"


def format_transfer_progress(snap: TransferSnapshot, *, verb: str = "Uploading") -> str:
    """Two lines: which file, then MB done / total · speed · time left."""
    if snap.phase == "finishing":
        head = f"Saving {snap.files_total} file(s) on the server…"
    elif snap.phase == "done":
        head = f"Done · {snap.files_total} file(s)"
    else:
        head = verb
        if snap.files_total > 1:
            shown = min(snap.files_done + 1, snap.files_total)
            head += f" · file {shown} of {snap.files_total}"
        if snap.current:
            head += f" · {snap.current}"
    parts = [f"{format_bytes(snap.bytes_done)} of {format_bytes(snap.bytes_total)}"]
    if snap.phase in ("uploading", "downloading") and snap.rate_bps > 1:
        parts.append(f"{format_bytes(snap.rate_bps)}/s")
        eta = format_eta(snap.eta_seconds)
        if eta:
            parts.append(eta)
    return f"{head}\n{' · '.join(parts)}"


def progress_bar_values(snap: TransferSnapshot) -> tuple[int, int]:
    """(value, maximum) for a Qt bar; ints stay < 2**31 by scaling to KiB."""
    if snap.bytes_total > 0:
        return snap.bytes_done // 1024, max(1, snap.bytes_total // 1024)
    return snap.files_done, max(1, snap.files_total)


# ------------------------------------------------------------------ upload


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, ApiConnectionError):
        return True
    if isinstance(exc, ApiError):
        return exc.status_code in _RETRY_STATUSES
    return False


def _read_range(path: str, offset: int, length: int) -> bytes:
    with open(path, "rb") as handle:
        handle.seek(offset)
        return handle.read(length)


class _CountingBody:
    """Re-iterable request body that reports bytes as httpx sends them.

    Re-iterable (not a generator) so the API client's 401-refresh retry can
    resend it; each new pass first takes back what the previous pass counted.
    """

    def __init__(
        self,
        data: bytes,
        progress: TransferProgress | None,
        name: str,
        should_cancel: Callable[[], bool] | None,
    ) -> None:
        self._data = data
        self._progress = progress
        self._name = name
        self._should_cancel = should_cancel
        self.counted = 0

    def take_back(self) -> None:
        if self._progress is not None and self.counted:
            self._progress.add_bytes(-self.counted)
        self.counted = 0

    async def __aiter__(self):
        self.take_back()
        view = memoryview(self._data)
        for start in range(0, len(view), _SLICE):
            if self._should_cancel is not None and self._should_cancel():
                raise InterruptedError("Upload cancelled")
            piece = bytes(view[start : start + _SLICE])
            yield piece
            self.counted += len(piece)
            if self._progress is not None:
                self._progress.add_bytes(len(piece), current=self._name)


class ChunkedUploader:
    """Stage files on the server in parallel chunks; returns upload ids.

    One instance per batch: its connection limit is shared by all files.
    ``supported`` turns False when the server predates chunked uploads, and
    callers then fall back to a plain multipart POST.
    """

    def __init__(
        self,
        *,
        progress: TransferProgress | None = None,
        should_cancel: Callable[[], bool] | None = None,
        connections: int = UPLOAD_CONNECTIONS,
    ) -> None:
        self._progress = progress
        self._should_cancel = should_cancel
        self._sem = asyncio.Semaphore(max(1, int(connections)))
        self.supported: bool | None = None
        self.staged: list[str] = []

    def _check(self) -> None:
        if self._should_cancel is not None and self._should_cancel():
            raise InterruptedError("Upload cancelled")
        if self._progress is not None and self._progress.callback_error is not None:
            raise self._progress.callback_error

    async def stage(self, path: str) -> str | None:
        """Upload *path* in chunks. ``None`` means: server has no chunked API."""
        if self.supported is False:
            return None
        file_path = Path(path)
        size = file_path.stat().st_size
        self._check()
        try:
            session = await api_client.request(
                "POST",
                "v1/receipts/uploads",
                json={"filename": file_path.name, "size": size},
            )
        except ApiError as exc:
            if exc.status_code in (404, 405) and exc.code in (
                "http_error",
                "not_found",
                "method_not_allowed",
            ):
                self.supported = False
                return None
            raise
        self.supported = True
        upload_id = str(session["upload_id"])
        self.staged.append(upload_id)
        step = int(session["chunk_size"])
        count = int(session["chunk_count"])
        tasks = [
            asyncio.create_task(
                self._send_chunk(
                    upload_id,
                    str(file_path),
                    file_path.name,
                    index,
                    index * step,
                    min(step, size - index * step),
                )
            )
            for index in range(count)
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            failure = next(
                (t.exception() for t in done if t.exception() is not None), None
            )
            if failure is not None:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                raise failure
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return upload_id

    async def _send_chunk(
        self, upload_id: str, path: str, name: str, index: int, offset: int, length: int
    ) -> None:
        async with self._sem:
            self._check()
            data = await asyncio.to_thread(_read_range, path, offset, length)
            if len(data) != length:
                raise OSError(f"{name} changed while uploading (short read)")
            delay = 1.0
            for attempt in range(1, _MAX_ATTEMPTS + 1):
                body = _CountingBody(data, self._progress, name, self._should_cancel)
                try:
                    await api_client.request(
                        "PUT",
                        f"v1/receipts/uploads/{upload_id}/chunks/{index}",
                        content=body,
                        headers={
                            "Content-Type": "application/octet-stream",
                            "Content-Length": str(length),
                        },
                        timeout=_CHUNK_TIMEOUT,
                    )
                    self._check()
                    return
                except BaseException as exc:
                    body.take_back()
                    if attempt >= _MAX_ATTEMPTS or not _retryable(exc):
                        raise
                self._check()
                await _sleep(delay)
                delay = min(delay * 2, 15.0)

    async def discard_all(self) -> None:
        """Best-effort cleanup of staged sessions (cancel / failure)."""
        ids, self.staged = list(self.staged), []
        for upload_id in ids:
            try:
                await api_client.request("DELETE", f"v1/receipts/uploads/{upload_id}")
            except Exception:
                pass


async def stage_files(
    paths: list[str],
    *,
    progress: TransferProgress | None,
    should_cancel: Callable[[], bool] | None = None,
    connections: int = UPLOAD_CONNECTIONS,
) -> tuple[list[str] | None, ChunkedUploader]:
    """Stage every path concurrently. ``(None, …)`` = server lacks chunked API.

    On failure / cancel the staged sessions are deleted before re-raising.
    """
    uploader = ChunkedUploader(
        progress=progress, should_cancel=should_cancel, connections=connections
    )
    if not paths:
        return [], uploader
    # Probe with the first file so an old server is detected before we fan out.
    try:
        first = await uploader.stage(paths[0])
        if first is None:
            return None, uploader
        if progress is not None:
            progress.file_finished(Path(paths[0]).name)

        async def _one(p: str) -> str:
            uid = await uploader.stage(p)
            if uid is None:  # cannot happen once supported is True
                raise RuntimeError("Chunked upload became unavailable")
            if progress is not None:
                progress.file_finished(Path(p).name)
            return uid

        rest = await asyncio.gather(*(_one(p) for p in paths[1:]))
        return [first, *rest], uploader
    except BaseException:
        await uploader.discard_all()
        raise


# ---------------------------------------------------------------- download


def _parse_content_range(value: str) -> tuple[int, int, int] | None:
    # "bytes 0-4194303/123456789"
    try:
        unit, rest = value.strip().split(" ", 1)
        if unit.lower() != "bytes":
            return None
        span, total = rest.split("/", 1)
        start, end = span.split("-", 1)
        return int(start), int(end), int(total)
    except (ValueError, AttributeError):
        return None


async def _get_range(path: str, start: int, end: int) -> httpx.Response:
    return await api_client.request_response(
        "GET",
        path,
        headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"},
        timeout=_CHUNK_TIMEOUT,
    )


async def download_segmented(
    path: str,
    *,
    on_bytes: Callable[[int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    connections: int = DOWNLOAD_CONNECTIONS,
    segment: int = DOWNLOAD_SEGMENT,
    semaphore: asyncio.Semaphore | None = None,
) -> tuple[bytes, dict[str, str]]:
    """GET *path* as parallel ``Range`` segments when the server allows it.

    Returns ``(body, headers)`` where headers carry ``content-type``,
    ``content-disposition`` and ``content-length`` of the whole file.
    ``semaphore`` lets several downloads share one connection budget.
    """
    sem = semaphore or asyncio.Semaphore(max(1, int(connections)))

    def _cancelled() -> None:
        if should_cancel is not None and should_cancel():
            raise InterruptedError("Download cancelled")

    async with sem:
        _cancelled()
        first = await _get_range(path, 0, segment - 1)
    head = {
        "content-type": first.headers.get("content-type") or "application/octet-stream",
        "content-disposition": first.headers.get("content-disposition") or "",
    }
    parsed = _parse_content_range(first.headers.get("content-range") or "")
    if first.status_code != 206 or parsed is None:
        body = first.content
        head["content-length"] = str(len(body))
        if on_bytes is not None:
            on_bytes(len(body))
        return body, head

    _start, _end, total = parsed
    buf = bytearray(total)
    got = first.content
    buf[0 : len(got)] = got
    head["content-length"] = str(total)
    if on_bytes is not None:
        on_bytes(len(got))

    async def _segment(start: int) -> None:
        end = min(total, start + segment) - 1
        want = end - start + 1
        delay = 1.0
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            async with sem:
                _cancelled()
                try:
                    res = await _get_range(path, start, end)
                    if res.status_code != 206 or len(res.content) != want:
                        raise ApiConnectionError(
                            "Download segment came back incomplete", code="short_segment"
                        )
                    buf[start : end + 1] = res.content
                    if on_bytes is not None:
                        on_bytes(want)
                    return
                except BaseException as exc:
                    if attempt >= _MAX_ATTEMPTS or not _retryable(exc):
                        raise
            await _sleep(delay)
            delay = min(delay * 2, 15.0)

    starts = list(range(len(got), total, segment)) if len(got) < total else []
    tasks = [asyncio.create_task(_segment(s)) for s in starts]
    if tasks:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        failure = next((t.exception() for t in done if t.exception() is not None), None)
        if failure is not None:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            raise failure
    return bytes(buf), head


def staged_form(upload_ids: list[str]) -> str:
    import json

    return json.dumps(list(upload_ids))


__all__ = [
    "ChunkedUploader",
    "RateMeter",
    "TransferProgress",
    "TransferSnapshot",
    "download_segmented",
    "format_transfer_progress",
    "progress_bar_values",
    "stage_files",
    "staged_form",
]
