"""Downloads show the transfer window (graph / speed / items) like uploads."""

from __future__ import annotations

import asyncio

import pytest
from PySide6.QtWidgets import QApplication, QWidget


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_download_selected_drives_transfer_window(monkeypatch, tmp_path):
    import tahmeed.ui.widgets.receipt_browser_panel as panel_mod
    import tahmeed.ui.widgets.upload_busy as busy_mod

    _app()
    seen: list = []
    real_show = busy_mod._BusyDialog.show_transfer

    def spy(self, snap, *, verb, destination):
        seen.append((snap, verb, destination))
        return real_show(self, snap, verb=verb, destination=destination)

    monkeypatch.setattr(busy_mod._BusyDialog, "show_transfer", spy)

    async def fake_fetch(fid, *, on_bytes=None, should_cancel=None):
        await asyncio.sleep(0)
        data = fid.encode() * 100
        on_bytes(len(data))
        return data, {}

    monkeypatch.setattr(panel_mod, "fetch_receipt_file_bytes", fake_fetch)
    rows = [
        {"file_id": f"file{i:04d}abcd", "name": f"T{i}.pdf", "size": 1200}
        for i in range(5)
    ]
    host = QWidget()
    ok, failed, cancelled = asyncio.run(
        panel_mod.ReceiptBrowserPanel._download_rows_with_progress(host, rows, tmp_path)
    )
    assert (ok, failed, cancelled) == (5, 0, False)
    # Real names, no "<id>_" prefix.
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"T{i}.pdf" for i in range(5)]
    assert seen, "transfer window never shown"
    assert all(verb == "Downloading" for _s, verb, _d in seen)
    last = seen[-1][0]
    assert last.phase == "done"
    assert last.files_done == 5 and last.files_total == 5
    assert last.bytes_done == last.bytes_total == 6000


def test_await_with_busy_cancel_raises(monkeypatch):
    import tahmeed.ui.widgets.upload_busy as busy_mod

    _app()

    async def slow():
        await asyncio.sleep(10)
        return b"", {}

    async def run():
        orig_enter = busy_mod.UploadBusy.__enter__

        def enter(self):
            r = orig_enter(self)
            asyncio.get_running_loop().call_later(0.05, self._on_canceled)
            return r

        monkeypatch.setattr(busy_mod.UploadBusy, "__enter__", enter)
        await busy_mod.await_with_busy(None, slow(), title="t", message="m")

    with pytest.raises(busy_mod.UploadCancelled):
        asyncio.run(run())
