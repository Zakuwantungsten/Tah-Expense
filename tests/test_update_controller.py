"""Update controller: in-app toast inside the dashboard, dialog on login."""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

from tahmeed.services.update_service import Artifact, UpdateInfo


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _info(version: str = "9.9.9", minimum: str = "0.0.1") -> UpdateInfo:
    return UpdateInfo(
        schema_version=1,
        channel="stable",
        sequence=99,
        version=version,
        published_at="2026-12-10T00:00:00Z",
        minimum_supported_version=minimum,
        notes="- test",
        artifact=Artifact(
            kind="inno",
            name=f"meedexpeSetup-{version}.exe",
            url=f"https://example.invalid/meedexpeSetup-{version}.exe",
            size=100,
            sha256="0" * 64,
        ),
    )


class _FakeDialog(QObject):
    restart_requested = Signal(str)
    rejected = Signal()
    finished = Signal(int)
    opened: list = []

    def __init__(self, info, parent=None):
        super().__init__()
        self.info = info
        _FakeDialog.opened.append(self)

    def show(self):
        pass

    def raise_(self):
        pass

    def activateWindow(self):
        pass

    def accept(self):
        self.finished.emit(1)

    def reject(self):
        self.rejected.emit()
        self.finished.emit(0)


@pytest.fixture
def make(monkeypatch):
    import tahmeed.services.update_controller as mod

    _app()
    _FakeDialog.opened = []
    monkeypatch.setattr(mod, "UpdateDialog", _FakeDialog)
    monkeypatch.setattr(mod, "install_on_exit_path", lambda: None)
    monkeypatch.setattr(mod, "UPDATE_MANIFEST_URL", "https://example.invalid/version.json")
    created = []

    def _make(info: UpdateInfo, host: QWidget | None = None):
        async def fake_check():
            return info

        monkeypatch.setattr(mod, "check_for_update", fake_check)
        ctrl = mod.UpdateController(lambda p: None, host_window=lambda: host)
        created.append(ctrl)
        return ctrl

    yield _make
    for ctrl in created:
        ctrl._close_toast()


def _run(ctrl) -> None:
    asyncio.run(ctrl._check())


def test_dashboard_open_shows_toast_not_dialog(make):
    host = QWidget()
    host.resize(1200, 800)
    host.show()
    ctrl = make(_info(), host)
    _run(ctrl)
    assert ctrl._toast is not None and ctrl._toast.isVisible()
    assert ctrl._toast.parent() is host
    assert _FakeDialog.opened == []
    # Pinned near the bottom-right corner.
    geo = ctrl._toast.geometry()
    assert geo.right() > host.width() - 60
    assert geo.bottom() > host.height() - 120


def test_toast_update_now_opens_the_dialog(make):
    host = QWidget()
    host.show()
    ctrl = make(_info(), host)
    _run(ctrl)
    ctrl._toast.update_clicked.emit()
    assert len(_FakeDialog.opened) == 1
    assert ctrl._toast is None


def test_toast_later_hides_that_version_until_a_newer_one(make, monkeypatch):
    import tahmeed.services.update_controller as mod

    host = QWidget()
    host.show()
    ctrl = make(_info("9.9.9"), host)
    _run(ctrl)
    ctrl._toast.dismissed.emit()
    assert ctrl._toast is None
    _run(ctrl)
    assert ctrl._toast is None  # same version: stays quiet

    async def newer():
        return _info("9.9.10")

    monkeypatch.setattr(mod, "check_for_update", newer)
    _run(ctrl)
    assert ctrl._toast is not None and ctrl._toast.version == "9.9.10"


def test_login_screen_opens_dialog(make):
    ctrl = make(_info(), host=None)
    _run(ctrl)
    assert ctrl._toast is None
    assert len(_FakeDialog.opened) == 1


def test_required_update_opens_dialog_even_in_dashboard(make):
    host = QWidget()
    host.show()
    info = _info()
    if not info.required:
        info = dataclasses.replace(info, minimum_supported_version="99.0.0")
    assert info.required
    ctrl = make(info, host)
    _run(ctrl)
    assert ctrl._toast is None
    assert len(_FakeDialog.opened) == 1


def test_no_prompt_when_already_set_to_install_on_exit(make, monkeypatch, tmp_path):
    import tahmeed.services.update_controller as mod

    host = QWidget()
    host.show()
    info = _info()
    monkeypatch.setattr(mod, "install_on_exit_path", lambda: tmp_path / info.artifact.name)
    ctrl = make(info, host)
    _run(ctrl)
    assert ctrl._toast is None
    assert _FakeDialog.opened == []
