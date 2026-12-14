"""Download receipt files to a local folder behind the transfer window.

Shared by Explorer Download selected / Paste and Records Paste copy: real
file names (no ``<id>_`` storage prefix), ``Name (2).pdf`` instead of
overwriting, 4 files at a time, and the same % / speed graph / time left /
items remaining window as uploads, with Cancel.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional

from PySide6.QtWidgets import QWidget

from tahmeed.services.chunked_transfer import RateMeter, TransferSnapshot
from tahmeed.services.download_names import display_name, free_path
from tahmeed.ui.widgets.upload_busy import UploadBusy

Fetch = Callable[..., Awaitable[tuple[bytes, dict[str, str]]]]


async def download_files_with_progress(
    parent: Optional[QWidget],
    rows: list[dict[str, Any]],
    out_dir: Path,
    *,
    fetch: Fetch,
    title: str = "Download selected",
    concurrency: int = 4,
) -> tuple[int, int, bool]:
    """Rows need ``file_id``; ``name`` / ``size`` are optional (the server's
    file name is used when ``name`` is missing). Returns (saved, failed,
    cancelled)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    total_bytes = sum(max(0, int(r.get("size") or 0)) for r in rows)
    state = {"bytes": 0, "done": 0, "ok": 0, "failed": 0, "current": ""}
    meter = RateMeter()
    sem = asyncio.Semaphore(max(1, concurrency))
    reserved: set[str] = set()

    with UploadBusy(parent, "Preparing download…", title=title, cancellable=True) as busy:
        report = busy.transfer_callback(verb="Downloading", destination=out_dir.name)

        def _emit(phase: str = "downloading") -> None:
            done_b = state["bytes"]
            # Sizes in the listing can be missing; never let done pass total.
            total = max(total_bytes, done_b)
            left = len(rows) - state["done"]
            current = state["current"]
            if current and left > 1:
                current = f"{current} (+{left - 1} more)"
            report(
                TransferSnapshot(
                    files_done=state["done"],
                    files_total=len(rows),
                    bytes_done=done_b,
                    bytes_total=total,
                    current=current,
                    rate_bps=meter.update(done_b),
                    phase=phase,
                )
            )

        def _on_bytes(n: int) -> None:
            state["bytes"] += int(n)
            _emit()

        async def _one(row: dict[str, Any]) -> None:
            fid = str(row.get("file_id") or "")
            listed = str(row.get("name") or "").strip()
            async with sem:
                if busy.should_cancel():
                    return
                state["current"] = display_name(listed) if listed else "…"
                try:
                    payload, meta = await fetch(
                        fid, on_bytes=_on_bytes, should_cancel=busy.should_cancel
                    )
                    name = display_name(
                        listed or str((meta or {}).get("filename") or "") or f"{fid}.bin"
                    )
                    # Real name; "Name (2).pdf" instead of overwriting.
                    free_path(out_dir, name, reserved).write_bytes(payload)
                    state["ok"] += 1
                except Exception:
                    if busy.should_cancel():
                        return
                    state["failed"] += 1
                state["done"] += 1
                _emit()

        _emit()
        await asyncio.gather(*(_one(r) for r in rows))
        cancelled = busy.should_cancel()
        if not cancelled:
            _emit("done")
    return state["ok"], state["failed"], cancelled
