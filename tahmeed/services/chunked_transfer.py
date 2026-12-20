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
import contextlib
import json
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from tahmeed.services.api_client import ApiConnectionError, ApiError, api_client

# Parallel connections shared by every chunk / bundle of every file in a batch.
UPLOAD_CONNECTIONS = 8
# Small files travel together: one request carries up to BUNDLE_TARGET bytes
# (or BUNDLE_MAX_FILES files). Each request through Cloudflare + auth costs a
# few hundred ms however small its body, so 200 covernotes sent one-by-one
# (session + chunk = 400 requests) were latency-bound at ~2 MB/s.
BUNDLE_FILE_MAX = 2 * 1024 * 1024
BUNDLE_TARGET = 6 * 1024 * 1024
BUNDLE_MAX_FILES = 64
_BUNDLE_MAGIC = b"TBND1\n"
DOWNLOAD_CONNECTIONS = 6
DOWNLOAD_SEGMENT = 4 * 1024 * 1024
# Viewer "swarm": with the size known up front every piece is requested at
# once (no probe request first). Pieces are at least this big — below it the
# per-request latency costs more than the parallelism wins.
SWARM_CONNECTIONS = 8
SWARM_MIN_PIECE = 256 * 1024
# Progress granularity while a chunk is on the wire.
_SLICE = 256 * 1024
_MAX_ATTEMPTS = 5
_RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 522, 523, 524})
# A part whose bytes stop moving (write) or whose reply never comes (read) is
# abandoned and resent quickly instead of freezing the bar for minutes.
_CHUNK_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=60.0, pool=60.0)
# Longest shown filename in progress text (middle-elided beyond this).
_NAME_MAX = 36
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
    # Parts fully sent whose server reply has not arrived yet.
    awaiting_server: int = 0
    # Seconds since bytes last moved (uploading) or since the phase began.
    idle_seconds: float = 0.0
    phase_seconds: float = 0.0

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
        self.awaiting_server = 0
        self._last_bytes_at = time.monotonic()
        self._phase_started = self._last_bytes_at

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
            awaiting_server=self.awaiting_server,
            idle_seconds=max(0.0, time.monotonic() - self._last_bytes_at),
            phase_seconds=max(0.0, time.monotonic() - self._phase_started),
        )

    def add_bytes(self, delta: int, *, current: str = "") -> None:
        self.bytes_done = max(0, self.bytes_done + int(delta))
        if current:
            self.current = current
        self._last_bytes_at = time.monotonic()
        self._samples.append((self._last_bytes_at, self.bytes_done))
        self.emit()

    def part_sent(self) -> None:
        self.awaiting_server += 1

    def part_settled(self) -> None:
        self.awaiting_server = max(0, self.awaiting_server - 1)

    def file_finished(self, name: str = "") -> None:
        self.files_done = min(self.files_total, self.files_done + 1)
        if name:
            self.current = name
        self.emit(force=True)

    def set_phase(self, phase: str, *, current: str = "") -> None:
        if phase != self.phase:
            self._phase_started = time.monotonic()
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


@contextlib.asynccontextmanager
async def progress_heartbeat(progress: TransferProgress | None, interval: float = 1.0):
    """Re-emit progress every *interval* s so speed / wait timers stay live
    even while no bytes move (server confirming a part, saving the batch)."""
    if progress is None:
        yield
        return

    async def _beat() -> None:
        while True:
            await asyncio.sleep(interval)
            progress.emit(force=True)

    task = asyncio.create_task(_beat())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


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


def elide_name(name: str, limit: int = _NAME_MAX) -> str:
    """Middle-elide long filenames so progress text stays on one line."""
    name = str(name or "")
    if len(name) <= limit:
        return name
    keep = limit - 1
    head = (keep + 1) // 2
    return f"{name[:head]}…{name[len(name) - (keep - head):]}"


