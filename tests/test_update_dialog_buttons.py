"""Update dialog: the action button stays faded/disabled until the download finishes."""

from __future__ import annotations

import time

import pytest
from PySide6.QtWidgets import QApplication

from tahmeed.services.update_service import Artifact, DownloadCancelled, UpdateInfo


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _info() -> UpdateInfo:
    return UpdateInfo(
        schema_version=1,
        channel="stable",
        sequence=99,
        version="9.9.9",
        published_at="2026-12-10T00:00:00Z",
        minimum_supported_version="0.0.1",
        notes="- 9.9.9: test",
        artifact=Artifact(
            kind="inno",
            name="meedexpeSetup-9.9.9.exe",
            url="https://example.invalid/meedexpeSetup-9.9.9.exe",
            size=100,
            sha256="0" * 64,
        ),
    )


@pytest.fixture
def dialog(monkeypatch):
    import tahmeed.ui.dialogs.update_dialog as mod

    monkeypatch.setattr(mod, "recover_ready_update", lambda: None)

    def fake_download(info, *, progress=None, cancel=None):
        progress(25, 100)
        # Hold the "download" open until the test cancels it.
        deadline = time.monotonic() + 5
        while not cancel.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        raise DownloadCancelled()

    monkeypatch.setattr(mod, "download_update", fake_download)
    _app()
    dlg = mod.UpdateDialog(_info())
    yield dlg
    dlg._cancelled.set()
    _wait_for(lambda: dlg._thread is None)


def _wait_for(cond, timeout: float = 5.0) -> None:
    app = _app()
    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert cond()


def test_disabled_style_exists_so_button_looks_faded():
    from tahmeed.ui.dialogs.update_dialog import _BTN_STYLE

    assert "QPushButton:disabled" in _BTN_STYLE


def test_action_button_disabled_and_relabelled_while_downloading(dialog):
    dialog._start_download()
    assert not dialog.action_btn.isEnabled()
    assert dialog.action_btn.text().startswith("Downloading")
    _wait_for(lambda: dialog.action_btn.text() == "Downloading… 25%")
    assert not dialog.action_btn.isEnabled()


def test_button_reenabled_only_when_ready(dialog):
    dialog._start_download()
    dialog._show_ready("C:/tmp/meedexpeSetup-9.9.9.exe")
    assert dialog.action_btn.isEnabled()
    assert dialog.action_btn.text() == "Restart and Update"


def test_cancel_restores_buttons_for_a_retry(dialog):
    dialog._start_download()
    dialog._cancel_download()
    assert not dialog.cancel_btn.isEnabled()
    _wait_for(lambda: dialog._thread is None)
    assert dialog.action_btn.isEnabled()
    assert dialog.action_btn.text() == "Download Update"
    # Second attempt: Cancel Download must be clickable again.
    dialog._start_download()
    assert dialog.cancel_btn.isEnabled()