def _wait_text(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    return f"{s // 60} min {s % 60:02d} s"


# Bytes idle this long with parts unconfirmed → say we are waiting, not "1 s left".
_WAIT_AFTER = 2.0


def format_transfer_progress(snap: TransferSnapshot, *, verb: str = "Uploading") -> str:
    """Two lines: which file, then MB done / total · speed · time left."""
    waiting = (
        snap.phase == "uploading"
        and snap.awaiting_server > 0
        and snap.idle_seconds >= _WAIT_AFTER
    )
    if snap.phase == "finishing":
        head = f"Saving {snap.files_total} file(s) on the server…"
        size = f"{format_bytes(snap.bytes_done)} of {format_bytes(snap.bytes_total)}"
        if snap.phase_seconds >= _WAIT_AFTER:
            size += f" · {_wait_text(snap.phase_seconds)}"
        return f"{head}\n{size}"
    if waiting:
        head = "Waiting for the server to confirm…"
        size = (
            f"{format_bytes(snap.bytes_done)} of {format_bytes(snap.bytes_total)}"
            f" · waiting {_wait_text(snap.idle_seconds)}"
        )
        return f"{head}\n{size}"
    if snap.phase == "done":
        head = f"Done · {snap.files_total} file(s)"
    else:
        head = verb
        if snap.files_total > 1:
            shown = min(snap.files_done + 1, snap.files_total)
            head += f" · file {shown} of {snap.files_total}"
        if snap.current:
            head += f" · {elide_name(snap.current)}"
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


def _route_missing(exc: ApiError) -> bool:
    """404/405 from a server that predates this route (not a missing file)."""
    return exc.status_code in (404, 405) and exc.code in (
        "http_error",
        "not_found",
        "method_not_allowed",
    )


def _read_all(paths: list[str]) -> list[bytes]:
    return [Path(p).read_bytes() for p in paths]


def plan_bundles(sizes: list[int]) -> tuple[list[list[int]], list[int]]:
    """Split file indexes into small-file bundles and big (chunked) files."""
    bundles: list[list[int]] = []
    big: list[int] = []
    current: list[int] = []
    current_bytes = 0
    for index, size in enumerate(sizes):
        if size > BUNDLE_FILE_MAX:
            big.append(index)
            continue
        if current and (
            len(current) >= BUNDLE_MAX_FILES or current_bytes + size > BUNDLE_TARGET
        ):
            bundles.append(current)
            current, current_bytes = [], 0
        current.append(index)
        current_bytes += size
    if current:
        bundles.append(current)
    return bundles, big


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
        *,
        skip: int = 0,
    ) -> None:
        self._data = data
        self._progress = progress
        self._name = name
        self._should_cancel = should_cancel
        # Leading framing bytes (bundle header) that are not file payload.
        self._skip = max(0, int(skip))
        self.counted = 0
        self.awaiting = False

    def take_back(self) -> None:
        if self._progress is not None and self.counted:
            self._progress.add_bytes(-self.counted)
        self.counted = 0

    async def __aiter__(self):
        self.settle()
        self.take_back()
        view = memoryview(self._data)
        for start in range(0, len(view), _SLICE):
            if self._should_cancel is not None and self._should_cancel():
                raise InterruptedError("Upload cancelled")
            piece = bytes(view[start : start + _SLICE])
            yield piece
            add = max(0, start + len(piece) - max(start, self._skip))
            if not add:
                continue
            self.counted += add
            if self._progress is not None:
                self._progress.add_bytes(add, current=self._name)
        if self._progress is not None and not self.awaiting:
            self.awaiting = True
            self._progress.part_sent()

    def settle(self) -> None:
        """Server answered (or the attempt failed): stop counting it as pending."""
        if self.awaiting and self._progress is not None:
            self._progress.part_settled()
        self.awaiting = False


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
        # False once the server answers 404 to the bundle route (older API).
        self.bundles_supported: bool | None = None
        self.staged: list[str] = []
        # API worker processes, as the server reports them (0 = not told).
        self.server_workers = 0

    def _note_workers(self, reply: object) -> None:
        try:
            n = int((reply or {}).get("workers") or 0)  # type: ignore[union-attr]
        except (TypeError, ValueError, AttributeError):
            return
        if n > 0:
            self.server_workers = n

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
            # Opening a session uses a connection slot too, so a 200-file
            # batch never bursts 200 session requests at the server at once.
            async with self._sem:
                session = await api_client.request(
                    "POST",
                    "v1/receipts/uploads",
                    json={"filename": file_path.name, "size": size},
                )
        except ApiError as exc:
            if _route_missing(exc):
                self.supported = False
                return None
            raise
        self.supported = True
        self._note_workers(session)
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

    async def stage_bundle(self, paths: list[str]) -> list[str] | None:
        """Stage several small files in ONE request; ids in *paths* order.

        ``None`` means the server has no bundle route (use ``stage`` per file).
        """
        if self.bundles_supported is False or not paths:
            return None
        async with self._sem:
            self._check()
            datas = await asyncio.to_thread(_read_all, paths)
            names = [Path(p).name for p in paths]
            manifest = json.dumps(
                {"files": [{"name": n, "size": len(d)} for n, d in zip(names, datas)]}
            ).encode("utf-8")
            header = _BUNDLE_MAGIC + len(manifest).to_bytes(4, "big") + manifest
            payload = header + b"".join(datas)
            del datas
            label = names[0] if len(names) == 1 else f"{names[0]} (+{len(names) - 1} more)"
            delay = 1.0
            for attempt in range(1, _MAX_ATTEMPTS + 1):
                body = _CountingBody(
                    payload, self._progress, label, self._should_cancel, skip=len(header)
                )
                try:
                    result = await self._cancellable(
                        api_client.request(
                            "POST",
                            "v1/receipts/uploads/bundle",
                            content=body,
                            headers={
                                "Content-Type": "application/octet-stream",
                                "Content-Length": str(len(payload)),
                            },
                            timeout=_CHUNK_TIMEOUT,
                        )
                    )
                    body.settle()
                    break
                except BaseException as exc:
                    body.settle()
                    body.take_back()
                    if isinstance(exc, ApiError) and _route_missing(exc):
                        self.bundles_supported = False
                        return None
                    if attempt >= _MAX_ATTEMPTS or not _retryable(exc):
                        raise
                self._check()
                await _sleep(delay)
                delay = min(delay * 2, 15.0)
        ids = [str(row["upload_id"]) for row in (result or {}).get("items") or []]
        if len(ids) != len(paths):
            self.staged.extend(ids)
            raise ApiError(502, "bad_bundle_reply", "Server staged the wrong number of files")
        self.bundles_supported = True
        self.supported = True
        self._note_workers(result)
        self.staged.extend(ids)
        if self._progress is not None:
            for name in names:
                self._progress.file_finished(name)
        self._check()
        return ids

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
                    await self._cancellable(
                        api_client.request(
                            "PUT",
                            f"v1/receipts/uploads/{upload_id}/chunks/{index}",
                            content=body,
                            headers={
                                "Content-Type": "application/octet-stream",
                                "Content-Length": str(length),
                            },
                            timeout=_CHUNK_TIMEOUT,
                        )
                    )
                    body.settle()
                    self._check()
                    return
                except BaseException as exc:
                    body.settle()
                    body.take_back()
                    if attempt >= _MAX_ATTEMPTS or not _retryable(exc):
                        raise
                self._check()
                await _sleep(delay)
                delay = min(delay * 2, 15.0)

    async def _cancellable(self, coro):
        """Await *coro* but abort promptly on Cancel, even while the request
        is only waiting for the server's reply (no body left to iterate)."""
        if self._should_cancel is None:
            return await coro
        task = asyncio.ensure_future(coro)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.25)
                if task in done:
                    return task.result()
                if self._should_cancel():
                    raise InterruptedError("Upload cancelled")
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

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

    Small files go up in bundles (many per request); big files in parallel
    chunks. All share one connection pool so the line stays full. Returned
    ids follow *paths* order. On failure / cancel the staged sessions are
    deleted before re-raising.
    """
    uploader = ChunkedUploader(
        progress=progress, should_cancel=should_cancel, connections=connections
    )
    if not paths:
        return [], uploader
    sizes = [Path(p).stat().st_size for p in paths]
    bundles, big = plan_bundles(sizes)
    ids: list[str | None] = [None] * len(paths)

    async def _bundle(group: list[int]) -> bool:
        got = await uploader.stage_bundle([paths[i] for i in group])
        if got is None:
            return False
        for i, uid in zip(group, got):
            ids[i] = uid
        return True

    async def _one(i: int) -> None:
        uid = await uploader.stage(paths[i])
        if uid is None:  # cannot happen once supported is True
            raise RuntimeError("Chunked upload became unavailable")
        ids[i] = uid
        if progress is not None:
            progress.file_finished(Path(paths[i]).name)

    try:
        async with progress_heartbeat(progress):
            if bundles and not await _bundle(bundles[0]):
                # Older server: no bundle route, every file on its own.
                big = list(range(len(paths)))
                bundles = []
            else:
                bundles = bundles[1:]
            if big:
                # Probe with one file so a pre-chunking server is detected
                # before we fan out (caller then falls back to multipart).
                first = await uploader.stage(paths[big[0]])
                if first is None:
                    return None, uploader
                ids[big[0]] = first
                if progress is not None:
                    progress.file_finished(Path(paths[big[0]]).name)
                big = big[1:]
            await asyncio.gather(
                *(_bundle(g) for g in bundles), *(_one(i) for i in big)
            )
        return [str(uid) for uid in ids], uploader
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
    size_hint: int = 0,
) -> tuple[bytes, dict[str, str]]:
    """GET *path* as parallel ``Range`` segments when the server allows it.

    Returns ``(body, headers)`` where headers carry ``content-type``,
    ``content-disposition`` and ``content-length`` of the whole file.
    ``semaphore`` lets several downloads share one connection budget.

    With *size_hint* (the file size from a listing) all pieces go out at
    once — torrent-style — instead of probing with the first piece. If the
    server disagrees about the size or ignores ``Range``, it falls back to
    the probe path.
    """
    if size_hint and size_hint > 0:
        try:
            return await _download_swarm(
                path,
                int(size_hint),
                on_bytes=on_bytes,
                should_cancel=should_cancel,
                semaphore=semaphore,
            )
        except _SwarmMismatch:
            pass  # stale size / no Range support → classic path below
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


class _SwarmMismatch(Exception):
    """Server reply does not fit the size hint (or ignored ``Range``)."""


def swarm_plan(total: int, *, connections: int = SWARM_CONNECTIONS) -> list[tuple[int, int]]:
    """Inclusive ``(start, end)`` pieces for a *total*-byte file."""
    if total <= 0:
        return []
    piece = max(SWARM_MIN_PIECE, -(-total // max(1, connections)))
    piece = min(piece, DOWNLOAD_SEGMENT)
    piece = -(-piece // 65536) * 65536  # 64 KiB aligned
    return [(start, min(total, start + piece) - 1) for start in range(0, total, piece)]


async def _download_swarm(
    path: str,
    total: int,
    *,
    on_bytes: Callable[[int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> tuple[bytes, dict[str, str]]:
    pieces = swarm_plan(total)
    sem = semaphore or asyncio.Semaphore(SWARM_CONNECTIONS)
    buf = bytearray(total)
    head: dict[str, str] = {}

    def _cancelled() -> None:
        if should_cancel is not None and should_cancel():
            raise InterruptedError("Download cancelled")

    async def _piece(start: int, end: int) -> None:
        want = end - start + 1
        delay = 1.0
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            async with sem:
                _cancelled()
                try:
                    res = await _get_range(path, start, end)
                except BaseException as exc:
                    if isinstance(exc, ApiError) and exc.status_code == 416:
                        raise _SwarmMismatch() from None  # file is smaller
                    if attempt >= _MAX_ATTEMPTS or not _retryable(exc):
                        raise
                else:
                    parsed = _parse_content_range(res.headers.get("content-range") or "")
                    if res.status_code != 206 or parsed is None or parsed[2] != total:
                        raise _SwarmMismatch()
                    if len(res.content) != want:
                        if attempt >= _MAX_ATTEMPTS:
                            raise ApiConnectionError(
                                "Download segment came back incomplete",
                                code="short_segment",
                            )
                    else:
                        buf[start : end + 1] = res.content
                        if not head:
                            head["content-type"] = (
                                res.headers.get("content-type")
                                or "application/octet-stream"
                            )
                            head["content-disposition"] = (
                                res.headers.get("content-disposition") or ""
                            )
                        if on_bytes is not None:
                            on_bytes(want)
                        return
            await _sleep(delay)
            delay = min(delay * 2, 15.0)

    tasks = [asyncio.create_task(_piece(a, b)) for a, b in pieces]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    failure = next((t.exception() for t in done if t.exception() is not None), None)
    if failure is not None:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        raise failure
    head["content-length"] = str(total)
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
    "swarm_plan",
    "format_transfer_progress",
    "progress_bar_values",
    "stage_files",
    "staged_form",
]
